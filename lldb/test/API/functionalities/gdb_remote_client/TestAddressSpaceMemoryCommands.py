import lldb
from lldbsuite.test.lldbtest import *
from lldbsuite.test.decorators import *
from lldbsuite.test.gdbclientutils import *
from lldbsuite.test.lldbgdbclient import GDBRemoteTestBase


class MyResponder(MockGDBServerResponder):
    def __init__(self):
        super().__init__()
        self.packets = []

    def qSupported(self, client_supported):
        return "PacketSize=3fff;QStartNoAckMode+;address-spaces+"

    def qHostInfo(self):
        return "ptrsize:8;endian:little;"

    def _respond_impl(self, packet):
        # The base dispatcher can't parse the "address_space:<hex-id>;" suffix,
        # so handle suffixed reads and writes here.
        if packet and packet[0] in "mM" and "address_space:" in packet:
            self.packets.append(packet)
            if packet[0] == "M":
                return "OK"
            size = int(packet[1:].split(";")[0].split(",")[1], 16)
            # Every address holds the string "hi".
            return (b"hi\0\0" * size)[:size].hex()
        return super()._respond_impl(packet)

    def readMemory(self, addr, length):
        self.packets.append("m%x,%x" % (addr, length))
        return "00" * length

    def other(self, packet):
        if packet == "jAddressSpacesInfo":
            return escape_binary(
                '[{"name":"global","space_id":1,"is_thread_specific":false},'
                '{"name":"shared","space_id":2,"is_thread_specific":false},'
                '{"name":"local","space_id":26,"is_thread_specific":true}]'
            )
        return ""


class TestAddressSpaceMemoryCommands(GDBRemoteTestBase):
    """
    Test that "memory read" and "memory write" with --address-space name the
    address space, and the selected thread for a thread specific one, in
    their packets.
    """

    def setUp(self):
        super().setUp()
        self.server.responder = MyResponder()
        target = self.createTarget("a.yaml")
        self.gdb_process = self.connect(target)
        lldbutil.expect_state_changes(
            self, self.dbg.GetListener(), self.gdb_process, [lldb.eStateStopped]
        )
        self.packets = self.server.responder.packets
        del self.packets[:]

    def take_packets(self):
        packets = list(self.packets)
        del self.packets[:]
        return packets

    def test_read(self):
        self.expect(
            "memory read --address-space global --format hex --size 4 "
            "--count 1 0x1000",
            substrs=["0x00001000: 0x00006968"],
        )
        self.assertEqual(self.take_packets(), ["m1000,4;address_space:1;"])

        # A read with no address goes on in the same address space.
        self.expect(
            "memory read --format hex --size 4 --count 1",
            substrs=["0x00001004: 0x00006968"],
        )
        self.assertEqual(self.take_packets(), ["m1004,4;address_space:1;"])

        # With the option, it goes on in the address space of the option.
        self.expect(
            "memory read --address-space shared --format hex --size 4 --count 1",
            substrs=["0x00001008: 0x00006968"],
        )
        self.assertEqual(self.take_packets(), ["m1008,4;address_space:2;"])

        # "local" is thread specific, so the packet names the selected thread.
        tid = self.gdb_process.GetSelectedThread().GetThreadID()
        self.expect(
            "memory read --address-space local --format hex --size 4 "
            "--count 1 0x1000",
            substrs=["0x00001000: 0x00006968"],
        )
        self.assertEqual(
            self.take_packets(), ["m1000,4;address_space:1a;thread:%x;" % tid]
        )

        # Without the option, the read is in the default address space.
        self.runCmd("memory read --format hex --size 4 --count 1 0x100000")
        packets = self.take_packets()
        self.assertTrue(packets)
        for packet in packets:
            self.assertNotIn("address_space", packet)

    def test_read_c_string(self):
        self.expect(
            "memory read --address-space global --format c-string 0x1000",
            substrs=['0x00001000: "hi"'],
        )
        packets = self.take_packets()
        self.assertTrue(packets)
        for packet in packets:
            self.assertTrue(packet.endswith(";address_space:1;"), packet)

    def test_read_type(self):
        self.runCmd("expression struct $pair { int first; int second; };")
        self.take_packets()
        self.expect(
            "memory read --address-space global --type $pair --count 2 0x1000",
            substrs=[
                "($pair) 0x1000 = (first = 26984, second = 26984)",
                "($pair) 0x1008 = (first = 26984, second = 26984)",
            ],
        )
        self.assertEqual(
            self.take_packets(),
            ["m1000,8;address_space:1;", "m1008,8;address_space:1;"],
        )

    def test_write(self):
        self.runCmd("memory write --address-space global 0x1000 0xaa 0xbb")
        tid = self.gdb_process.GetSelectedThread().GetThreadID()
        self.runCmd(
            "memory write --address-space local --format c-string 0x2000 hi"
        )
        self.assertEqual(
            self.take_packets(),
            [
                "M1000,2;address_space:1;:aabb",
                "M2000,3;address_space:1a;thread:%x;:686900" % tid,
            ],
        )

    def test_read_show_tags(self):
        # The memory tags of an address are the ones of the default address
        # space.
        self.expect(
            "memory read --address-space global --show-tags 0x1000",
            error=True,
            substrs=["--show-tags is only supported in the default address space"],
        )
        self.assertEqual(self.take_packets(), [])

    def test_unknown_address_space(self):
        self.expect(
            "memory read --address-space other 0x1000",
            error=True,
            substrs=['invalid address space "other"'],
        )
        self.expect(
            "memory write --address-space other 0x1000 0xaa",
            error=True,
            substrs=['invalid address space "other"'],
        )
        self.assertEqual(self.take_packets(), [])
