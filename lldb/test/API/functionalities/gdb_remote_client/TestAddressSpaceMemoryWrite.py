import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase


class TestAddressSpaceMemoryWrite(GDBRemoteTestBase):
    """
    Test that a write to a non-default address space names the address space,
    and the thread for a thread specific one, in the "M" packet.
    """

    def test(self):
        address_spaces_json = (
            '[{"name":"global","space_id":1,"is_thread_specific":false},'
            '{"name":"local","space_id":26,"is_thread_specific":true}]'
        )

        class MyResponder(MockGDBServerResponder):
            def __init__(self):
                super().__init__()
                self.writes = []

            def qSupported(self, client_supported):
                return "PacketSize=3fff;QStartNoAckMode+;address-spaces+"

            def qHostInfo(self):
                return "ptrsize:8;endian:little;"

            def _respond_impl(self, packet):
                # The base dispatcher can't parse the "address_space:<hex-id>;"
                # suffix, so handle suffixed writes here.
                if packet and packet[0] == "M" and "address_space:" in packet:
                    self.writes.append(packet)
                    return "OK"
                return super()._respond_impl(packet)

            def other(self, packet):
                if packet == "jAddressSpacesInfo":
                    return escape_binary(address_spaces_json)
                return ""

        self.server.responder = MyResponder()
        target = self.dbg.CreateTarget("")
        process = self.connect(target)
        writes = self.server.responder.writes

        error = lldb.SBError()
        data = b"\xaa\xbb\xcc\xdd"
        self.assertEqual(
            process.WriteMemory(lldb.SBProcessAddress(0x1000, 1), data, error), 4
        )
        self.assertSuccess(error)

        # "local" is thread specific, so the packet names the thread too.
        thread = process.GetThreadAtIndex(0)
        self.assertTrue(thread.IsValid())
        self.assertEqual(
            process.WriteMemory(lldb.SBProcessAddress(0x1000, 26, thread), data, error),
            4,
        )
        self.assertSuccess(error)

        self.assertEqual(
            writes,
            [
                "M1000,4;address_space:1;:aabbccdd",
                "M1000,4;address_space:1a;thread:%x;:aabbccdd" % thread.GetThreadID(),
            ],
        )

        # A thread specific space without a thread is an error, not a write.
        process.WriteMemory(lldb.SBProcessAddress(0x1000, 26), data, error)
        self.assertTrue(error.Fail())
        self.assertIn("thread specific", error.GetCString())

        # So is an address space that the server did not report.
        process.WriteMemory(lldb.SBProcessAddress(0x1000, 7), data, error)
        self.assertTrue(error.Fail())
        self.assertEqual(len(writes), 2)
