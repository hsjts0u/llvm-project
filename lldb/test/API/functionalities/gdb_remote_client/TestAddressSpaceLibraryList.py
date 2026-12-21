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
# The address that the object file of the library has for its first section.
LIBRARY_FILE_BASE = 0x1000


class MyResponder(MockGDBServerResponder):
    def __init__(self, library, address_space, multi_breakpoint, keys):
        MockGDBServerResponder.__init__(self)
        self.library = library
        self.address_space = address_space
        self.multi_breakpoint = multi_breakpoint
        # The keys that the stub gives for the library.
        self.keys = keys
        # The process loads the library when it first runs.
        self.loaded = False
        # Whether the process still has the library once it loaded it.
        self.listed = True
        self.breakpoints = []
        self.cleared_breakpoints = []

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
        if self.loaded and self.listed:
            library = {}
            if "pathname" in self.keys:
                library["pathname"] = self.library
            if "load_address" in self.keys:
                library["load_address"] = LIBRARY_BASE
            if "slide" in self.keys:
                library["slide"] = LIBRARY_BASE - LIBRARY_FILE_BASE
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
        self.cleared_breakpoints.append(packet)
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
# which the process has a copy of the library.
NODE_SPACE = 4
NODE_BASE = 0x3000


class TwoAddressSpacesResponder(MyResponder):
    """A stub that has the library in two address spaces, and whose thread
    runs the copy in the address space of its pointers."""

    def __init__(self, library):
        MyResponder.__init__(
            self, library, LIBRARY_SPACE, False, ("pathname", "load_address")
        )
        # The thread runs the library once the process has loaded it and runs
        # again.
        self.in_library = False
        # Whether the address space of the thread has the library.
        self.in_node = True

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
            # The library is listed once for each address space that has it.
            libraries.append(
                {
                    "pathname": self.library,
                    "load_address": LIBRARY_BASE,
                    "address_space": LIBRARY_SPACE,
                }
            )
            if self.in_node:
                libraries.append(
                    {
                        "pathname": self.library,
                        "load_address": NODE_BASE,
                        "address_space": NODE_SPACE,
                    }
                )
        return escape_binary(json.dumps({"library_infos": libraries}))

    def _respond_impl(self, packet):
        # The base dispatcher can't parse the "address_space:<hex-id>;" suffix,
        # so handle suffixed reads here.
        if packet and packet[0] in "mx" and "address_space:" in packet:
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

    def connect_with_library(
        self, address_space, multi_breakpoint=False, keys=("pathname", "load_address")
    ):
        """Connect to a stub that loads the library when the process runs, and
        run the process."""
        library = self.getBuildArtifact("library")
        self.yaml2obj("address_space_library.yaml", library)
        target = self.createTarget("a.yaml")
        self.server.responder = MyResponder(
            library, address_space, multi_breakpoint, keys
        )
        process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), process, [lldb.eStateStopped]
        )
        self.assertSuccess(process.Continue())
        self.assertState(process.GetState(), lldb.eStateStopped)
        return target

    def connect_with_breakpoint(
        self, address_space, multi_breakpoint=False, keys=("pathname", "load_address")
    ):
        """Connect as connect_with_library does, and set a breakpoint in the
        library."""
        target = self.connect_with_library(address_space, multi_breakpoint, keys)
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

    def test_slide(self):
        """A library that the stub gives a slide for is loaded where one that
        it gives the load address for is."""
        target = self.connect_with_breakpoint(LIBRARY_SPACE, keys=("pathname", "slide"))
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

    def test_slide_default_address_space(self):
        target = self.connect_with_breakpoint(None, keys=("pathname", "slide"))
        self.assertTrue(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        self.assertRegex(
            self.server.responder.breakpoints[0], "^Z0,%x,[0-9a-f]+$" % LIBRARY_BASE
        )

    def test_load_address_and_slide(self):
        """A library with both a load address and a slide is not loaded."""
        target = self.connect_with_library(
            None, keys=("pathname", "load_address", "slide")
        )
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())

    def test_no_load_address_or_slide(self):
        """A library with neither a load address nor a slide is not loaded."""
        target = self.connect_with_library(None, keys=("pathname",))
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())

    def test_no_pathname(self):
        """A library without a path is not loaded."""
        target = self.connect_with_library(None, keys=("load_address",))
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())

    def test_unload_last_library(self):
        """A list without libraries unloads the library that the process had,
        and removes its breakpoint."""
        target = self.connect_with_breakpoint(None)
        process = target.GetProcess()
        self.assertEqual(target.GetNumModules(), 2)
        self.server.responder.listed = False
        self.assertSuccess(process.Continue())
        self.assertEqual(target.GetNumModules(), 1)
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        cleared = self.server.responder.cleared_breakpoints
        self.assertEqual(len(cleared), 1)
        self.assertRegex(cleared[0], "^z0,%x,[0-9a-f]+$" % LIBRARY_BASE)

    def test_invalid_address_space(self):
        """A library whose address space is not a number is not loaded, rather
        than loaded in the default address space."""
        target = self.connect_with_library("bogus")
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())

    def connect_with_two_address_spaces(self):
        """Connect to a stub that has the library in two address spaces when
        the process runs, and run the process."""
        library = self.getBuildArtifact("library")
        self.yaml2obj("address_space_library.yaml", library)
        target = self.createTarget("a.yaml")
        self.server.responder = TwoAddressSpacesResponder(library)
        process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), process, [lldb.eStateStopped]
        )
        self.assertSuccess(process.Continue())
        self.assertState(process.GetState(), lldb.eStateStopped)
        return target

    # The section load list has the library at its address in each address
    # space.
    LIBRARY_LOAD = "address space = %d, addr = 0x%016x" % (LIBRARY_SPACE, LIBRARY_BASE)
    NODE_LOAD = "address space = %d, addr = 0x%016x" % (NODE_SPACE, NODE_BASE)

    def set_breakpoint_in_two_address_spaces(self, target):
        """Set a breakpoint in the function of the library, and check that the
        client sends a packet for the copy in each address space."""
        self.runCmd("settings set target.process.use-delayed-breakpoints false")
        breakpoint = target.BreakpointCreateByName("foo")
        self.assertEqual(breakpoint.GetNumLocations(), 1)
        breakpoints = self.server.responder.breakpoints
        self.assertEqual(len(breakpoints), 2)
        self.assertRegex(
            breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )
        self.assertRegex(
            breakpoints[1],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (NODE_BASE, NODE_SPACE),
        )
        return breakpoint

    def test_two_address_spaces(self):
        """A library that is listed in two address spaces is loaded in both.
        The pc of a thread is in the address space that lists the thread, so
        it is code of the copy that this address space has."""
        target = self.connect_with_two_address_spaces()
        process = target.GetProcess()
        self.assertEqual(target.GetNumModules(), 2)
        # The list is in the order of the address spaces.
        self.expect(
            "target dump section-load-list",
            substrs=[self.NODE_LOAD, self.LIBRARY_LOAD],
        )

        # A breakpoint in the function of the library has one location, with a
        # site in each copy of the library. The stub does not put a breakpoint
        # in a copy that the client did not name.
        breakpoint = self.set_breakpoint_in_two_address_spaces(target)

        # The thread stops with the pointer at which it runs the function. The
        # stop is at the breakpoint, and the frame is in the function.
        self.assertSuccess(process.Continue())
        thread = process.GetThreadAtIndex(0)
        self.assertStopReason(thread.GetStopReason(), lldb.eStopReasonBreakpoint)
        self.assertEqual(thread.GetStopReasonDataAtIndex(0), breakpoint.GetID())
        frame = thread.GetFrameAtIndex(0)
        self.assertEqual(frame.GetFunctionName(), "foo")
        # The pc is the pointer of the thread, an address of the copy that the
        # thread runs. It is the first address of the library, which is not an
        # address of the default address space.
        self.assertEqual(frame.FindRegister("rip").GetValueAsUnsigned(), NODE_BASE)
        pc_address = frame.GetPCAddress()
        self.assertEqual(pc_address.GetFileAddress(), 0x1000)
        self.assertEqual(pc_address.GetModule().GetFileSpec().GetFilename(), "library")

        # The pc of the frame is that pointer, for the API and for a backtrace.
        self.assertEqual(frame.GetPC(), NODE_BASE)
        self.expect("thread backtrace", substrs=["frame #0: 0x%016x" % NODE_BASE])

        # The library has no load address without an address space, so LLDB
        # does not pick one of the copies where it has no thread or address
        # space to pick it with.
        self.assertEqual(
            pc_address.GetLoadAddress(target), lldb.LLDB_INVALID_ADDRESS
        )
        self.assertEqual(
            pc_address.GetSection().GetLoadAddress(target),
            lldb.LLDB_INVALID_ADDRESS,
        )
        self.expect(
            "disassemble --name foo",
            error=True,
            substrs=["Failed to disassemble memory"],
        )

    def test_unload_from_one_address_space(self):
        """A library that is no longer listed in an address space is unloaded
        there, and stays loaded in the other one."""
        target = self.connect_with_two_address_spaces()
        process = target.GetProcess()
        breakpoint = self.set_breakpoint_in_two_address_spaces(target)
        self.server.responder.in_node = False
        self.server.responder.loaded = False
        self.assertSuccess(process.Continue())
        self.assertEqual(target.GetNumModules(), 2)
        # The breakpoint keeps its location, and loses the site of the copy
        # that was unloaded only.
        self.assertEqual(breakpoint.GetNumLocations(), 1)
        cleared = self.server.responder.cleared_breakpoints
        self.assertEqual(len(cleared), 1)
        self.assertRegex(
            cleared[0],
            "^z0,%x,[0-9a-f]+;address_space:%x;$" % (NODE_BASE, NODE_SPACE),
        )
        self.expect("target dump section-load-list", substrs=[self.LIBRARY_LOAD])
        self.expect(
            "target dump section-load-list",
            matching=False,
            substrs=[self.NODE_LOAD],
        )
