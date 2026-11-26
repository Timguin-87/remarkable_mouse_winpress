"""
Keyboard modifiers for the pen (Windows).

Two keys can change what the pen does: one turns it into an eraser, one turns
it into a mouse.  Each works as "hold" (active while the key is down) or
"toggle" (one press on, the next press off).  In mouse mode the eraser
modifier has no effect.

The keys are watched with a low-level keyboard hook.  While the tablet is
connected a bound key is consumed, so it never reaches other programs: Caps
Lock does not toggle capitals and Tab does not move focus.  When the tablet is
not connected every key passes through untouched, and combinations with Ctrl,
Alt or Win (for example Alt+Tab) always pass through.
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes as wt

log = logging.getLogger("remouse")

KINDS = ("eraser", "mouse")
MODES = ("hold", "toggle")

# Suggested defaults: both sit under the left hand, are easy to hold with one
# finger, and neither is needed while drawing.  Change them from the tray menu.
DEFAULT_BINDINGS = {
    "eraser": {"vk": 0x09, "name": "Tab",       "mode": "hold"},
    "mouse":  {"vk": 0x14, "name": "Caps Lock", "mode": "hold"},
}


def default_bindings() -> dict:
    return {kind: dict(b) for kind, b in DEFAULT_BINDINGS.items()}


def normalize_bindings(data) -> dict:
    """Merge a stored bindings dict with the defaults, dropping bad values."""
    result = default_bindings()
    if not isinstance(data, dict):
        return result
    for kind in KINDS:
        b = data.get(kind)
        if not isinstance(b, dict):
            continue
        vk = b.get("vk")
        if vk is None or (isinstance(vk, int) and 1 <= vk <= 0xFE):
            result[kind]["vk"] = vk
            result[kind]["name"] = str(b.get("name") or (key_name(vk) if vk else ""))
        if b.get("mode") in MODES:
            result[kind]["mode"] = b["mode"]
    return result


# ---------------------------------------------------------------------------
# Key names
# ---------------------------------------------------------------------------

KEY_NAMES = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x14: "Caps Lock",
    0x1B: "Esc", 0x20: "Space", 0x21: "Page Up", 0x22: "Page Down", 0x23: "End",
    0x24: "Home", 0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down",
    0x2C: "Print Screen", 0x2D: "Insert", 0x2E: "Delete",
    0x5B: "Left Win", 0x5C: "Right Win", 0x5D: "Menu",
    0x90: "Num Lock", 0x91: "Scroll Lock",
    0xA0: "Left Shift", 0xA1: "Right Shift", 0xA2: "Left Ctrl", 0xA3: "Right Ctrl",
    0xA4: "Left Alt", 0xA5: "Right Alt",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
    0xDB: "[", 0xDC: "Backslash", 0xDD: "]", 0xDE: "'",
    0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /",
}
KEY_NAMES.update({0x30 + i: str(i) for i in range(10)})
KEY_NAMES.update({0x41 + i: chr(ord("A") + i) for i in range(26)})
KEY_NAMES.update({0x60 + i: f"Num {i}" for i in range(10)})
KEY_NAMES.update({0x70 + i: f"F{i + 1}" for i in range(24)})

_ALIASES = {
    "capslock": 0x14, "caps": 0x14, "escape": 0x1B, "return": 0x0D,
    "ctrl": 0xA2, "control": 0xA2, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0xA4, "lalt": 0xA4, "ralt": 0xA5, "altgr": 0xA5,
    "shift": 0xA0, "lshift": 0xA0, "rshift": 0xA1,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "grave": 0xC0, "backtick": 0xC0, "tilde": 0xC0,
    "pgup": 0x21, "pgdn": 0x22, "pagedown": 0x22, "del": 0x2E, "ins": 0x2D,
    "prtsc": 0x2C, "printscreen": 0x2C, "numlock": 0x90, "scrolllock": 0x91,
}

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MAPVK_VK_TO_VSC = 0


def key_name(vk: int, scan: int = 0, extended: bool = False) -> str:
    if vk in KEY_NAMES:
        return KEY_NAMES[vk]
    try:
        if not scan:
            scan = _user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
        lparam = (scan << 16) | (0x01000000 if extended else 0)
        buf = ctypes.create_unicode_buffer(64)
        if _user32.GetKeyNameTextW(lparam, buf, 64) > 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return f"Key {vk:#04x}"


def _norm(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch not in " _-")


_NAME_TO_VK = {_norm(name): vk for vk, name in KEY_NAMES.items()}
_NAME_TO_VK.update(_ALIASES)


def parse_key(text: str) -> tuple[int, str]:
    """'Caps Lock', 'tab', 'f8', 'q', '0x14' -> (virtual key code, display name)."""
    t = text.strip()
    key = _norm(t)
    if key in _NAME_TO_VK:
        vk = _NAME_TO_VK[key]
    elif len(t) == 1 and t.isascii() and t.isalnum():
        vk = ord(t.upper())
    else:
        try:
            vk = int(t, 0)
        except ValueError:
            raise ValueError(f"unknown key {text!r}") from None
    if not 1 <= vk <= 0xFE:
        raise ValueError(f"key code out of range: {text!r}")
    return vk, key_name(vk)


# ---------------------------------------------------------------------------
# Shared modifier state
# ---------------------------------------------------------------------------

class ModifierState:
    """Read by the pen loop on every tablet report."""

    def __init__(self):
        self.eraser = False
        self.mouse = False

    def set(self, kind: str, value: bool):
        setattr(self, kind, bool(value))

    def toggle(self, kind: str):
        setattr(self, kind, not getattr(self, kind))

    def reset(self):
        self.eraser = False
        self.mouse = False


# ---------------------------------------------------------------------------
# Low-level keyboard hook
# ---------------------------------------------------------------------------

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_QUIT = 0x0012
LLKHF_EXTENDED = 0x01

VK_ESCAPE = 0x1B
VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0x12, 0x5B, 0x5C
_COMBO_KEYS = (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
# Keys that are modifiers themselves: binding one of these skips the
# "another modifier is down" pass-through check.
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}

ULONG_PTR = wt.WPARAM


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode",      wt.DWORD),
        ("scanCode",    wt.DWORD),
        ("flags",       wt.DWORD),
        ("time",        wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


_LRESULT = ctypes.c_ssize_t
_HOOKPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

_user32.SetWindowsHookExW.restype  = ctypes.c_void_p
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wt.HINSTANCE, wt.DWORD]
_user32.UnhookWindowsHookEx.restype  = wt.BOOL
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.CallNextHookEx.restype  = _LRESULT
_user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
_user32.GetMessageW.restype  = ctypes.c_int
_user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
_user32.DispatchMessageW.restype  = _LRESULT
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
_user32.PostThreadMessageW.restype  = wt.BOOL
_user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.GetAsyncKeyState.restype  = ctypes.c_short
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_kernel32.GetCurrentThreadId.restype = wt.DWORD
_kernel32.GetModuleHandleW.restype  = wt.HMODULE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]


def other_modifiers_down() -> bool:
    return any(_user32.GetAsyncKeyState(vk) & 0x8000 for vk in _COMBO_KEYS)


class KeyListener:
    """
    Watches the bound keys and updates a ModifierState.

    bindings: callable returning {"eraser": {"vk", "name", "mode"}, "mouse": {...}}
              (vk None means unbound).  Read on every key press, so changes
              from the menu take effect immediately.
    active:   callable; while it returns False keys pass through untouched.
    """

    def __init__(self, state: ModifierState, bindings, active=lambda: True):
        self.state = state
        self._bindings = bindings
        self._active = active
        self._held: dict[int, str] = {}      # vk -> kind, for keys consumed on the way down
        self._record_cb = None
        self._record_up: int | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._hook = None
        self._proc = None
        self._ready = threading.Event()
        self.other_modifiers_down = other_modifiers_down   # overridable in tests

    # -- decision logic (pure apart from other_modifiers_down) --------------

    def _kind_for(self, vk: int):
        bindings = self._bindings()
        for kind in KINDS:
            b = bindings.get(kind) or {}
            if b.get("vk") == vk:
                return kind
        return None

    def handle(self, vk: int, is_down: bool, scan: int = 0, extended: bool = False) -> bool:
        """Process one key event. Returns True when the key must be consumed."""
        if not is_down and self._record_up is not None and vk == self._record_up:
            self._record_up = None
            return True

        cb = self._record_cb
        if cb is not None:
            if not is_down:
                return False
            self._record_cb = None
            self._record_up = vk
            if vk == VK_ESCAPE:
                cb(None, None)
            else:
                cb(vk, key_name(vk, scan, extended))
            return True

        if is_down:
            if vk in self._held:
                return True                      # auto-repeat of a consumed key
            if not self._active():
                return False
            kind = self._kind_for(vk)
            if kind is None:
                return False
            if vk not in _MODIFIER_VKS and self.other_modifiers_down():
                return False                     # Alt+Tab, Ctrl+..., Win+...: not ours
            self._held[vk] = kind
            if self._bindings()[kind].get("mode") == "toggle":
                self.state.toggle(kind)
            else:
                self.state.set(kind, True)
            return True

        kind = self._held.pop(vk, None)
        if kind is None:
            return False
        if self._bindings()[kind].get("mode") != "toggle":
            self.state.set(kind, False)
        return True

    def release_all(self):
        """Forget held keys and clear both modifiers (used on disconnect)."""
        self._held.clear()
        self.state.reset()

    # -- recording -----------------------------------------------------------

    def start_recording(self, callback):
        """The next key press is reported as callback(vk, name); Esc gives (None, None)."""
        self._record_cb = callback

    def cancel_recording(self):
        self._record_cb = None

    @property
    def recording(self) -> bool:
        return self._record_cb is not None

    # -- hook thread ---------------------------------------------------------

    def _hook_proc(self, n_code, w_param, l_param):
        if n_code >= 0:
            try:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                if self.handle(kb.vkCode, is_down, kb.scanCode, bool(kb.flags & LLKHF_EXTENDED)):
                    return 1
            except Exception:
                log.exception("keyboard hook")
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _run(self):
        self._thread_id = _kernel32.GetCurrentThreadId()
        self._proc = _HOOKPROC(self._hook_proc)
        self._hook = _user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, _kernel32.GetModuleHandleW(None), 0
        )
        self._ready.set()
        if not self._hook:
            log.warning("Could not install keyboard hook (error %d)", ctypes.get_last_error())
            return
        msg = wt.MSG()
        try:
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            _user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def start(self):
        if self._thread is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="remouse-keys", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    @property
    def installed(self) -> bool:
        return self._hook is not None

    def stop(self):
        if self._thread_id is not None:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)
        self._thread = None
        self._thread_id = None
