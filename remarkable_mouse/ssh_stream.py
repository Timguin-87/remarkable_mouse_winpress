"""
Helpers for the SSH connection to the tablet.

The tablet's SSH server writes every input frame as a small TCP segment.
Nagle's algorithm on its socket then holds the next small write until Windows
has acknowledged the previous one, and Windows delays acknowledgements by up
to 40 ms by default.  With only the finger stream active that turns a steady
85 Hz panel into bursts of frames every 40 to 50 ms.  Windows allows the ACK
frequency to be set per socket; acknowledging every segment at once lets the
tablet send each frame as soon as it has it.
"""
import ctypes
import logging
import sys

log = logging.getLogger("remouse")

# Winsock: SIO_TCP_SET_ACK_FREQUENCY = _WSAIOW(IOC_VENDOR, 23)
SIO_TCP_SET_ACK_FREQUENCY = 0x98000017
SOCKET_ERROR = -1


def set_immediate_ack(sock) -> bool:
    """
    Make Windows acknowledge every TCP segment on `sock` immediately
    (TcpDelayedAckFrequency = 1).  Returns True on success; a no-op on other
    platforms.
    """
    if sys.platform != "win32":
        return False
    try:
        ws2 = ctypes.WinDLL("ws2_32", use_last_error=True)
        ws2.WSAIoctl.restype = ctypes.c_int
        ws2.WSAIoctl.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p,
        ]
        ws2.WSAGetLastError.restype = ctypes.c_int
        returned = ctypes.c_uint32(0)
        # TCP_ACK_FREQUENCY_PARAMETERS { UCHAR TcpDelayedAckFrequency; }
        for buf in (ctypes.c_ubyte(1), ctypes.c_uint32(1)):
            rc = ws2.WSAIoctl(sock.fileno(), SIO_TCP_SET_ACK_FREQUENCY,
                              ctypes.byref(buf), ctypes.sizeof(buf),
                              None, 0, ctypes.byref(returned), None, None)
            if rc != SOCKET_ERROR:
                log.debug("TCP ACK frequency set to 1 (immediate ACKs)")
                return True
            err = ws2.WSAGetLastError()
        log.warning("Could not set TCP ACK frequency (WSA error %d)", err)
    except Exception as exc:
        log.warning("Could not set TCP ACK frequency: %s", exc)
    return False


def tune_connection(client) -> bool:
    """Apply set_immediate_ack() to a connected paramiko SSHClient."""
    transport = client.get_transport()
    sock = getattr(transport, "sock", None)
    return set_immediate_ack(sock) if sock is not None else False


def open_event_stream(client, device_path: str):
    """Return a file-like object streaming the raw evdev bytes of device_path."""
    return client.exec_command("cat " + device_path)[1]
