"""
Manual check of the synthetic pen/touch injection against the real Windows
pointer stack (not run by unittest).

Opens a small topmost window at (100,100), drives the project's PenInjector
and TouchInjector into it, and prints the WM_POINTER messages the window
receives with the flags Windows actually delivered.  Expected:

  pen:    ENTER/UPDATE (hover) -> DOWN -> UPDATE -> UP (still INRANGE)
          -> UPDATE (hover) -> UPDATE without INRANGE + LEAVE
  eraser: hover with penFlags=2 (INVERTED), contact with penFlags=6
  touch:  DOWN/UPDATE/UP for two contacts, first one PRIMARY

Run from the project root with the build environment's Python:
    .venv-build\\Scripts\\python.exe tests\\live_pointer_check.py
The mouse cursor jumps into the test window while it runs.
"""
import ctypes, os, sys, threading, time
from ctypes import wintypes as wt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from remarkable_mouse import pen

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]

user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.WindowFromPoint.restype = wt.HWND
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.GetPointerType.argtypes = [wt.UINT, ctypes.POINTER(wt.UINT)]
user32.GetPointerPenInfo.argtypes = [wt.UINT, ctypes.POINTER(pen.POINTER_PEN_INFO)]
user32.GetPointerTouchInfo.argtypes = [wt.UINT, ctypes.POINTER(pen.POINTER_TOUCH_INFO)]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]

MSG_NAMES = {0x0245: "UPDATE", 0x0246: "DOWN", 0x0247: "UP", 0x0249: "ENTER", 0x024A: "LEAVE",
             0x024B: "ACTIVATE", 0x024C: "CAPTURECHANGED"}
FLAG_NAMES = [(0x1, "NEW"), (0x2, "INRANGE"), (0x4, "INCONTACT"), (0x10, "FIRSTBUTTON"), (0x20, "SECONDBUTTON"),
              (0x2000, "PRIMARY"), (0x4000, "CONFIDENCE"), (0x8000, "CANCELED"), (0x10000, "DOWN"),
              (0x20000, "UPDATE"), (0x40000, "UP")]
def fl(flags): return "|".join(n for b, n in FLAG_NAMES if flags & b) or "0"

received = []

def wndproc(hwnd, msg, wparam, lparam):
    if msg in MSG_NAMES:
        pid = wparam & 0xFFFF
        ptype = wt.UINT(0); user32.GetPointerType(pid, ctypes.byref(ptype))
        detail = ""
        if ptype.value == pen.PT_PEN:
            info = pen.POINTER_PEN_INFO()
            if user32.GetPointerPenInfo(pid, ctypes.byref(info)):
                detail = (f"flags={fl(info.pointerInfo.pointerFlags)} pen={info.penFlags} p={info.pressure} "
                          f"tilt=({info.tiltX},{info.tiltY}) at=({info.pointerInfo.ptPixelLocation.x},{info.pointerInfo.ptPixelLocation.y})")
        elif ptype.value == pen.PT_TOUCH:
            info = pen.POINTER_TOUCH_INFO()
            if user32.GetPointerTouchInfo(pid, ctypes.byref(info)):
                detail = f"flags={fl(info.pointerInfo.pointerFlags)} at=({info.pointerInfo.ptPixelLocation.x},{info.pointerInfo.ptPixelLocation.y})"
        received.append(f"{MSG_NAMES[msg]:<8} type={ptype.value} id={pid} {detail}")
        return 0
    if msg == 0x0002:  # WM_DESTROY
        user32.PostQuitMessage(0)
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

WNDPROC_REF = WNDPROC(wndproc)
hinst = kernel32.GetModuleHandleW(None)
wc = WNDCLASSW(style=0, lpfnWndProc=WNDPROC_REF, hInstance=hinst, hbrBackground=6, lpszClassName="RemousePointerCheck")
if not user32.RegisterClassW(ctypes.byref(wc)):
    raise OSError(ctypes.get_last_error())
WS_POPUP, WS_VISIBLE = 0x80000000, 0x10000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x08000000
X0, Y0, W, H = 100, 100, 400, 400
hwnd = user32.CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, "RemousePointerCheck",
                              "remouse pointer check", WS_POPUP | WS_VISIBLE, X0, Y0, W, H, None, None, hinst, None)
if not hwnd:
    raise OSError(ctypes.get_last_error())

def pump(seconds):
    msg = wt.MSG()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg)); user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.01)

results = {}
def section(name):
    received.append(f"--- {name} ---")

def worker():
    time.sleep(0.5)
    cx, cy = X0 + W // 2, Y0 + H // 2
    under = user32.WindowFromPoint(wt.POINT(cx, cy))
    results["window_under_point_is_ours"] = (under == hwnd)
    if under != hwnd:
        return
    ok = []
    p = pen.PenInjector()
    section("pen")
    for f in [
        dict(in_range=True,  contact=False, eraser=False, x=cx,    y=cy,    pressure=0),
        dict(in_range=True,  contact=False, eraser=False, x=cx+5,  y=cy,    pressure=0),
        dict(in_range=True,  contact=True,  eraser=False, x=cx+5,  y=cy,    pressure=300),
        dict(in_range=True,  contact=True,  eraser=False, x=cx+25, y=cy+10, pressure=600),
        dict(in_range=True,  contact=False, eraser=False, x=cx+25, y=cy+10, pressure=0),
        dict(in_range=True,  contact=False, eraser=False, x=cx+30, y=cy+10, pressure=0),
        dict(in_range=False, contact=False, eraser=False, x=cx+30, y=cy+10, pressure=0),
    ]:
        pen._inject_failures = 0
        p.update(**f); ok.append(pen._inject_failures == 0); time.sleep(0.05)
    section("eraser")
    for f in [dict(in_range=True, contact=False, eraser=True, x=cx, y=cy, pressure=0),
              dict(in_range=True, contact=True,  eraser=True, x=cx, y=cy, pressure=400),
              dict(in_range=True, contact=False, eraser=True, x=cx, y=cy, pressure=0),
              dict(in_range=False, contact=False, eraser=True, x=cx, y=cy, pressure=0)]:
        pen._inject_failures = 0
        p.update(**f); ok.append(pen._inject_failures == 0); time.sleep(0.05)
    p.close()
    time.sleep(2.0)   # let Windows' own pen-to-touch suppression expire
    section("touch")
    t = pen.TouchInjector()
    for frame in [[(1, cx, cy, True)],
                  [(1, cx+10, cy, True), (2, cx+60, cy+60, True)],
                  [(1, cx+20, cy, True), (2, cx+70, cy+70, True)],
                  [(1, cx+20, cy, False), (2, cx+70, cy+70, True)],
                  []]:
        pen._inject_failures = 0
        t.frame(frame); ok.append(pen._inject_failures == 0); time.sleep(0.05)
    t.close()
    results["all_injections_accepted"] = all(ok)

threading.Thread(target=worker, daemon=True).start()
pump(5.0)
user32.DestroyWindow(hwnd)
pump(0.2)
print("RESULTS:", results)
print("\n".join(received))
