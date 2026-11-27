"""
Windows pen and touch injection backend for reMarkable Mouse.

The tablet's Wacom pen stream is replayed as a synthetic Windows pen pointer
with pressure, tilt, hover and eraser.  Optionally the tablet's finger touch
panel is replayed as synthetic touch contacts, so fingers pan, zoom and select
the way they do on a Wacom tablet with touch while the pen inks.  Touch is
suppressed while the pen is near the surface (palm rejection) and for a short
grace period after the pen leaves.

Both pointers go through CreateSyntheticPointerDevice /
InjectSyntheticPointerInput (Windows 10 1809 or newer), so no driver is needed.
"""
import logging
import math
import struct
import threading
import time
import ctypes
from ctypes import Structure, Union, POINTER
from ctypes import c_int, c_int32, c_uint, c_uint32, c_uint64, c_bool, c_void_p
from ctypes.wintypes import DWORD, HANDLE, HWND, POINT, RECT, LONG, WORD, WPARAM

from .codes import codes
from .common import (
    get_monitor, remap, wacom_max_x, wacom_max_y, FOLLOW_CURSOR, monitor_under_cursor,
)

logging.basicConfig(format='%(message)s')
log = logging.getLogger('remouse')

# ---------------------------------------------------------------------------
# Constants (from the Windows SDK, winuser.h)
# ---------------------------------------------------------------------------

# POINTER_INPUT_TYPE
PT_TOUCH = 0x00000002
PT_PEN   = 0x00000003

# POINTER_FLAGS
POINTER_FLAG_NONE        = 0x00000000
POINTER_FLAG_INRANGE     = 0x00000002   # pointer still exists; without it Windows sees a leave
POINTER_FLAG_INCONTACT   = 0x00000004
POINTER_FLAG_FIRSTBUTTON = 0x00000010   # pen tip in contact, no barrel button
POINTER_FLAG_PRIMARY     = 0x00002000
POINTER_FLAG_DOWN        = 0x00010000
POINTER_FLAG_UPDATE      = 0x00020000
POINTER_FLAG_UP          = 0x00040000

# PEN_FLAGS
PEN_FLAG_NONE     = 0x00000000
PEN_FLAG_BARREL   = 0x00000001
PEN_FLAG_INVERTED = 0x00000002
PEN_FLAG_ERASER   = 0x00000004

# PEN_MASK
PEN_MASK_PRESSURE = 0x00000001
PEN_MASK_TILT_X   = 0x00000004
PEN_MASK_TILT_Y   = 0x00000008

# TOUCH_FLAGS / TOUCH_MASK
TOUCH_FLAG_NONE        = 0x00000000
TOUCH_MASK_CONTACTAREA = 0x00000001
TOUCH_MASK_ORIENTATION = 0x00000002
TOUCH_MASK_PRESSURE    = 0x00000004

# POINTER_FEEDBACK_MODE (CreateSyntheticPointerDevice)
POINTER_FEEDBACK_DEFAULT = 1

# Extra pointer flags added to pen frames while the tip is in contact.
# A physical pen reports FIRSTBUTTON together with INCONTACT.
CONTACT_BUTTON_FLAGS = POINTER_FLAG_FIRSTBUTTON

# SendInput (mouse mode and trackpad)
INPUT_MOUSE             = 0
MOUSEEVENTF_MOVE        = 0x0001
MOUSEEVENTF_LEFTDOWN    = 0x0002
MOUSEEVENTF_LEFTUP      = 0x0004
MOUSEEVENTF_RIGHTDOWN   = 0x0008
MOUSEEVENTF_RIGHTUP     = 0x0010
MOUSEEVENTF_WHEEL       = 0x0800
MOUSEEVENTF_HWHEEL      = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE    = 0x8000
INPUT_KEYBOARD          = 1
KEYEVENTF_KEYUP         = 0x0002
VK_CONTROL              = 0x11
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN   = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

# ---------------------------------------------------------------------------
# Tablet constants
# ---------------------------------------------------------------------------

_PEN_PRESSURE_MAX = 4095    # ABS_PRESSURE range on the reMarkable
_WIN_PRESSURE_MAX = 1024    # Windows pen pressure range
_TILT_SCALE       = 90 / 6300

# Touch panel size (ABS_MT_POSITION_X/Y maximums) and whether the panel's X
# axis runs opposite to the display's, per model.  Values from libremarkable:
# both models report touch Y bottom-up; the rM1 also reports X right-to-left.
_MT_LAYOUT = {
    'rm1': (767, 1023, True),
    'rm2': (1403, 1871, False),
}

MAX_TOUCH_CONTACTS  = 10

# Palm rejection by contact size: the sum of ABS_MT_TOUCH_MAJOR and MINOR,
# which step in units of about 9 (measured on an rM2).  A light fingertip
# reports 17+17, a finger pressed flat while dragging at most 26+35 = 61; the
# body of a resting palm 35+44 = 79 and up to 70+79.  A contact at or above
# this sum is a palm for its whole lifetime.  Pressure is deliberately not
# used: a hard-pressing finger reaches 225, well above a light palm.
PALM_SIZE = 70
# Keep touch suppressed this long after the pen leaves range.  Contacts already
# on the panel stay ignored for their lifetime and palm-sized ones are rejected
# by size, so this only guards new finger-sized contacts in the moment the
# hand moves after a pen lift.
#
# Touch mode is bound by Windows itself: it cancels an injected touch contact
# that starts within about 0.15 s of the pen pointer leaving (measured on
# Windows 11: 0.15 s cancelled, 0.20 s delivered), and a cancelled contact is
# dead for its lifetime.  The trackpad involves no Windows pointer.
TOUCH_GRACE_SECONDS    = 0.25
TRACKPAD_GRACE_SECONDS = 0.1

# The trackpad does not use the monitor mapping (fill / fit / stretch, padding,
# clamping): finger motion is relative, so it is measured on a plane that
# covers the whole panel at one uniform scale, keeping the tablet's aspect
# ratio and the orientation setting.  The tablet's long side spans this many
# plane pixels; Trackpad.GAIN is relative to it.
TRACKPAD_PLANE = 1920
_TOUCH_PRESSURE     = 512
_TOUCH_RADIUS_PX    = 4

# ---------------------------------------------------------------------------
# Structs (field types and layout match the Windows SDK exactly)
# ---------------------------------------------------------------------------

class POINTER_INFO(Structure):
    _fields_ = [
        ("pointerType",           c_uint32),
        ("pointerId",             c_uint32),
        ("frameId",               c_uint32),
        ("pointerFlags",          c_uint32),
        ("sourceDevice",          HANDLE),
        ("hwndTarget",            HWND),
        ("ptPixelLocation",       POINT),
        ("ptHimetricLocation",    POINT),
        ("ptPixelLocationRaw",    POINT),
        ("ptHimetricLocationRaw", POINT),
        ("dwTime",                DWORD),
        ("historyCount",          c_uint32),
        ("inputData",             c_int32),
        ("dwKeyStates",           DWORD),
        ("PerformanceCount",      c_uint64),
        ("ButtonChangeType",      c_int),
    ]


class POINTER_PEN_INFO(Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("penFlags",    c_uint32),
        ("penMask",     c_uint32),
        ("pressure",    c_uint32),
        ("rotation",    c_uint32),
        ("tiltX",       c_int32),
        ("tiltY",       c_int32),
    ]


class POINTER_TOUCH_INFO(Structure):
    _fields_ = [
        ("pointerInfo",  POINTER_INFO),
        ("touchFlags",   c_uint32),
        ("touchMask",    c_uint32),
        ("rcContact",    RECT),
        ("rcContactRaw", RECT),
        ("orientation",  c_uint32),
        ("pressure",     c_uint32),
    ]


class _POINTER_TYPE_UNION(Union):
    _fields_ = [
        ("touchInfo", POINTER_TOUCH_INFO),
        ("penInfo",   POINTER_PEN_INFO),
    ]


class POINTER_TYPE_INFO(Structure):
    # The SDK struct holds a union of touch and pen info.  Windows reads
    # sizeof(POINTER_TYPE_INFO) bytes per entry, so the union must be the
    # full size even when only the pen member is used.
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", c_uint32),
        ("u",    _POINTER_TYPE_UNION),
    ]


ULONG_PTR = WPARAM


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx",          LONG),
        ("dy",          LONG),
        ("mouseData",   DWORD),
        ("dwFlags",     DWORD),
        ("time",        DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk",         WORD),
        ("wScan",       WORD),
        ("dwFlags",     DWORD),
        ("time",        DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [
        ("uMsg",    DWORD),
        ("wParamL", WORD),
        ("wParamH", WORD),
    ]


class _INPUT_UNION(Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", DWORD),
        ("u",    _INPUT_UNION),
    ]


# ---------------------------------------------------------------------------
# WinAPI
# ---------------------------------------------------------------------------

_user32 = ctypes.WinDLL("user32", use_last_error=True)

_user32.CreateSyntheticPointerDevice.restype  = c_void_p
_user32.CreateSyntheticPointerDevice.argtypes = [c_uint32, c_uint32, c_uint32]

_user32.DestroySyntheticPointerDevice.restype  = None
_user32.DestroySyntheticPointerDevice.argtypes = [c_void_p]

_user32.InjectSyntheticPointerInput.restype   = c_bool
_user32.InjectSyntheticPointerInput.argtypes  = [
    c_void_p, POINTER(POINTER_TYPE_INFO), c_uint32
]

_user32.SendInput.restype  = c_uint
_user32.SendInput.argtypes = [c_uint, POINTER(INPUT), c_int]

_user32.GetSystemMetrics.restype  = c_int
_user32.GetSystemMetrics.argtypes = [c_int]

_inject_lock = threading.Lock()
_inject_failures = 0


def _send_input(input_array, count):
    """SendInput wrapper for mouse events. Returns success."""
    with _inject_lock:
        sent = _user32.SendInput(count, input_array, ctypes.sizeof(INPUT))
    if sent != count:
        log.debug("SendInput sent %d of %d (error %d)", sent, count, ctypes.get_last_error())
    return sent == count


def _create_device(pointer_type, max_count):
    device = _user32.CreateSyntheticPointerDevice(
        pointer_type, max_count, POINTER_FEEDBACK_DEFAULT
    )
    if not device:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateSyntheticPointerDevice({pointer_type}) failed, error {err}")
    log.debug("Synthetic pointer device %s: handle %s", pointer_type, device)
    return device


def _destroy_device(device):
    if device:
        _user32.DestroySyntheticPointerDevice(device)


def _inject(device, info_array, count):
    """Inject `count` entries of `info_array` (POINTER_TYPE_INFO[]). Returns success."""
    global _inject_failures
    with _inject_lock:
        ok = _user32.InjectSyntheticPointerInput(device, info_array, count)
    if not ok:
        err = ctypes.get_last_error()
        _inject_failures += 1
        if _inject_failures == 1:
            log.warning("InjectSyntheticPointerInput failed (error %d)", err)
        else:
            log.debug("InjectSyntheticPointerInput failed (error %d)", err)
    return ok


# ---------------------------------------------------------------------------
# Pen pointer
# ---------------------------------------------------------------------------

class PenInjector:
    """
    State machine for the synthetic pen pointer.

    Call update() once per tablet report.  It tracks whether the pointer is in
    range, in contact, or inverted (eraser) and emits the correct Windows
    pointer frame: enter, hover, down, move, up (still hovering) and leave.
    """

    def __init__(self):
        self._device = _create_device(PT_PEN, 1)
        self._buf = (POINTER_TYPE_INFO * 1)()
        info = self._buf[0]
        info.type = PT_PEN
        info.penInfo.pointerInfo.pointerType = PT_PEN
        info.penInfo.pointerInfo.pointerId   = 0
        info.penInfo.penMask = PEN_MASK_PRESSURE | PEN_MASK_TILT_X | PEN_MASK_TILT_Y

        self.in_range = False
        self.contact  = False
        self.eraser   = False
        self._x = self._y = 0

    def _send(self, flags, pen_flags, x, y, pressure, tilt_x, tilt_y):
        pen = self._buf[0].penInfo
        pi  = pen.pointerInfo
        pi.pointerFlags         = flags
        pi.ptPixelLocation.x    = x
        pi.ptPixelLocation.y    = y
        pi.ptPixelLocationRaw.x = x
        pi.ptPixelLocationRaw.y = y
        pen.penFlags = pen_flags
        pen.pressure = pressure
        pen.tiltX    = tilt_x
        pen.tiltY    = tilt_y
        return _inject(self._device, self._buf, 1)

    @staticmethod
    def _pen_flags(eraser, contact):
        # INVERTED marks the eraser end facing the surface.  ERASER means the
        # eraser switch is pressed, so Windows treats it as contact: it must
        # only be sent together with INCONTACT.
        if not eraser:
            return PEN_FLAG_NONE
        return PEN_FLAG_INVERTED | (PEN_FLAG_ERASER if contact else 0)

    def update(self, *, in_range, contact, eraser, x, y, pressure, tilt_x=0, tilt_y=0):
        self._x, self._y = x, y

        if self.in_range and (not in_range or eraser != self.eraser):
            # Pen left the hover zone, or flipped between tip and eraser.
            # End the current pointer: a frame without INRANGE is a leave.
            flags = POINTER_FLAG_UP if self.contact else POINTER_FLAG_UPDATE
            self._send(flags, self._pen_flags(self.eraser, False), x, y, 0, tilt_x, tilt_y)
            self.in_range = False
            self.contact  = False

        self.eraser = eraser
        if not in_range:
            return

        base = POINTER_FLAG_INRANGE | POINTER_FLAG_PRIMARY
        if contact:
            flags = base | POINTER_FLAG_INCONTACT | CONTACT_BUTTON_FLAGS
            flags |= POINTER_FLAG_UPDATE if self.contact else POINTER_FLAG_DOWN
        else:
            # Lifting keeps the pen in range: it is still hovering.
            flags = base | (POINTER_FLAG_UP if self.contact else POINTER_FLAG_UPDATE)
            pressure = 0

        self._send(flags, self._pen_flags(eraser, contact), x, y, pressure, tilt_x, tilt_y)
        self.in_range = True
        self.contact  = contact

    def release(self):
        """Lift and leave (used on disconnect)."""
        if self.in_range:
            self.update(in_range=False, contact=False, eraser=self.eraser,
                        x=self._x, y=self._y, pressure=0)

    def close(self):
        self.release()
        _destroy_device(self._device)
        self._device = None


# ---------------------------------------------------------------------------
# Touch pointers
# ---------------------------------------------------------------------------

class TouchInjector:
    """
    Synthetic multi-touch contacts.

    frame() takes every contact that is currently on the panel; contacts that
    were down before and are missing (or passed with is_down False) are lifted.
    The first contact of a gesture is marked primary, as Windows does for real
    digitizers.
    """

    def __init__(self, max_contacts=MAX_TOUCH_CONTACTS):
        self._max    = max_contacts
        self._device = _create_device(PT_TOUCH, max_contacts)
        self._buf    = (POINTER_TYPE_INFO * max_contacts)()
        for info in self._buf:
            info.type = PT_TOUCH
            info.touchInfo.pointerInfo.pointerType = PT_TOUCH
            info.touchInfo.touchFlags  = TOUCH_FLAG_NONE
            info.touchInfo.touchMask   = (TOUCH_MASK_CONTACTAREA
                                          | TOUCH_MASK_ORIENTATION
                                          | TOUCH_MASK_PRESSURE)
            info.touchInfo.orientation = 90
            info.touchInfo.pressure    = _TOUCH_PRESSURE
        self._down: dict = {}       # pointer id -> last (x, y) while Windows sees it down
        self._primary = None

    def _fill(self, i, pointer_id, x, y, flags):
        touch = self._buf[i].touchInfo
        pi = touch.pointerInfo
        pi.pointerId            = pointer_id
        pi.pointerFlags         = flags
        pi.ptPixelLocation.x    = x
        pi.ptPixelLocation.y    = y
        pi.ptPixelLocationRaw.x = x
        pi.ptPixelLocationRaw.y = y
        r = _TOUCH_RADIUS_PX
        for rc in (touch.rcContact, touch.rcContactRaw):
            rc.left, rc.top, rc.right, rc.bottom = x - r, y - r, x + r, y + r

    def frame(self, contacts, cancelled=()):
        """
        contacts: iterable of (pointer_id, x, y, is_down).  Contacts that were
        down before and are absent (or listed in `cancelled`) are lifted.
        """
        updates = []
        seen = set()
        for pid, x, y, is_down in contacts:
            seen.add(pid)
            if is_down:
                if pid in self._down:
                    flags = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
                else:
                    flags = POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
                    if not self._down:
                        self._primary = pid
                updates.append((pid, x, y, flags))
                self._down[pid] = (x, y)
            elif pid in self._down:
                updates.append((pid, x, y, POINTER_FLAG_UP))
        for pid, (x, y) in list(self._down.items()):
            if pid not in seen:
                updates.append((pid, x, y, POINTER_FLAG_UP))

        if not updates:
            return True
        updates = updates[:self._max]
        for i, (pid, x, y, flags) in enumerate(updates):
            if pid == self._primary:
                flags |= POINTER_FLAG_PRIMARY
            self._fill(i, pid, x, y, flags)
        ok = _inject(self._device, self._buf, len(updates))

        for pid, _, _, flags in updates:
            if flags & POINTER_FLAG_UP:
                self._down.pop(pid, None)
                if pid == self._primary:
                    self._primary = None
        return ok

    def release(self):
        """Lift every contact (used on disconnect)."""
        self.frame([])

    def close(self):
        self.release()
        _destroy_device(self._device)
        self._device = None


# ---------------------------------------------------------------------------
# Pen presence (for palm rejection)
# ---------------------------------------------------------------------------

class Presence:
    """Tracks whether the pen is physically near the tablet, whatever it is injected as."""

    def __init__(self):
        self.in_range = False
        self._left_at = float('-inf')

    def update(self, in_range):
        if self.in_range and not in_range:
            self._left_at = time.monotonic()
        self.in_range = in_range

    def near(self, grace=TOUCH_GRACE_SECONDS):
        """True while the pen is in range, or left range less than `grace` seconds ago."""
        return self.in_range or (time.monotonic() - self._left_at) < grace


# ---------------------------------------------------------------------------
# Mouse (SendInput): pen mouse mode and the trackpad
# ---------------------------------------------------------------------------

class MouseInjector:
    """
    Drives the real mouse pointer.  update() is the pen's mouse mode
    (absolute position, left button on contact); move_relative(), button(),
    click() and wheel() serve the trackpad.
    """

    def __init__(self):
        self.down = False
        self._x = self._y = 0
        self._buf = (INPUT * 2)()
        for info in self._buf:
            info.type = INPUT_MOUSE
        self._kbuf = (INPUT * 1)()
        self._kbuf[0].type = INPUT_KEYBOARD
        self._vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        self._vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        self._vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        self._vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))

    def _send(self, events):
        """events: list of (dx, dy, flags, data), at most two."""
        for i, (dx, dy, flags, data) in enumerate(events):
            mi = self._buf[i].mi
            mi.dx, mi.dy = int(dx), int(dy)
            mi.mouseData = data & 0xFFFFFFFF
            mi.dwFlags   = flags
            mi.time      = 0
        return _send_input(self._buf, len(events))

    def _absolute(self, x, y):
        return ((x - self._vx) * 65536 // self._vw,
                (y - self._vy) * 65536 // self._vh)

    # -- pen mouse mode ------------------------------------------------------

    def update(self, *, in_range, contact, x, y):
        if not in_range:
            self.release()
            return
        self._x, self._y = x, y
        flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        if contact and not self.down:
            flags |= MOUSEEVENTF_LEFTDOWN
            self.down = True
        elif not contact and self.down:
            flags |= MOUSEEVENTF_LEFTUP
            self.down = False
        ax, ay = self._absolute(x, y)
        self._send([(ax, ay, flags, 0)])

    def release(self):
        """Release the left button if the pen left it pressed."""
        if self.down:
            self.down = False
            self._send([(0, 0, MOUSEEVENTF_LEFTUP, 0)])

    # -- trackpad primitives -------------------------------------------------

    def move_relative(self, dx, dy):
        self._send([(dx, dy, MOUSEEVENTF_MOVE, 0)])

    def button(self, *, left=True, down=True):
        if left:
            flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
            self.down = down
        else:
            flags = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        self._send([(0, 0, flags, 0)])

    def click(self, *, left=True):
        if left:
            self._send([(0, 0, MOUSEEVENTF_LEFTDOWN, 0), (0, 0, MOUSEEVENTF_LEFTUP, 0)])
        else:
            self._send([(0, 0, MOUSEEVENTF_RIGHTDOWN, 0), (0, 0, MOUSEEVENTF_RIGHTUP, 0)])

    def wheel(self, delta, *, horizontal=False):
        self._send([(0, 0, MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL, int(delta))])

    def key(self, vk, *, down=True):
        ki = self._kbuf[0].ki
        ki.wVk     = vk
        ki.wScan   = 0
        ki.dwFlags = 0 if down else KEYEVENTF_KEYUP
        ki.time    = 0
        return _send_input(self._kbuf, 1)


class Trackpad:
    """
    Turns finger contacts into relative mouse input, like a laptop touchpad.

    One finger moves the cursor.  Taps follow the Windows precision-touchpad
    model ("tap twice and drag"): when a tap lifts, the left button goes down
    and is held open for DRAG_WINDOW seconds.  If nothing follows, it is
    released, which completes the click.  If a second touch lands in that
    time the same press simply continues: moving or holding that finger is a
    drag (one continuous press, so nothing is clicked before the drag), and
    lifting it again quickly makes a double-click.

    Two fingers moving together scroll, vertically and horizontally; two
    fingers moving against each other zoom, sent as Ctrl+wheel, which is what
    Windows itself produces for touchpad pinch; a quick two-finger tap
    right-clicks.  Takes the same frame() contacts as TouchInjector, so palm
    rejection applies unchanged.
    """

    TAP_TIME           = 0.25   # s: a shorter contact that stays in place is a tap
    TAP_DIST           = 12.0   # px a finger may stray from where it landed and still be a tap
    # After a tap the press is held open this long for a second touch (tap and
    # drag, double tap).  It is also how long a plain click's release is
    # delayed, the same trade-off Windows makes for its own touchpads.
    # Measured on a ThinkPad X9 (Sensel precision touchpad): the button goes
    # down the moment the finger lifts and, if no second touch follows, is
    # released 216 to 230 ms later; a second touch 138 ms after the tap
    # continued the press as a drag, and a drag's button is released the
    # moment its finger lifts.
    DRAG_WINDOW        = 0.225
    GAIN               = 0.7    # cursor px per trackpad-plane px of finger movement, before acceleration
    ACCEL_DIST         = 10.0   # per-report movement (px) above which acceleration kicks in
    ACCEL_MAX          = 2.5    # maximum acceleration multiplier
    WHEEL_PER_PX       = 6.0    # wheel units per px of two-finger travel (120 = one notch)
    PINCH_WHEEL_PER_PX = 2.0    # wheel units per px of change in finger distance

    # Scroll or pinch is decided from how each finger moved since it landed.
    DECIDE_DIST        = 15.0   # px a finger must travel before two fingers commit
    FOLLOW_FRACTION    = 0.35   # the slower finger counts as moving once it covers this share of the faster one's travel
    # While scrolling, net travel along one axis that outweighs the other by
    # RAIL_RATIO locks the scroll to that axis (wobble cancels out); diagonal
    # movement stays free.
    RAIL_RATIO         = 2.5
    RAIL_DECAY         = 0.9    # per report: how quickly older travel stops counting

    # Edge motion: while dragging, a finger within EDGE_ZONE plane px of the
    # panel's border keeps the cursor moving towards that border at EDGE_SPEED
    # cursor px/s, so a drag can go further than the panel.  A plane px is
    # about 0.11 mm on the panel, so the zone is roughly 13 mm wide.
    EDGE_ZONE               = 120.0
    EDGE_SPEED              = 500.0
    EDGE_INTERVAL           = 1 / 60
    EDGE_MOTION_WHEN_MOVING = False   # also while just moving the cursor (no button)

    def __init__(self, mouse=None, bounds=None, timer=True):
        """
        bounds: (width, height) of the plane the contacts are given in; None
                disables edge motion.
        timer:  run the background timer (tap release, hold-to-drag, edge
                motion); tests drive tick() themselves instead.
        """
        self._mouse = mouse or MouseInjector()
        self._bounds = bounds
        self._pos: dict = {}          # pid -> (x, y) of fingers currently down
        self._gesture = None
        # While set, the left button is down for a tap that awaits a second touch.
        self._tap_deadline = None
        self._rem_x = self._rem_y = 0.0
        self._wheel_v = self._wheel_h = self._zoom_acc = 0.0
        self._edge_vec = (0.0, 0.0)
        self._edge_rem_x = self._edge_rem_y = 0.0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        if timer:
            threading.Thread(target=self._tick_loop, name="remouse-trackpad", daemon=True).start()

    def _centroid(self):
        xs = [x for x, _ in self._pos.values()]
        ys = [y for _, y in self._pos.values()]
        return sum(xs) / len(xs), sum(ys) / len(ys)

    def _spread(self):
        """Distance between the first two fingers (0 with fewer than two)."""
        pts = list(self._pos.values())
        if len(pts) < 2:
            return 0.0
        (x1, y1), (x2, y2) = pts[0], pts[1]
        return math.hypot(x2 - x1, y2 - y1)

    def _button(self, down):
        self._mouse.button(left=True, down=down)

    def frame(self, contacts, cancelled=()):
        """
        contacts: iterable of (pointer_id, x, y, is_down).  A pid in
        `cancelled` (a palm, or a finger overruled by the pen) is removed and
        the gesture it belonged to can no longer end as a tap or click.
        """
        with self._lock:
            self._frame(contacts, cancelled)
            self._update_edge()
            if self._needs_ticks():
                self._wake.set()

    # -- timer: tap release, hold-to-drag, edge motion ------------------------

    def _needs_ticks(self):
        g = self._gesture
        return (self._edge_vec != (0.0, 0.0) or self._tap_deadline is not None
                or (g is not None and g['kind'] == 'drag_or_tap'))

    def tick(self, now, dt):
        """Advance time-based behaviour."""
        with self._lock:
            if self._tap_deadline is not None and now >= self._tap_deadline:
                self._tap_deadline = None
                self._button(False)             # nothing followed the tap: the click completes
            g = self._gesture
            if g is not None and g['kind'] == 'drag_or_tap' and now - g['start'] >= self.TAP_TIME:
                g['kind'] = 'drag'              # held too long for a second tap
                self._update_edge()
            self.edge_tick(dt)

    def _tick_loop(self):
        while not self._stop:
            self._wake.wait()
            self._wake.clear()
            last = time.monotonic()
            while not self._stop and self._needs_ticks():
                wait = self.EDGE_INTERVAL
                deadline = self._tap_deadline
                if deadline is not None:        # wake exactly when a held tap is due for release
                    wait = min(wait, max(0.001, deadline - time.monotonic()))
                time.sleep(wait)
                now = time.monotonic()
                self.tick(now, now - last)
                last = now

    # -- edge motion ---------------------------------------------------------

    def _edge_vector(self, x, y):
        w, h = self._bounds
        vx = -1.0 if x <= self.EDGE_ZONE else (1.0 if x >= w - self.EDGE_ZONE else 0.0)
        vy = -1.0 if y <= self.EDGE_ZONE else (1.0 if y >= h - self.EDGE_ZONE else 0.0)
        if vx and vy:
            vx *= 0.7071
            vy *= 0.7071
        return (vx, vy)

    def _update_edge(self):
        g = self._gesture
        active = (
            g is not None and self._bounds is not None and len(self._pos) == 1
            and (g['kind'] == 'drag' or (g['kind'] == 'move' and self.EDGE_MOTION_WHEN_MOVING))
        )
        vec = self._edge_vector(*next(iter(self._pos.values()))) if active else (0.0, 0.0)
        if vec != self._edge_vec:
            self._edge_rem_x = self._edge_rem_y = 0.0
        self._edge_vec = vec

    def edge_tick(self, dt):
        """Advance edge motion by dt seconds (called by the timer thread)."""
        vx, vy = self._edge_vec
        if not vx and not vy:
            return
        fx = vx * self.EDGE_SPEED * dt + self._edge_rem_x
        fy = vy * self.EDGE_SPEED * dt + self._edge_rem_y
        ix, iy = int(fx), int(fy)
        self._edge_rem_x, self._edge_rem_y = fx - ix, fy - iy
        if ix or iy:
            self._mouse.move_relative(ix, iy)

    # -- gesture recognition -------------------------------------------------

    def _frame(self, contacts, cancelled):
        now = time.monotonic()
        g = self._gesture
        for pid in cancelled:
            if pid in self._pos and g is not None:
                g['cancelled'] = True
            self._pos.pop(pid, None)

        seen = set()
        for pid, x, y, is_down in contacts:
            seen.add(pid)
            if is_down:
                self._pos[pid] = (x, y)
            else:
                self._pos.pop(pid, None)
        for pid in list(self._pos):
            if pid not in seen:
                del self._pos[pid]

        n = len(self._pos)

        if g is None:
            if n == 0:
                return
            held = False
            if self._tap_deadline is not None:
                # A touch while a tap's press is still held open.
                in_time = now < self._tap_deadline
                self._tap_deadline = None
                if n == 1 and in_time:
                    held = True                 # the same press continues: drag or double tap
                else:
                    self._button(False)         # finish that click first
            kind = 'two' if n >= 2 else ('drag_or_tap' if held else 'move')
            self._gesture = {'kind': kind, 'start': now, 'n': n, 'max': n, 'excursion': 0.0,
                             'ref': self._centroid(), 'dist': self._spread(),
                             'origin': dict(self._pos)}
            return

        if n == 0:
            self._end(g, now)
            return

        if n != g['n']:
            # Finger count changed: re-reference so the centroid jump is not
            # treated as movement.  A second finger ends a one-finger gesture.
            g['n'] = n
            if n > g['max']:
                g['max'] = n
                if g['kind'] == 'drag_or_tap':
                    self._button(False)         # finish the held click
                    g['kind'] = 'two'
                elif g['kind'] == 'move':
                    g['kind'] = 'two'
            g['ref'] = self._centroid()
            g['dist'] = self._spread()
            g['origin'] = dict(self._pos)
            return

        # How far any finger has strayed from where it landed.
        origin = g['origin']
        for pid, (x, y) in self._pos.items():
            ox, oy = origin.setdefault(pid, (x, y))
            g['excursion'] = max(g['excursion'], math.hypot(x - ox, y - oy))

        if g['kind'] in ('two', 'scroll', 'pinch') and n < 2:
            return                      # a finger lifted: freeze until all are up

        cx, cy = self._centroid()
        rx, ry = g['ref']
        dx, dy = cx - rx, cy - ry
        g['ref'] = (cx, cy)

        if g['kind'] == 'drag_or_tap':
            if g['excursion'] < self.TAP_DIST and now - g['start'] < self.TAP_TIME:
                return                  # may still be the second tap of a double-click: keep the cursor still
            g['kind'] = 'drag'
        if g['kind'] in ('move', 'drag'):
            self._move(dx, dy)
            return

        d = self._spread()
        dd = d - g['dist']
        g['dist'] = d

        if g['kind'] == 'two':
            kind = self._classify_two(g)
            if kind is None:
                return
            g['kind'] = kind
            if kind == 'pinch':
                self._mouse.key(VK_CONTROL, down=True)
            else:
                # Start railed along the direction travelled so far.
                pts = list(g['origin'].values())
                ox = sum(p[0] for p in pts) / len(pts)
                oy = sum(p[1] for p in pts) / len(pts)
                g['ax'], g['ay'] = cx - ox, cy - oy
        if g['kind'] == 'scroll':
            self._scroll(g, dx, dy)
        else:
            self._zoom(dd)

    def _classify_two(self, g):
        """'scroll', 'pinch' or None (undecided) from how the first two fingers moved since they landed."""
        ids = [pid for pid in self._pos if pid in g['origin']][:2]
        if len(ids) < 2:
            return None
        (ax0, ay0), (bx0, by0) = g['origin'][ids[0]], g['origin'][ids[1]]
        (ax, ay), (bx, by) = self._pos[ids[0]], self._pos[ids[1]]
        v1x, v1y = ax - ax0, ay - ay0
        v2x, v2y = bx - bx0, by - by0
        m1, m2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        big, small = max(m1, m2), min(m1, m2)
        if big < self.DECIDE_DIST:
            return None
        if small >= self.FOLLOW_FRACTION * big:
            # Both fingers are moving: together is a scroll, against each other a pinch.
            return 'scroll' if v1x * v2x + v1y * v2y > 0 else 'pinch'
        if big < 2 * self.DECIDE_DIST:
            return None                 # one finger leads: give the other a moment to follow
        # One finger rests: a pinch if the gap between them changed, otherwise a scroll.
        gap0 = math.hypot(bx0 - ax0, by0 - ay0)
        gap = math.hypot(bx - ax, by - ay)
        return 'pinch' if abs(gap - gap0) >= self.DECIDE_DIST else 'scroll'

    def _end(self, g, now):
        self._gesture = None
        quick = (now - g['start'] < self.TAP_TIME and g['excursion'] < self.TAP_DIST
                 and not g.get('cancelled'))
        kind = g['kind']
        if kind == 'drag':
            self._button(False)
        elif kind == 'drag_or_tap':
            self._button(False)                 # the press held since the first tap
            if quick:
                # A second tap: release and press again, which Windows counts
                # as a double-click, and hold that press open in turn.
                self._button(True)
                self._tap_deadline = now + self.DRAG_WINDOW
        elif kind == 'move':
            if quick and g['max'] == 1:
                # A tap: press now, release when the window passes without a second touch.
                self._button(True)
                self._tap_deadline = now + self.DRAG_WINDOW
        elif kind == 'two':
            if quick and g['max'] == 2:
                self._mouse.click(left=False)
        elif kind == 'pinch':
            self._mouse.key(VK_CONTROL, down=False)

    def _zoom(self, dd):
        # Fingers moving apart zoom in: Ctrl + wheel up.
        self._zoom_acc += dd * self.PINCH_WHEEL_PER_PX
        iv = int(self._zoom_acc)
        self._zoom_acc -= iv
        if iv:
            self._mouse.wheel(iv)

    def _move(self, dx, dy):
        dist = math.hypot(dx, dy)
        accel = 1.0 + min(self.ACCEL_MAX - 1.0,
                          max(0.0, dist - self.ACCEL_DIST) / self.ACCEL_DIST)
        fx = dx * self.GAIN * accel + self._rem_x
        fy = dy * self.GAIN * accel + self._rem_y
        ix, iy = int(fx), int(fy)
        self._rem_x, self._rem_y = fx - ix, fy - iy
        if ix or iy:
            self._mouse.move_relative(ix, iy)
        return ix, iy

    def _scroll(self, g, dx, dy):
        # Rails: keep a scroll along one axis free of wobble on the other.
        g['ax'] = g['ax'] * self.RAIL_DECAY + dx
        g['ay'] = g['ay'] * self.RAIL_DECAY + dy
        if abs(g['ax']) > self.RAIL_RATIO * abs(g['ay']):
            dy = 0.0
        elif abs(g['ay']) > self.RAIL_RATIO * abs(g['ax']):
            dx = 0.0
        # Natural scrolling: the content follows the fingers, so fingers
        # moving down scroll the page up (wheel positive).
        self._wheel_v += dy * self.WHEEL_PER_PX
        self._wheel_h += -dx * self.WHEEL_PER_PX
        iv, ih = int(self._wheel_v), int(self._wheel_h)
        self._wheel_v -= iv
        self._wheel_h -= ih
        if iv:
            self._mouse.wheel(iv)
        if ih:
            self._mouse.wheel(ih, horizontal=True)

    def release(self):
        """End everything: lift a held or dragged button, release Ctrl of a pinch."""
        with self._lock:
            g = self._gesture
            self._gesture = None
            self._pos.clear()
            self._edge_vec = (0.0, 0.0)
            button_down = (self._tap_deadline is not None
                           or (g is not None and g['kind'] in ('drag', 'drag_or_tap')))
            self._tap_deadline = None
            if button_down:
                self._button(False)
            if g is not None and g['kind'] == 'pinch':
                self._mouse.key(VK_CONTROL, down=False)

    def close(self):
        self.release()
        self._stop = True
        self._wake.set()


# ---------------------------------------------------------------------------
# Coordinate mapping
# ---------------------------------------------------------------------------

def _make_mapper(monitor, mode, orientation, padding):
    """
    Returns f(raw_wacom_x, raw_wacom_y) -> (x, y) in monitor-relative pixels
    (floats, already clamped).  Expands the target by 2*padding then
    re-centres and clamps, so the tablet's outer border snaps to the edge.
    """
    width  = monitor.width  + 2 * padding
    height = monitor.height + 2 * padding
    max_x  = float(monitor.width  - 1)
    max_y  = float(monitor.height - 1)

    def to_monitor(raw_x, raw_y):
        mx, my = remap(raw_x, raw_y, wacom_max_x, wacom_max_y,
                       width, height, mode, orientation)
        return (max(0.0, min(max_x, mx - padding)),
                max(0.0, min(max_y, my - padding)))

    return to_monitor


class _Mapping:
    """Tablet-to-screen mapping for one monitor."""

    def __init__(self, monitor, mode, orientation, padding):
        self.monitor = monitor
        self.to_monitor = _make_mapper(monitor, mode, orientation, padding)
        # Dead zone radii (monitor pixels) equal to one raw tablet unit per axis.
        if orientation in ('left', 'right'):
            self.dz_rx = max(1.0, (monitor.width  + 2 * padding) / wacom_max_y)
            self.dz_ry = max(1.0, (monitor.height + 2 * padding) / wacom_max_x)
        else:
            self.dz_rx = max(1.0, (monitor.width  + 2 * padding) / wacom_max_x)
            self.dz_ry = max(1.0, (monitor.height + 2 * padding) / wacom_max_y)

    def to_screen(self, raw_x, raw_y):
        mx, my = self.to_monitor(raw_x, raw_y)
        return int(self.monitor.x + mx), int(self.monitor.y + my)


class MonitorSelector:
    """
    Holds the current _Mapping.  With monitor_num == FOLLOW_CURSOR the monitor
    under the mouse cursor is chosen each time the pen comes into range, so
    the trackpad (or any mouse) picks the monitor the pen draws on.
    """

    def __init__(self, monitor_num, mode, orientation, padding, region=False):
        self.follow = monitor_num == FOLLOW_CURSOR
        self._args = (mode, orientation, padding)
        monitor, _ = get_monitor(region, monitor_num, orientation)
        self.mapping = _Mapping(monitor, *self._args)

    @classmethod
    def fixed(cls, monitor, mode, orientation, padding):
        """A selector for a given monitor object (no screen lookup)."""
        self = cls.__new__(cls)
        self.follow = False
        self._args = (mode, orientation, padding)
        self.mapping = _Mapping(monitor, *self._args)
        return self

    def on_pen_enter(self):
        if not self.follow:
            return
        m = monitor_under_cursor()
        cur = self.mapping.monitor
        if m is not None and (m.x, m.y, m.width, m.height) != (cur.x, cur.y, cur.width, cur.height):
            self.mapping = _Mapping(m, *self._args)
            log.debug("Pen now mapped to monitor %s", m)


def trackpad_plane_size(orientation):
    """(width, height) of the trackpad plane for an orientation setting."""
    short = TRACKPAD_PLANE * wacom_max_y / wacom_max_x
    if orientation in ('left', 'right'):
        return TRACKPAD_PLANE, short      # long side horizontal
    return short, TRACKPAD_PLANE          # long side vertical


def trackpad_plane_mapper(orientation):
    """
    Returns f(raw_wacom_x, raw_wacom_y) -> (x, y) on the trackpad plane: the
    whole tablet at one uniform scale (a circle on the panel stays a circle),
    rotated for the orientation setting, never clamped.
    """
    width, height = trackpad_plane_size(orientation)
    # 'fit' with a plane of the tablet's own aspect gives equal scale on both axes.
    def to_plane(raw_x, raw_y):
        return remap(raw_x, raw_y, wacom_max_x, wacom_max_y, width, height, 'fit', orientation)
    return to_plane


def mt_to_wacom(mt_x, mt_y, mt_width, mt_height, invert_x):
    """
    Convert a touch-panel coordinate into the raw Wacom frame used by remap().

    In the raw Wacom frame X runs along the tablet's long side with 0 at the
    bottom (portrait, port down) and Y along the short side with 0 at the
    left.  The touch panel reports Y bottom-up on both models, and X
    right-to-left on the rM1.
    """
    u = mt_x / mt_width            # fraction from the display's left edge
    if invert_x:
        u = 1.0 - u
    v_from_bottom = mt_y / mt_height
    return v_from_bottom * wacom_max_x, u * wacom_max_y


# ---------------------------------------------------------------------------
# Pen loop
# ---------------------------------------------------------------------------

def _read_event(stream):
    """Read one 16-byte evdev event; returns None at end of stream."""
    data = stream.read(16)
    if not data or len(data) < 16:
        return None
    _, _, e_type, e_code, e_value = struct.unpack('2IHHi', data)
    return codes.get(e_type, {}).get(e_code), e_value


def _pen_loop(stream, pen, selector, *, threshold, smoothing,
              modifiers=None, mouse=None, presence=None):
    """
    selector:  MonitorSelector giving the current monitor mapping.
    modifiers: hotkeys.ModifierState (or None).  While .mouse is set the pen
    pointer leaves and the pen drives the real mouse; while .eraser is set the
    tip acts as the eraser end.
    """
    mouse    = mouse or MouseInjector()
    presence = presence or Presence()

    # EMA alpha: fraction of the *new* sample to use each frame.
    _EMA_ALPHA = 0.25

    x = y = press = tilt_x = tilt_y = 0
    tool_pen = tool_rubber = btn_touch = False
    saw_tool = saw_touch = False
    was_in_range = False
    smooth_x = smooth_y = dead_x = dead_y = None

    while True:
        ev = _read_event(stream)
        if ev is None:
            break
        name, value = ev

        if   name == 'ABS_X':           x = value
        elif name == 'ABS_Y':           y = value
        elif name == 'ABS_PRESSURE':    press = value
        elif name == 'ABS_TILT_X':      tilt_x = int(value * _TILT_SCALE)
        elif name == 'ABS_TILT_Y':      tilt_y = int(value * _TILT_SCALE)
        elif name == 'BTN_TOOL_PEN':    tool_pen = bool(value);    saw_tool = True
        elif name == 'BTN_TOOL_RUBBER': tool_rubber = bool(value); saw_tool = True
        elif name == 'BTN_TOUCH':       btn_touch = bool(value);   saw_touch = True
        elif name != 'SYN_REPORT':
            continue
        else:
            # Until the tablet has told us about a tool we assume the pen is
            # in range (we may have connected while it was already hovering).
            in_range = (tool_pen or tool_rubber) if saw_tool else True
            # The tablet's own contact switch decides pen-down.  The pressure
            # threshold is only a fallback for streams without BTN_TOUCH.
            contact = btn_touch if saw_touch else press > threshold
            contact = contact and in_range

            if in_range and not was_in_range:
                selector.on_pen_enter()      # follow-cursor mode picks the monitor here
            was_in_range = in_range
            mapping = selector.mapping
            monitor = mapping.monitor
            dz_rx, dz_ry = mapping.dz_rx, mapping.dz_ry

            mapped_x, mapped_y = mapping.to_monitor(x, y)

            if not in_range:
                smooth_x = smooth_y = dead_x = dead_y = None
                abs_x = int(monitor.x + mapped_x)
                abs_y = int(monitor.y + mapped_y)
            elif smoothing:
                if smooth_x is None:
                    smooth_x, smooth_y = mapped_x, mapped_y
                    dead_x,   dead_y   = smooth_x, smooth_y
                else:
                    smooth_x = _EMA_ALPHA * mapped_x + (1.0 - _EMA_ALPHA) * smooth_x
                    smooth_y = _EMA_ALPHA * mapped_y + (1.0 - _EMA_ALPHA) * smooth_y
                    dx = smooth_x - dead_x
                    dy = smooth_y - dead_y
                    if (dx / dz_rx) ** 2 + (dy / dz_ry) ** 2 >= 1.0:
                        dead_x, dead_y = smooth_x, smooth_y
                abs_x = int(monitor.x + dead_x)
                abs_y = int(monitor.y + dead_y)
            else:
                smooth_x = smooth_y = dead_x = dead_y = None
                abs_x = int(monitor.x + mapped_x)
                abs_y = int(monitor.y + mapped_y)

            presence.update(in_range)
            want_mouse  = bool(modifiers is not None and modifiers.mouse)
            want_eraser = tool_rubber or bool(
                modifiers is not None and modifiers.eraser and not want_mouse
            )

            if want_mouse:
                pen.release()           # the pen pointer leaves while the pen is a mouse
                mouse.update(in_range=in_range, contact=contact, x=abs_x, y=abs_y)
            else:
                mouse.release()
                pen.update(
                    in_range=in_range,
                    contact=contact,
                    eraser=want_eraser,
                    x=abs_x, y=abs_y,
                    pressure=press * _WIN_PRESSURE_MAX // _PEN_PRESSURE_MAX,
                    tilt_x=tilt_x, tilt_y=tilt_y,
                )


# ---------------------------------------------------------------------------
# Touch loop (runs in its own thread)
# ---------------------------------------------------------------------------

def _new_contact():
    return {'x': None, 'y': None, 'down': False, 'injected': False, 'ignored': False,
            'major': 0, 'minor': 0, 'pressure': 0}


def _is_palm(c):
    return c['major'] + c['minor'] >= PALM_SIZE


def _flush_touch(slots, injector, mt_to_screen, pen_near):
    """Build and inject one touch frame from the multitouch slot table."""
    frame = []
    cancelled = []
    # Slots are kept after a contact lifts: the kernel only reports values
    # that changed, so the next contact in the same slot may reuse the old
    # position without re-sending it.
    for slot, c in slots.items():
        pid = slot + 1
        known = c['x'] is not None and c['y'] is not None
        if not c['down']:
            if c['injected']:
                c['injected'] = False
                if known:
                    frame.append((pid, *mt_to_screen(c['x'], c['y']), False))
            continue
        if not known:
            continue
        sx, sy = mt_to_screen(c['x'], c['y'])
        if pen_near or _is_palm(c):
            # Rejected: a palm, or a finger while the pen is near.  Never
            # injected; one already injected is cancelled (no tap, no click)
            # and the contact stays ignored until it lifts.
            if c['injected']:
                cancelled.append(pid)
                c['injected'] = False
            c['ignored'] = True
        elif not c['ignored']:
            frame.append((pid, sx, sy, True))
            c['injected'] = True
    injector.frame(frame, cancelled)


def _touch_loop(stream, injector, mt_to_screen, pen_near):
    slots = {}
    current = 0
    try:
        while True:
            ev = _read_event(stream)
            if ev is None:
                break
            name, value = ev
            if name == 'ABS_MT_SLOT':
                current = value
            elif name == 'ABS_MT_TRACKING_ID':
                c = slots.setdefault(current, _new_contact())
                if value == -1:
                    c['down'] = False
                else:
                    c.update(down=True, injected=False, ignored=False,
                             major=0, minor=0, pressure=0)
            elif name == 'ABS_MT_POSITION_X':
                slots.setdefault(current, _new_contact())['x'] = value
            elif name == 'ABS_MT_POSITION_Y':
                slots.setdefault(current, _new_contact())['y'] = value
            elif name == 'ABS_MT_TOUCH_MAJOR':
                slots.setdefault(current, _new_contact())['major'] = value
            elif name == 'ABS_MT_TOUCH_MINOR':
                slots.setdefault(current, _new_contact())['minor'] = value
            elif name == 'ABS_MT_PRESSURE':
                slots.setdefault(current, _new_contact())['pressure'] = value
            elif name == 'SYN_REPORT':
                _flush_touch(slots, injector, mt_to_screen, pen_near())
    except Exception as exc:
        log.debug("Touch loop ended: %s", exc)
    finally:
        injector.close()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

TOUCH_MODES = ("off", "touch", "trackpad")


def read_tablet(rm_inputs, *, orientation, monitor_num, region, threshold, mode,
                padding=0, smoothing=False, touch="off", modifiers=None):
    """Loop forever and replay tablet events as Windows pen (and touch) input.

    Args:
        rm_inputs (dict of paramiko.ChannelFile): 'pen', 'touch' and 'button'
            streams, plus optional 'model' ('rm1' or 'rm2', default 'rm2')
        orientation (str): tablet charging-port position
        monitor_num (int): monitor index, or -1 for all monitors combined
        region (bool): let user draw a bounding box instead of using a monitor
        threshold (int): pressure needed for pen-down, only used when the
            stream carries no BTN_TOUCH events
        mode (str): fit | fill | stretch
        padding (int): screen-pixel border snap zone
        smoothing (bool): apply EMA filter to reduce jitter (adds slight latency)
        touch (str): 'off', 'touch' (fingers become Windows touch contacts)
            or 'trackpad' (fingers move the mouse like a laptop touchpad);
            True/False are accepted as 'touch'/'off'
        modifiers (hotkeys.ModifierState): eraser / mouse modifier state
    """
    selector = MonitorSelector(monitor_num, mode, orientation, padding, region=region)
    log.debug("Chose monitor: %s", selector.mapping.monitor)

    if touch is True:
        touch = "touch"
    elif touch is False or touch is None:
        touch = "off"
    if touch not in TOUCH_MODES:
        raise ValueError(f"touch must be one of {TOUCH_MODES}, got {touch!r}")

    pen      = PenInjector()
    mouse    = MouseInjector()
    presence = Presence()

    if touch != "off" and rm_inputs.get('touch') is not None:
        model = rm_inputs.get('model', 'rm2')
        mt_w, mt_h, invert_x = _MT_LAYOUT.get(model, _MT_LAYOUT['rm2'])

        if touch == "touch":
            consumer, grace = TouchInjector(), TOUCH_GRACE_SECONDS

            def mt_to_screen(mt_x, mt_y):
                return selector.mapping.to_screen(*mt_to_wacom(mt_x, mt_y, mt_w, mt_h, invert_x))
        else:
            consumer = Trackpad(bounds=trackpad_plane_size(orientation))
            grace = TRACKPAD_GRACE_SECONDS
            to_plane = trackpad_plane_mapper(orientation)

            def mt_to_screen(mt_x, mt_y):
                return to_plane(*mt_to_wacom(mt_x, mt_y, mt_w, mt_h, invert_x))
        threading.Thread(
            target=_touch_loop,
            args=(rm_inputs['touch'], consumer, mt_to_screen, lambda: presence.near(grace)),
            name="remouse-touch",
            daemon=True,
        ).start()
        log.debug("Touch %s enabled (%s layout)", touch, model)

    try:
        _pen_loop(rm_inputs['pen'], pen, selector,
                  threshold=threshold, smoothing=smoothing,
                  modifiers=modifiers, mouse=mouse, presence=presence)
    finally:
        pen.close()
        mouse.release()
