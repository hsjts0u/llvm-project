import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase


class MyResponder(MockGDBServerResponder):
    def __init__(self):
        super().__init__()
        self.stoppoints = []
        self.reads = []
        self.stop_reply = "T05thread:1;watch:1000;watch_address_space:1;"

    def qSupported(self, client_supported):
        return "PacketSize=3fff;QStartNoAckMode+;address-spaces+"

    def qHostInfo(self):
        return "ptrsize:8;endian:little;watchpoint_exceptions_received:after;"

    def qRegisterInfo(self, num):
        # The command evaluates its expression in a frame, which needs a pc.
        if num > 1:
            return "E45"
        return (
            "name:%s;bitsize:64;offset:%d;encoding:uint;format:hex;"
            "set:General Purpose Registers;generic:%s;"
            % (("pc", 0, "pc"), ("sp", 8, "sp"))[num]
        )

    def qfThreadInfo(self):
        return "m1,2"

    def readRegisters(self):
        return "00" * 16

    def readRegister(self, register):
        return "00" * 8

    def _respond_impl(self, packet):
        # The base dispatcher can't parse the "address_space:<hex-id>;" suffix,
        # so handle suffixed reads here.
        if packet and packet[0] == "m" and "address_space:" in packet:
            self.reads.append(packet)
            size = int(packet[1:].split(";")[0].split(",")[1], 16)
            return "2a" + "00" * (size - 1)
        return super()._respond_impl(packet)

    def setBreakpoint(self, packet):
        self.stoppoints.append(packet)
        return "OK"

    def clearBreakpoint(self, packet):
        self.stoppoints.append(packet)
        return "OK"

    def cont(self):
        # The thread stores to the watched memory.
        return self.stop_reply

    def vCont(self, packet):
        return self.cont()

    def other(self, packet):
        if packet == "jAddressSpacesInfo":
            return escape_binary(
                '[{"name":"global","space_id":1,"is_thread_specific":false},'
                '{"name":"local","space_id":26,"is_thread_specific":true}]'
            )
        return ""


class TestAddressSpaceWatchpoint(GDBRemoteTestBase):
    """
    Test that a watchpoint in a non-default address space names the address
    space, and the thread for a thread specific one, in its packets, and that
    the value of the watched memory is read in that address space.
    """

    def setUp(self):
        super().setUp()
        self.server.responder = MyResponder()
        target = self.createTarget("a.yaml")
        self.gdb_process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), self.gdb_process, [lldb.eStateStopped]
        )
        self.stoppoints = self.server.responder.stoppoints
        self.reads = self.server.responder.reads

    def test_watchpoint(self):
        self.expect(
            "watchpoint set expression --address-space global -w write -s 4 "
            "-- 0x1000",
            substrs=[
                "Watchpoint created",
                "addr = 0x00001000, address space = 1, size = 4",
            ],
        )
        self.assertEqual(self.stoppoints, ["Z2,1000,4;address_space:1;"])
        # The watchpoint has the value of the memory when it is set.
        self.assertEqual(self.reads, ["m1000,4;address_space:1;"])

        # The stop of the thread is at the watchpoint, with the old and the new
        # value of the memory.
        self.assertSuccess(self.gdb_process.Continue())
        thread = self.gdb_process.GetSelectedThread()
        self.assertStopReason(thread.GetStopReason(), lldb.eStopReasonWatchpoint)
        target = self.gdb_process.GetTarget()
        watchpoint = target.GetWatchpointAtIndex(0)
        self.assertEqual(thread.GetStopReasonDataAtIndex(0), watchpoint.GetID())
        self.assertEqual(
            self.reads, ["m1000,4;address_space:1;", "m1000,4;address_space:1;"]
        )

        # Every packet of the watchpoint names its address space, also the ones
        # that lift it for the stop and that remove it.
        self.assertTrue(target.DeleteWatchpoint(watchpoint.GetID()))
        self.assertEqual(self.stoppoints[-1], "z2,1000,4;address_space:1;")
        for packet in self.stoppoints:
            self.assertRegex(packet, "^[zZ]2,1000,4;address_space:1;$")

    def test_value_has_the_size_of_its_type(self):
        # The expression is an int, of which the watchpoint watches one byte.
        self.expect(
            "watchpoint set expression --address-space global -w write -s 1 "
            "-- 0x3000",
            substrs=["size = 1", "new value: 42"],
        )
        self.assertEqual(self.stoppoints, ["Z2,3000,1;address_space:1;"])
        self.assertEqual(self.reads, ["m3000,4;address_space:1;"])

    def test_thread_specific(self):
        tid = self.gdb_process.GetSelectedThread().GetThreadID()
        self.runCmd(
            "watchpoint set expression --address-space local -w read -s 8 "
            "-- 0x2000"
        )
        self.assertEqual(
            self.stoppoints, ["Z3,2000,8;address_space:1a;thread:%x;" % tid]
        )

        # The same address in another address space is another watchpoint.
        self.runCmd(
            "watchpoint set expression --address-space global -w read -s 8 "
            "-- 0x2000"
        )
        self.assertEqual(
            self.stoppoints,
            [
                "Z3,2000,8;address_space:1a;thread:%x;" % tid,
                "Z3,2000,8;address_space:1;",
            ],
        )
        self.assertEqual(self.gdb_process.GetTarget().GetNumWatchpoints(), 2)

    def test_stop_names_the_address_space(self):
        # The same address has a watchpoint in the default address space and
        # in two other ones. The stop is at the one that the stop reply names.
        self.runCmd("watchpoint set expression -w write -s 4 -- 0x1000")
        self.runCmd(
            "watchpoint set expression --address-space global -w write -s 4 "
            "-- 0x1000"
        )
        self.runCmd(
            "watchpoint set expression --address-space local -w write -s 4 "
            "-- 0x1000"
        )
        target = self.gdb_process.GetTarget()
        self.assertEqual(target.GetNumWatchpoints(), 3)

        for index, stop_reply in enumerate(
            [
                "T05thread:1;watch:1000;",
                "T05thread:1;watch:1000;watch_address_space:1;",
                "T05thread:1;watch:1000;watch_address_space:1a;",
                # The description has the address in base 10.
                "T05thread:1;reason:watchpoint;description:%s;"
                "watch_address_space:1a;" % "4096".encode().hex(),
            ]
        ):
            self.server.responder.stop_reply = stop_reply
            self.assertSuccess(self.gdb_process.Continue())
            thread = self.gdb_process.GetSelectedThread()
            self.assertStopReason(
                thread.GetStopReason(), lldb.eStopReasonWatchpoint, stop_reply
            )
            self.assertEqual(
                thread.GetStopReasonDataAtIndex(0),
                target.GetWatchpointAtIndex(min(index, 2)).GetID(),
                stop_reply,
            )

    def test_stop_in_address_space_without_watchpoint(self):
        # A watchpoint at the address in another address space is not the one
        # of the stop.
        self.runCmd(
            "watchpoint set expression --address-space global -w write -s 4 "
            "-- 0x1000"
        )
        self.server.responder.stop_reply = "T05thread:1;watch:1000;"
        self.assertSuccess(self.gdb_process.Continue())
        thread = self.gdb_process.GetSelectedThread()
        self.assertStopReason(thread.GetStopReason(), lldb.eStopReasonWatchpoint)
        self.assertNotEqual(
            thread.GetStopReasonDataAtIndex(0),
            self.gdb_process.GetTarget().GetWatchpointAtIndex(0).GetID(),
        )

    def test_thread_specific_of_two_threads(self):
        # The watchpoint resources of the process are by address space and
        # address, so two threads cannot watch the same address of a thread
        # specific address space.
        self.runCmd("thread select 1")
        self.runCmd(
            "watchpoint set expression --address-space local -w read -s 8 "
            "-- 0x2000"
        )
        self.runCmd("thread select 2")
        self.expect(
            "watchpoint set expression --address-space local -w read -s 8 "
            "-- 0x2000",
            error=True,
            substrs=["a watchpoint of another thread already watches address"],
        )
        self.assertEqual(len(self.stoppoints), 1)
        self.assertEqual(self.gdb_process.GetTarget().GetNumWatchpoints(), 1)

        # The thread can watch another address.
        self.runCmd(
            "watchpoint set expression --address-space local -w read -s 8 "
            "-- 0x3000"
        )
        self.assertEqual(len(self.stoppoints), 2)

    def test_unknown_address_space(self):
        self.expect(
            "watchpoint set expression --address-space other -- 0x1000",
            error=True,
            substrs=['invalid address space "other"'],
        )
        self.assertEqual(self.stoppoints, [])
