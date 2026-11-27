"""
Record how this laptop's own precision touchpad turns finger contacts into
mouse buttons (manual tool, not run by unittest).

It listens to the touchpad's raw contact reports and to the mouse buttons
Windows produces from them, and prints both on one timeline.  That shows
exactly how the laptop does tap, double tap and tap-and-drag, so remouse's
trackpad mode can be tuned to feel the same:
  - how long after the finger lifts the button goes down, and how long a
    plain tap keeps it down (the tap-and-drag window)
  - how late the second touch may come and still start a drag
  - whether the button is released at once when a drag's finger lifts

A window titled "Tap here" opens.  Keep the cursor over it and do these on
the LAPTOP's touchpad, pausing two seconds between each:
  1. three single taps
  2. three double taps
  3. three times: tap, touch again and hold for a second, move, lift
  4. tap, then touch and move after a slightly longer wait each time,
     until it no longer drags
Then press Ctrl+C in this console and copy the output.

Run from the project root with the build environment's Python:
    .venv-build\\Scripts\\python.exe tests\\live_touchpad_probe.py
"""
import argparse
import ctypes
import struct
import sys
import time
from ctypes import wintypes as wt

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

WM_DESTROY, WM_QUIT, WM_INPUT = 0x0002, 0x0012, 0x00FF
WM_MOUSEMOVE = 0x0200
BUTTONS = {0x0201: "LEFT DOWN", 0x0202: "LEFT UP", 0x0204: "RIGHT DOWN", 0x0205: "RIGHT UP",
           0x0207: "MIDDLE DOWN", 0x0208: "MIDDLE UP"}
WH_MOUSE_LL = 14
LLMHF_INJECTED = 0x01
RIM_TYPEHID = 2
RID_INPUT = 0x10000003
RIDI_PREPARSEDDATA, RIDI_DEVICENAME, RIDI_DEVICEINFO = 0x20000005, 0x20000007, 0x2000000B
RIDEV_INPUTSINK = 0x00000100
HIDP_STATUS_SUCCESS = 0x00110000
PAGE_GENERIC, PAGE_DIGITIZER = 0x01, 0x0D
USAGE_TOUCHPAD, USAGE_TIP, USAGE_CONTACT_ID, USAGE_CONTACT_COUNT = 0x05, 0x42, 0x51, 0x54
USAGE_X, USAGE_Y = 0x30, 0x31


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", wt.WPARAM)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD), ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]


class RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("hDevice", wt.HANDLE), ("dwType", wt.DWORD)]


class RID_DEVICE_INFO(ctypes.Structure):
    # The HID member of the union; the union is 24 bytes (keyboard is the largest member).
    _fields_ = [("cbSize", wt.DWORD), ("dwType", wt.DWORD),
                ("dwVendorId", wt.DWORD), ("dwProductId", wt.DWORD), ("dwVersionNumber", wt.DWORD),
                ("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("pad", wt.DWORD * 2)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", wt.USHORT), ("UsagePage", wt.USHORT), ("InputReportByteLength", wt.USHORT),
                ("OutputReportByteLength", wt.USHORT), ("FeatureReportByteLength", wt.USHORT),
                ("Reserved", wt.USHORT * 17), ("NumberLinkCollectionNodes", wt.USHORT),
                ("NumberInputButtonCaps", wt.USHORT), ("NumberInputValueCaps", wt.USHORT),
                ("NumberInputDataIndices", wt.USHORT), ("NumberOutputButtonCaps", wt.USHORT),
                ("NumberOutputValueCaps", wt.USHORT), ("NumberOutputDataIndices", wt.USHORT),
                ("NumberFeatureButtonCaps", wt.USHORT), ("NumberFeatureValueCaps", wt.USHORT),
                ("NumberFeatureDataIndices", wt.USHORT)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [("UsagePage", wt.USHORT), ("ReportID", ctypes.c_ubyte), ("IsAlias", ctypes.c_ubyte),
                ("BitField", wt.USHORT), ("LinkCollection", wt.USHORT), ("LinkUsage", wt.USHORT),
                ("LinkUsagePage", wt.USHORT), ("IsRange", ctypes.c_ubyte), ("IsStringRange", ctypes.c_ubyte),
                ("IsDesignatorRange", ctypes.c_ubyte), ("IsAbsolute", ctypes.c_ubyte),
                ("HasNull", ctypes.c_ubyte), ("Reserved", ctypes.c_ubyte), ("BitSize", wt.USHORT),
                ("ReportCount", wt.USHORT), ("Reserved2", wt.USHORT * 5),
                ("UnitsExp", wt.ULONG), ("Units", wt.ULONG),
                ("LogicalMin", wt.LONG), ("LogicalMax", wt.LONG),
                ("PhysicalMin", wt.LONG), ("PhysicalMax", wt.LONG),
                # union: for a single usage, UsageMin holds the usage
                ("UsageMin", wt.USHORT), ("UsageMax", wt.USHORT), ("StringMin", wt.USHORT),
                ("StringMax", wt.USHORT), ("DesignatorMin", wt.USHORT), ("DesignatorMax", wt.USHORT),
                ("DataIndexMin", wt.USHORT), ("DataIndexMax", wt.USHORT)]


assert ctypes.sizeof(HIDP_CAPS) == 64 and ctypes.sizeof(HIDP_VALUE_CAPS) == 72
assert ctypes.sizeof(RID_DEVICE_INFO) == 32

user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.DestroyWindow.argtypes = [wt.HWND]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.MsgWaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD]
user32.MsgWaitForMultipleObjects.restype = wt.DWORD
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.GetRawInputDeviceList.restype = wt.UINT
user32.GetRawInputDeviceList.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
user32.GetRawInputDeviceInfoW.restype = wt.UINT
user32.GetRawInputDeviceInfoW.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT)]
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT]
user32.GetRawInputData.restype = wt.UINT
user32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
user32.GetDoubleClickTime.restype = wt.UINT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
hid.HidP_GetCaps.restype = ctypes.c_long
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetValueCaps.restype = ctypes.c_long
hid.HidP_GetValueCaps.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wt.USHORT), ctypes.c_void_p]
hid.HidP_GetUsageValue.restype = ctypes.c_long
hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, wt.USHORT, ctypes.POINTER(wt.ULONG),
                                   ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]
hid.HidP_GetUsages.restype = ctypes.c_long
hid.HidP_GetUsages.argtypes = [ctypes.c_int, wt.USHORT, wt.USHORT, ctypes.c_void_p, ctypes.POINTER(wt.ULONG),
                               ctypes.c_void_p, ctypes.c_void_p, wt.ULONG]


def ok(status):
    return (status & 0xFFFFFFFF) == HIDP_STATUS_SUCCESS


# ---------------------------------------------------------------------------
# Timeline output
# ---------------------------------------------------------------------------

T0 = time.perf_counter()
_last = [None]


def log(text):
    now = time.perf_counter() - T0
    delta = "" if _last[0] is None else f"+{(now - _last[0]) * 1000:.0f} ms"
    _last[0] = now
    print(f"{now:8.3f} {delta:>10}  {text}", flush=True)


# ---------------------------------------------------------------------------
# Touchpad contacts (raw HID)
# ---------------------------------------------------------------------------

def _mm_per_unit(vc):
    span_l = vc.LogicalMax - vc.LogicalMin
    span_p = vc.PhysicalMax - vc.PhysicalMin
    base = {1: 10.0, 3: 25.4}.get(vc.Units & 0xF)        # centimetres or inches, in mm
    if span_l <= 0 or span_p <= 0 or base is None:
        return None
    exp = vc.UnitsExp & 0xF
    if exp > 7:
        exp -= 16
    return span_p * (10.0 ** exp) * base / span_l


class Touchpad:
    def __init__(self, handle):
        size = wt.UINT(0)
        user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, ctypes.byref(size))
        self.pp = ctypes.create_string_buffer(max(1, size.value))
        got = user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, self.pp, ctypes.byref(size))
        if got in (0, 0xFFFFFFFF):
            raise OSError("no preparsed data for the touchpad")
        caps = HIDP_CAPS()
        if not ok(hid.HidP_GetCaps(self.pp, ctypes.byref(caps))):
            raise OSError("HidP_GetCaps failed")
        n = wt.USHORT(caps.NumberInputValueCaps)
        vcaps = (HIDP_VALUE_CAPS * max(1, n.value))()
        hid.HidP_GetValueCaps(0, vcaps, ctypes.byref(n), self.pp)
        values = [vcaps[i] for i in range(n.value)]
        self.collections = sorted({vc.LinkCollection for vc in values
                                   if vc.UsagePage == PAGE_DIGITIZER and vc.UsageMin == USAGE_CONTACT_ID})
        self.mm = {'x': None, 'y': None}
        self.size_mm = {'x': None, 'y': None}
        for vc in values:
            if vc.UsagePage == PAGE_GENERIC and vc.LinkCollection in self.collections:
                axis = {USAGE_X: 'x', USAGE_Y: 'y'}.get(vc.UsageMin)
                if axis and self.mm[axis] is None:
                    self.mm[axis] = _mm_per_unit(vc)
                    if self.mm[axis]:
                        self.size_mm[axis] = self.mm[axis] * (vc.LogicalMax - vc.LogicalMin)

    def distance(self, a, b):
        """Distance between two contact positions, in mm when the device reports its size."""
        mx, my = self.mm['x'] or 1.0, self.mm['y'] or 1.0
        return (((a[0] - b[0]) * mx) ** 2 + ((a[1] - b[1]) * my) ** 2) ** 0.5

    @property
    def unit(self):
        return "mm" if self.mm['x'] and self.mm['y'] else "units"

    def parse(self, report, length):
        """Returns ({contact id: (x, y)} touching, {contact ids lifted}) or None for other reports."""
        value = wt.ULONG(0)

        def get(page, collection, usage):
            st = hid.HidP_GetUsageValue(0, page, collection, usage, ctypes.byref(value), self.pp, report, length)
            return value.value if ok(st) else None

        count = get(PAGE_DIGITIZER, 0, USAGE_CONTACT_COUNT)
        if count is None:
            return None
        collections = self.collections[:count] if count else self.collections
        touching, lifted = {}, set()
        usages = (wt.USHORT * 16)()
        for lc in collections:
            cid = get(PAGE_DIGITIZER, lc, USAGE_CONTACT_ID)
            if cid is None:
                continue
            n = wt.ULONG(16)
            st = hid.HidP_GetUsages(0, PAGE_DIGITIZER, lc, usages, ctypes.byref(n), self.pp, report, length)
            if ok(st) and USAGE_TIP in list(usages[:n.value]):
                touching[cid] = (get(PAGE_GENERIC, lc, USAGE_X) or 0, get(PAGE_GENERIC, lc, USAGE_Y) or 0)
            else:
                lifted.add(cid)
        return touching, lifted - set(touching)


def find_touchpads():
    """[(handle, vendor id, product id)] of HID precision touchpads."""
    count = wt.UINT(0)
    user32.GetRawInputDeviceList(None, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST))
    devices = (RAWINPUTDEVICELIST * max(1, count.value))()
    got = user32.GetRawInputDeviceList(devices, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST))
    found = []
    for i in range(0 if got == 0xFFFFFFFF else got):
        if devices[i].dwType != RIM_TYPEHID:
            continue
        info = RID_DEVICE_INFO(cbSize=ctypes.sizeof(RID_DEVICE_INFO))
        size = wt.UINT(ctypes.sizeof(info))
        user32.GetRawInputDeviceInfoW(devices[i].hDevice, RIDI_DEVICEINFO, ctypes.byref(info), ctypes.byref(size))
        if info.usUsagePage == PAGE_DIGITIZER and info.usUsage == USAGE_TOUCHPAD:
            found.append((devices[i].hDevice, info.dwVendorId, info.dwProductId))
    return found


pads = {}           # device handle -> Touchpad
contacts = {}       # (device handle, contact id) -> {'t0', 'start', 'far'}
parse_errors = [0]


def on_raw_input(lparam):
    size = wt.UINT(0)
    header_size = ctypes.sizeof(RAWINPUTHEADER)
    user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), header_size)
    if not size.value:
        return
    buf = ctypes.create_string_buffer(size.value)
    if user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size), header_size) != size.value:
        return
    header = RAWINPUTHEADER.from_buffer(buf)
    if header.dwType != RIM_TYPEHID:
        return
    size_hid, count = struct.unpack_from('II', buf, header_size)
    device = header.hDevice
    pad = pads.get(device)
    if pad is None:
        pad = pads[device] = Touchpad(device)
    now = time.perf_counter()
    for i in range(count):
        offset = header_size + 8 + i * size_hid
        report = (ctypes.c_char * size_hid).from_buffer(buf, offset)
        parsed = pad.parse(report, size_hid)
        if parsed is None:
            continue
        touching, lifted = parsed
        for cid in sorted(lifted):
            c = contacts.pop((device, cid), None)
            if c is not None:
                log(f"finger UP      touched {(now - c['t0']) * 1000:.0f} ms, "
                    f"moved {c['far']:.1f} {pad.unit}   ({len(contacts)} still down)")
        for cid, pos in sorted(touching.items()):
            c = contacts.get((device, cid))
            if c is None:
                contacts[(device, cid)] = {'t0': now, 'start': pos, 'far': 0.0}
                log(f"finger DOWN    ({len(contacts)} down)")
            else:
                c['far'] = max(c['far'], pad.distance(pos, c['start']))


# ---------------------------------------------------------------------------
# Mouse buttons Windows produces (low-level hook)
# ---------------------------------------------------------------------------

press = {'t': None, 'pt': None, 'far': 0.0}


def mouse_hook(n_code, w_param, l_param):
    if n_code >= 0:
        try:
            ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if w_param in BUTTONS:
                extra = ""
                if w_param == 0x0201:
                    press.update(t=time.perf_counter(), pt=(ms.pt.x, ms.pt.y), far=0.0)
                elif w_param == 0x0202 and press['t'] is not None:
                    extra = (f"   held {(time.perf_counter() - press['t']) * 1000:.0f} ms, "
                             f"cursor moved {press['far']:.0f} px while down")
                    press['t'] = None
                if ms.flags & LLMHF_INJECTED:
                    extra += "   (injected by a program, not the touchpad)"
                log(f"        button {BUTTONS[w_param]}{extra}")
            elif w_param == WM_MOUSEMOVE and press['t'] is not None:
                dx, dy = ms.pt.x - press['pt'][0], ms.pt.y - press['pt'][1]
                press['far'] = max(press['far'], (dx * dx + dy * dy) ** 0.5)
        except Exception as exc:                    # never let the hook raise into Windows
            print("hook error:", exc, flush=True)
    return user32.CallNextHookEx(None, n_code, w_param, l_param)


# ---------------------------------------------------------------------------
# Window and message loop
# ---------------------------------------------------------------------------

def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_INPUT:
        try:
            on_raw_input(lparam)
        except Exception as exc:
            parse_errors[0] += 1
            if parse_errors[0] == 1:
                print("could not read a touchpad report:", repr(exc), flush=True)
    elif msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def main():
    ap = argparse.ArgumentParser(description="record the laptop touchpad's tap and drag timing")
    ap.add_argument('--seconds', type=float, default=0, help="stop by itself after this many seconds")
    args = ap.parse_args()

    found = find_touchpads()
    if not found:
        print("No precision touchpad found; only mouse buttons will be shown.")
    for handle, vid, pid in found:
        try:
            pad = pads[handle] = Touchpad(handle)
            size = (f"{pad.size_mm['x']:.0f} x {pad.size_mm['y']:.0f} mm"
                    if pad.size_mm['x'] and pad.size_mm['y'] else "size not reported")
            print(f"Touchpad {vid:04X}:{pid:04X}: {len(pad.collections)} contact slots, {size}")
        except Exception as exc:
            print(f"Touchpad {vid:04X}:{pid:04X}: could not read its description ({exc})")
    print(f"Windows double-click time: {user32.GetDoubleClickTime()} ms")

    wndproc_ref = WNDPROC(wndproc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW(lpfnWndProc=wndproc_ref, hInstance=hinst, hbrBackground=6, lpszClassName="RemouseTouchpadProbe")
    if not user32.RegisterClassW(ctypes.byref(wc)):
        raise OSError(ctypes.get_last_error(), "RegisterClassW failed")
    WS_OVERLAPPEDWINDOW, WS_VISIBLE, WS_EX_TOPMOST = 0x00CF0000, 0x10000000, 0x00000008
    hwnd = user32.CreateWindowExW(WS_EX_TOPMOST, "RemouseTouchpadProbe",
                                  "Tap here (remouse touchpad probe) - keep the cursor over this window",
                                  WS_OVERLAPPEDWINDOW | WS_VISIBLE, 200, 150, 620, 420, None, None, hinst, None)
    if not hwnd:
        raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")

    rid = RAWINPUTDEVICE(PAGE_DIGITIZER, USAGE_TOUCHPAD, RIDEV_INPUTSINK, hwnd)
    if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)):
        print("Could not register for touchpad input; only mouse buttons will be shown.")

    hook_ref = HOOKPROC(mouse_hook)
    hook = user32.SetWindowsHookExW(WH_MOUSE_LL, hook_ref, hinst, 0)
    if not hook:
        print("Could not install the mouse hook (error %d)." % ctypes.get_last_error())

    print()
    print("Keep the cursor over the 'Tap here' window. On the LAPTOP touchpad, 2 s apart:")
    print("  1. three single taps     2. three double taps")
    print("  3. three times: tap, touch again and hold a second, move, lift")
    print("  4. tap, then touch and move after a longer and longer wait, until it stops dragging")
    print("Ctrl+C here (or close the window) when done, then copy everything below.")
    print()
    print("    time      since    event")

    msg = wt.MSG()
    end = time.monotonic() + args.seconds if args.seconds else None
    running = True
    try:
        while running:
            user32.MsgWaitForMultipleObjects(0, None, False, 50, 0x04FF)
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_QUIT:
                    running = False
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if end is not None and time.monotonic() > end:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if hook:
            user32.UnhookWindowsHookEx(hook)
        user32.DestroyWindow(hwnd)
    if parse_errors[0]:
        print(f"({parse_errors[0]} touchpad reports could not be read)")


if __name__ == "__main__":
    main()
