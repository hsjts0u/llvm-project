import json
import re

import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase

# The address space that the stub loads the library in, and the address of its
# section there.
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
            "qXfer:libraries:read+"
        )
        if self.multi_breakpoint:
            features += ";jMultiBreakpoint+"
        return features

    def qXferRead(self, obj, annex, offset, length):
        if obj != "libraries":
            return None, False
        if not self.loaded:
            return "<library-list/>", False
        return (
            '<library-list><library name="%s"><section address="0x%x"%s/>'
            "</library></library-list>"
            % (self.library, LIBRARY_BASE, self.address_space),
            False,
        )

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


class TestAddressSpaceLibraryList(GDBRemoteTestBase):
    """
    Test that a library whose section names an address space in the library
    list is loaded in that address space.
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
        target = self.connect_with_breakpoint(' address_space="%d"' % LIBRARY_SPACE)
        # The code is at its address in the address space of the library only.
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

    def test_address_space_multi_breakpoint(self):
        """A request of a jMultiBreakpoint packet names the address space too."""
        self.connect_with_breakpoint(
            ' address_space="%d"' % LIBRARY_SPACE, multi_breakpoint=True
        )
        self.assertRegex(
            self.server.responder.breakpoints[0],
            "^Z0,%x,[0-9a-f]+;address_space:%x;$" % (LIBRARY_BASE, LIBRARY_SPACE),
        )

    def test_default_address_space(self):
        target = self.connect_with_breakpoint("")
        self.assertTrue(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
        self.assertRegex(
            self.server.responder.breakpoints[0], "^Z0,%x,[0-9a-f]+$" % LIBRARY_BASE
        )

    def test_invalid_address_space(self):
        """A library whose address space is not a number is not loaded, rather
        than loaded in the default address space."""
        target = self.connect_with_library(' address_space="bogus"')
        self.assertFalse(target.ResolveLoadAddress(LIBRARY_BASE).GetSection().IsValid())
