import json

import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase

# The address space of the pointers of the thread that the process starts.
NODE_SPACE = 4
NODE_THREAD = 2

PC = 0x3000
SP = 0x8000
FP = 0x8010


class MyResponder(MockGDBServerResponder):
    """A stub whose process starts a thread when it runs. The pointers of the
    new thread are addresses of an address space."""

    def __init__(self):
        super().__init__()
        self.running = False
        self.address_space_requests = 0
        # The memory reads, in the default address space and in others.
        self.default_reads = []
        self.address_space_reads = []

    def qSupported(self, client_supported):
        return "PacketSize=3fff;QStartNoAckMode+;address-spaces+"

    def qHostInfo(self):
        return "ptrsize:8;endian:little;"

    # The registers that the unwinder asks for, as (name, generic name, DWARF
    # number, value).
    REGISTERS = (("rip", "pc", 16, PC), ("rsp", "sp", 7, SP), ("rbp", "fp", 6, FP))

    def qRegisterInfo(self, num):
        if num >= len(self.REGISTERS):
            return "E45"
        name, generic, dwarf, _ = self.REGISTERS[num]
        return (
            "name:%s;bitsize:64;offset:%d;encoding:uint;format:hex;"
            "set:General Purpose Registers;generic:%s;ehframe:%d;dwarf:%d;"
            % (name, num * 8, generic, dwarf, dwarf)
        )

    def readRegisters(self):
        return "".join(self.readRegister(num) for num in range(len(self.REGISTERS)))

    def readRegister(self, register):
        return self.REGISTERS[register][3].to_bytes(8, "little").hex()

    def qfThreadInfo(self):
        return "m1,%d" % NODE_THREAD if self.running else "m1"

    def _respond_impl(self, packet):
        # The base dispatcher can't parse the "address_space:<hex-id>;" suffix,
        # so handle suffixed reads here.
        if packet and packet[0] in "mx" and "address_space:" in packet:
            self.address_space_reads.append(packet)
            return "E01"
        return super()._respond_impl(packet)

    def readMemory(self, addr, length):
        self.default_reads.append(addr)
        return "E01"

    def x(self, addr, length):
        self.default_reads.append(addr)
        return "E01"

    def cont(self):
        self.running = True
        return "T05thread:%d;" % NODE_THREAD

    def vCont(self, packet):
        return self.cont()

    def other(self, packet):
        if packet == "jAddressSpacesInfo":
            self.address_space_requests += 1
            # The address space lists the thread once the process has it.
            return escape_binary(
                json.dumps(
                    [
                        {
                            "name": "node",
                            "space_id": NODE_SPACE,
                            "is_thread_specific": False,
                            "threads": [NODE_THREAD] if self.running else [],
                        }
                    ]
                )
            )
        return ""


class TestAddressSpaceThreads(GDBRemoteTestBase):
    """
    Test that the pointers of a thread are addresses of the address space that
    lists the thread, for a thread that the process starts after the client
    connected too.
    """

    def is_stack(self, addr):
        return SP <= addr < SP + 0x100

    def test_new_thread(self):
        self.server.responder = MyResponder()
        responder = self.server.responder
        target = self.createTarget("a.yaml")
        process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), process, [lldb.eStateStopped]
        )

        # No address space lists the first thread, so the unwinder reads its
        # stack in the default address space.
        self.assertEqual(process.GetNumThreads(), 1)
        process.GetThreadAtIndex(0).GetNumFrames()
        self.assertTrue(any(self.is_stack(addr) for addr in responder.default_reads))
        self.assertEqual(responder.address_space_reads, [])

        # The process stops with a thread that the client did not know, so the
        # client reads the address spaces again.
        requests = responder.address_space_requests
        self.assertSuccess(process.Continue())
        self.assertState(process.GetState(), lldb.eStateStopped)
        self.assertEqual(process.GetNumThreads(), 2)
        self.assertGreater(responder.address_space_requests, requests)

        # The unwinder reads the stack of the new thread in the address space
        # that lists it.
        responder.default_reads.clear()
        thread = process.GetThreadByID(NODE_THREAD)
        self.assertTrue(thread.IsValid())
        thread.GetNumFrames()
        self.assertFalse(any(self.is_stack(addr) for addr in responder.default_reads))
        self.assertNotEqual(responder.address_space_reads, [])
        for read in responder.address_space_reads:
            self.assertRegex(read, ";address_space:%x;$" % NODE_SPACE)

        # An address that a command takes with no address space is a pointer of
        # the selected thread, so the command reads it in the address space
        # that lists the thread.
        process.SetSelectedThread(thread)
        responder.default_reads.clear()
        responder.address_space_reads.clear()
        self.runCmd("memory read --count 4 0x9000", check=False)
        self.assertNotIn(0x9000, responder.default_reads)
        self.assertNotEqual(responder.address_space_reads, [])
        self.assertRegex(
            responder.address_space_reads[0],
            "^[mx]9000,[0-9a-f]+;address_space:%x;$" % NODE_SPACE,
        )

        # An expression would use the memory of the default address space for
        # the pointers of the thread, so it is not evaluated.
        self.expect(
            "expression -- 1 + 1",
            error=True,
            substrs=[
                "expressions are not supported for a thread whose pointers "
                "are in address space %d" % NODE_SPACE
            ],
        )

        # The first thread is still in no list.
        responder.address_space_reads.clear()
        process.GetThreadByID(1).GetNumFrames()
        self.assertEqual(responder.address_space_reads, [])
        process.SetSelectedThread(process.GetThreadByID(1))
        self.runCmd("memory read --count 4 0x9000", check=False)
        self.assertIn(0x9000, responder.default_reads)
        self.assertEqual(responder.address_space_reads, [])
