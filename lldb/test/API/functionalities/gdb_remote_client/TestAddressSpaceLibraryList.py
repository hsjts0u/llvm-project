import json
import re

import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase

# The address space that the stub loads the library in, and the address of the
# library there.
LIBRARY_SPACE = 5
LIBRARY_BASE = 0x401000


class MyResponder(MockGDBServerResponder):
    def __init__(self, library, address_space, multi_breakpoint):
        MockGDBServerResponder.__init__(self)
        self.library = library
        self.address_space = address_space
        self.multi_breakpoint = multi_breakpoint
        # The process loads the library when it first runs.
        self.loaded = False
        self.breakpoints = []

    def qSupported(self, client_supported):
        features = (
            "PacketSize=3fff;QStartNoAckMode+;address-spaces+;"
            "jDynamicLoaderLibraryInfo+"
        )
        if self.multi_breakpoint:
            features += ";jMultiBreakpoint+"
        return features

    def library_info(self):
        libraries = []
        if self.loaded:
            library = {"pathname": self.library, "load_address": LIBRARY_BASE}
            if self.address_space is not None:
                library["address_space"] = self.address_space
            libraries.append(library)
        return escape_binary(json.dumps({"library_infos": libraries}))

    def cont(self):
        self.loaded = True
        # The stop tells the client to read the library list.
        return "T05thread:1;library:1;"

    def vCont(self, packet):
        return self.cont()

    def setBreakpoint(self, packet):
        self.breakpoints.append(packet)
        return "OK"

    def clearBreakpoint(self, packet):
        return "OK"

    def other(self, packet):
        if packet == "jDynamicLoaderLibraryInfo":
            return self.library_info()
        if packet == "jAddressSpacesInfo":
            return escape_binary(
                '[{"name":"library","space_id":%d,"is_thread_specific":false}]'
                % LIBRARY_SPACE
            )
        if packet.startswith("jMultiBreakpoint:"):
            # The JSON of the packet is escaped, but a request has nothing to
            # escape.
            requests = re.findall('"([Zz][^"]*)"', packet)
            self.breakpoints += [r for r in requests if r.startswith("Z")]
            return escape_binary(json.dumps({"results": ["OK"] * len(requests)}))
        return ""


# The address space of the pointers of the thread, and the address there at
# which the process maps the code of the library.
NODE_SPACE = 4
NODE_BASE = 0x3000


class MappedCodeResponder(MyResponder):
    """A stub whose thread runs the library at another address than the one
    that the library is loaded at, in the address space of its pointers."""

    def __init__(self, library):
        MyResponder.__init__(self, library, LIBRARY_SPACE, False)
        self.memory_reads = []
        # The thread runs the library once the process has loaded it and runs
        # again.
        self.in_library = False

    def qHostInfo(self):
        return "ptrsize:8;endian:little;"

    # The registers that the unwinder asks for, as (name, generic name, DWARF
    # number).
    REGISTERS = (("rip", "pc", 16), ("rsp", "sp", 7), ("rbp", "fp", 6))

    def qRegisterInfo(self, num):
        if num >= len(self.REGISTERS):
            return "E45"
        name, generic, dwarf = self.REGISTERS[num]
        return (
            "name:%s;bitsize:64;offset:%d;encoding:uint;format:hex;"
            "set:General Purpose Registers;generic:%s;ehframe:%d;dwarf:%d;"
            % (name, num * 8, generic, dwarf, dwarf)
        )

    def pc(self):
        # The thread is at the first instruction of the library, where the
        # address space of its pointers has it.
        return NODE_BASE if self.in_library else 0

    def readRegisters(self):
        return "".join(self.readRegister(num) for num in range(len(self.REGISTERS)))

    def readRegister(self, register):
        return self.pc().to_bytes(8, "little").hex() if register == 0 else "00" * 8

    def library_info(self):
        libraries = []
        if self.loaded:
            libraries.append(
                {
                    "pathname": self.library,
                    "load_address": LIBRARY_BASE,
                    "address_space": LIBRARY_SPACE,
                    "mapped_at": [
                        {
                            "address_space": NODE_SPACE,
                            "load_address": NODE_BASE,
                            "size": 0x1000,
                        }
                    ],
                }
            )
        return escape_binary(json.dumps({"library_infos": libraries}))

    def _respond_impl(self, packet):
        # The base dispatcher can't parse the "address_space:<hex-id>;" suffix,
        # so handle suffixed reads here.
        if packet and packet[0] in "mx" and "address_space:" in packet:
            self.memory_reads.append(packet)
            return "E01"
        return super()._respond_impl(packet)

    def cont(self):
        if not self.loaded:
            return MyResponder.cont(self)
        self.in_library = True
        return "T05thread:1;reason:breakpoint;"

    def other(self, packet):
        if packet == "jAddressSpacesInfo":
            return escape_binary(
                json.dumps(
                    [
                        {
                            "name": "library",
                            "space_id": LIBRARY_SPACE,
                            "is_thread_specific": False,
                        },
                        {
                            "name": "node",
                            "space_id": NODE_SPACE,
                            "is_thread_specific": False,
                            "threads": [1],
                        },
                    ]
                )
            )
        return MyResponder.other(self, packet)


class TestAddressSpaceLibraryList(GDBRemoteTestBase):
    """
    Test that a library is loaded in the address space that the library info
    names.
    """

    def connect_with_library(self, address_space, multi_breakpoint=False):
        """Connect to a stub that loads the library when the process runs, and
        run the process."""
        library = self.getBuildArtifact("library")
        self.yaml2obj("address_space_library.yaml", library)
        target = self.createTarget("a.yaml")
        self.server.responder = MyResponder(library, address_space, multi_breakpoint)
        process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), process, [lldb.eStateStopped]
        )
        self.assertSuccess(process.Continue())
        self.assertState(process.GetState(), lldb.eStateStopped)
        return target

    def connect_with_breakpoint(self, address_space, multi_breakpoint=False):
        """Connect as connect_with_library does, and set a breakpoint in the
        library."""
        target = self.connect_with_library(address_space, multi_breakpoint)
        process = target.GetProcess()
        # Without a batch, send the breakpoint packet when the breakpoint is
        # set. A batch is sent when the process resumes.
        self.runCmd(
            "settings set target.process.use-delayed-breakpoints %s"
            % ("true" if multi_breakpoint else "false")
        )
        breakpoint = target.BreakpointCreateByName("foo")
        self.assertEqual(breakpoint.GetNumLocations(), 1)
        if multi_breakpoint:
            self.assertEqual(len(self.server.responder.breakpoints), 0)
            self.assertSuccess(process.Continue())
        self.assertEqual(len(self.server.responder.breakpoints), 1)
        return target

    def test_address_space(self):
        target = self.connect_with_breakpoint(LIBRARY_SPACE)
        # The code is at its address in the address space of the library only.
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

    def test_address_space_multi_breakpoint(self):
        """A request of a jMultiBreakpoint packet names the address space too."""
        self.connect_with_breakpoint(LIBRARY_SPACE, multi_breakpoint=True)
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

    def test_default_address_space(self):
        target = self.connect_with_breakpoint(None)
        self.assertTrue(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        self.assertRegex(
            self.server.responder.breakpoints[0], "^Z0,%x,[0-9a-f]+$" % LIBRARY_BASE
        )

    def test_invalid_address_space(self):
        """A library whose address space is not a number is not loaded, rather
        than loaded in the default address space."""
        target = self.connect_with_library("bogus")
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())

    def test_mapped_code(self):
        """The pc of a thread is in the address space that lists the thread,
        where the process maps the code of the library. It is code of the
        library, at the address that the library is loaded at."""
        library = self.getBuildArtifact("library")
        self.yaml2obj("address_space_library.yaml", library)
        target = self.createTarget("a.yaml")
        self.server.responder = MappedCodeResponder(library)
        process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), process, [lldb.eStateStopped]
        )
        self.assertSuccess(process.Continue())
        self.assertState(process.GetState(), lldb.eStateStopped)

        # A breakpoint in the function of the library is at the address that
        # the library is loaded at.
        self.runCmd("settings set target.process.use-delayed-breakpoints false")
        breakpoint = target.BreakpointCreateByName("foo")
        self.assertEqual(breakpoint.GetNumLocations(), 1)
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

        # The thread stops with the pointer at which it runs the function. The
        # stop is at the breakpoint, and the frame is in the function.
        self.assertSuccess(process.Continue())
        thread = process.GetThreadAtIndex(0)
        self.assertStopReason(thread.GetStopReason(), lldb.eStopReasonBreakpoint)
        self.assertEqual(thread.GetStopReasonDataAtIndex(0), breakpoint.GetID())
        frame = thread.GetFrameAtIndex(0)
        self.assertEqual(frame.GetFunctionName(), "foo")
        # The pc is the first address of the library, which is not an address
        # of the default address space.
        pc_address = frame.GetPCAddress()
        self.assertEqual(pc_address.GetFileAddress(), 0x1000)
        self.assertEqual(pc_address.GetModule().GetFileSpec().GetFilename(), "library")
