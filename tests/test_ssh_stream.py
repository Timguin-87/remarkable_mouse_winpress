"""
Tests for the SSH connection tuning.  Run with:  python -m unittest tests.test_ssh_stream
"""
import socket
import sys
import unittest

from remarkable_mouse import ssh_stream


class ImmediateAck(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_ioctl_succeeds_on_a_connected_socket(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.create_connection(server.getsockname())
        peer, _ = server.accept()
        try:
            self.assertTrue(ssh_stream.set_immediate_ack(client))
            self.assertTrue(ssh_stream.set_immediate_ack(peer))
        finally:
            peer.close()
            client.close()
            server.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_ioctl_fails_cleanly_on_a_closed_socket(self):
        s = socket.socket()
        s.close()
        self.assertFalse(ssh_stream.set_immediate_ack(s))

    def test_tune_connection_without_socket(self):
        class Transport:
            pass

        class Client:
            def get_transport(self):
                return Transport()

        self.assertFalse(ssh_stream.tune_connection(Client()))


if __name__ == "__main__":
    unittest.main()
