"""
Unit tests for the Windows pen/touch injection backend.

Injection is mocked, so these run without a tablet and without touching the
real pointer stack.  Run with:  python -m unittest tests.test_pen
"""
import ctypes
import struct
import unittest
from types import SimpleNamespace

from remarkable_mouse import pen
from remarkable_mouse.pen import (
    POINTER_FLAG_INRANGE, POINTER_FLAG_INCONTACT, POINTER_FLAG_PRIMARY,
    POINTER_FLAG_DOWN, POINTER_FLAG_UPDATE, POINTER_FLAG_UP,
    PEN_FLAG_NONE, PEN_FLAG_ERASER, PEN_FLAG_INVERTED, CONTACT_BUTTON_FLAGS,
    PT_PEN, PT_TOUCH,
)

HOVER   = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_PRIMARY
DOWN    = POINTER_FLAG_DOWN   | POINTER_FLAG_INRANGE | POINTER_FLAG_PRIMARY | POINTER_FLAG_INCONTACT | CONTACT_BUTTON_FLAGS
MOVE    = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_PRIMARY | POINTER_FLAG_INCONTACT | CONTACT_BUTTON_FLAGS
LIFT    = POINTER_FLAG_UP     | POINTER_FLAG_INRANGE | POINTER_FLAG_PRIMARY
LEAVE   = POINTER_FLAG_UPDATE
T_DOWN  = POINTER_FLAG_DOWN   | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
T_MOVE  = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
T_UP    = POINTER_FLAG_UP

# evdev codes
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT = 0
BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH = 320, 321, 330
ABS_X, ABS_Y, ABS_PRESSURE = 0, 1, 24
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 47, 53, 54, 57
ABS_MT_TOUCH_MAJOR, ABS_MT_TOUCH_MINOR, ABS_MT_PRESSURE = 48, 49, 58


def ev(e_type, e_code, value):
    return struct.pack('2IHHi', 0, 0, e_type, e_code, value)


class FakeStream:
    def __init__(self, packets):
        self.data = b''.join(packets)
        self.pos = 0

    def read(self, n):
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t


def _signed32(v):
    return v - (1 << 32) if v >= (1 << 31) else v


class MockInjection(unittest.TestCase):
    """Replace device creation, pointer injection, SendInput and the clock with recorders."""

    def setUp(self):
        self.frames = []
        self.mouse_events = []
        self.clock = FakeClock()
        self._orig = (pen._create_device, pen._destroy_device, pen._inject, pen._send_input, pen.time)
        pen._create_device = lambda ptype, count: 1
        pen._destroy_device = lambda device: None
        pen.time = self.clock

        def fake_send_input(buf, count):
            for i in range(count):
                info = buf[i]
                if info.type == pen.INPUT_MOUSE:
                    mi = info.mi
                    self.mouse_events.append(('mouse', mi.dx, mi.dy, mi.dwFlags, _signed32(mi.mouseData)))
                else:
                    self.mouse_events.append(('key', info.ki.wVk, info.ki.dwFlags))
            return True

        pen._send_input = fake_send_input

        def fake_inject(device, buf, count):
            frame = []
            for i in range(count):
                info = buf[i]
                if info.type == PT_PEN:
                    p = info.penInfo
                    frame.append(dict(
                        type=PT_PEN, id=p.pointerInfo.pointerId,
                        flags=p.pointerInfo.pointerFlags, pen=p.penFlags,
                        x=p.pointerInfo.ptPixelLocation.x, y=p.pointerInfo.ptPixelLocation.y,
                        pressure=p.pressure, tilt=(p.tiltX, p.tiltY),
                    ))
                else:
                    t = info.touchInfo
                    frame.append(dict(
                        type=PT_TOUCH, id=t.pointerInfo.pointerId,
                        flags=t.pointerInfo.pointerFlags,
                        x=t.pointerInfo.ptPixelLocation.x, y=t.pointerInfo.ptPixelLocation.y,
                    ))
            self.frames.append(frame)
            return True

        pen._inject = fake_inject

    def tearDown(self):
        (pen._create_device, pen._destroy_device, pen._inject,
         pen._send_input, pen.time) = self._orig

    def pen_flags(self):
        return [(f[0]['flags'], f[0]['pen'], f[0]['pressure']) for f in self.frames]

    def mouse_flags(self):
        return [e[3] if e[0] == 'mouse' else ('key', e[1], e[2]) for e in self.mouse_events]


class StructLayout(unittest.TestCase):
    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "64-bit layout")
    def test_sizes_match_sdk(self):
        self.assertEqual(ctypes.sizeof(pen.POINTER_INFO), 96)
        self.assertEqual(ctypes.sizeof(pen.POINTER_PEN_INFO), 120)
        self.assertEqual(ctypes.sizeof(pen.POINTER_TOUCH_INFO), 144)
        self.assertEqual(ctypes.sizeof(pen.POINTER_TYPE_INFO), 152)
        self.assertEqual(ctypes.sizeof(pen.INPUT), 40)

    def test_union_members_overlap(self):
        info = pen.POINTER_TYPE_INFO()
        info.penInfo.pointerInfo.pointerId = 7
        self.assertEqual(info.touchInfo.pointerInfo.pointerId, 7)


class PenStateMachine(MockInjection):
    def test_hover_down_move_lift_hover_leave(self):
        p = pen.PenInjector()
        p.update(in_range=True,  contact=False, eraser=False, x=10, y=10, pressure=5)
        p.update(in_range=True,  contact=True,  eraser=False, x=11, y=10, pressure=100)
        p.update(in_range=True,  contact=True,  eraser=False, x=12, y=10, pressure=200)
        p.update(in_range=True,  contact=False, eraser=False, x=13, y=10, pressure=0)
        p.update(in_range=True,  contact=False, eraser=False, x=14, y=10, pressure=3)
        p.update(in_range=False, contact=False, eraser=False, x=14, y=10, pressure=0)
        p.update(in_range=False, contact=False, eraser=False, x=14, y=10, pressure=0)
        self.assertEqual(self.pen_flags(), [
            (HOVER, PEN_FLAG_NONE, 0),       # pressure forced to 0 while hovering
            (DOWN,  PEN_FLAG_NONE, 100),
            (MOVE,  PEN_FLAG_NONE, 200),
            (LIFT,  PEN_FLAG_NONE, 0),       # still in range after lifting
            (HOVER, PEN_FLAG_NONE, 0),
            (LEAVE, PEN_FLAG_NONE, 0),       # one leave frame, then silence
        ])
        self.assertFalse(p.in_range)

    def test_out_of_range_while_down_lifts_and_leaves(self):
        p = pen.PenInjector()
        p.update(in_range=True,  contact=True,  eraser=False, x=0, y=0, pressure=50)
        p.update(in_range=False, contact=False, eraser=False, x=0, y=0, pressure=0)
        self.assertEqual([f for f, _, _ in self.pen_flags()], [DOWN, POINTER_FLAG_UP])

    def test_eraser_flip_reenters_with_eraser_flags(self):
        p = pen.PenInjector()
        p.update(in_range=True, contact=False, eraser=False, x=0, y=0, pressure=0)
        p.update(in_range=True, contact=False, eraser=True,  x=0, y=0, pressure=0)
        p.update(in_range=True, contact=True,  eraser=True,  x=0, y=0, pressure=300)
        p.update(in_range=True, contact=False, eraser=True,  x=0, y=0, pressure=0)
        self.assertEqual(self.pen_flags(), [
            (HOVER, PEN_FLAG_NONE, 0),
            (LEAVE, PEN_FLAG_NONE, 0),                       # old tool leaves
            (HOVER, PEN_FLAG_INVERTED, 0),                   # eraser enters, hovering
            (DOWN,  PEN_FLAG_ERASER | PEN_FLAG_INVERTED, 300),  # ERASER only while in contact
            (LIFT,  PEN_FLAG_INVERTED, 0),
        ])

    def test_release_sends_leave_only_when_in_range(self):
        p = pen.PenInjector()
        p.release()
        self.assertEqual(self.frames, [])
        p.update(in_range=True, contact=True, eraser=False, x=5, y=6, pressure=10)
        p.release()
        self.assertEqual(self.frames[-1][0]['flags'], POINTER_FLAG_UP)
        self.assertEqual((self.frames[-1][0]['x'], self.frames[-1][0]['y']), (5, 6))

    def test_presence_grace_period(self):
        pr = pen.Presence()
        self.assertFalse(pr.near())
        pr.update(True)
        self.assertTrue(pr.near())
        self.clock.t = 10.0
        pr.update(False)
        self.clock.t = 10.3
        self.assertTrue(pr.near(grace=0.5))
        self.clock.t = 10.6
        self.assertFalse(pr.near(grace=0.5))


class TouchContacts(MockInjection):
    def test_two_finger_gesture(self):
        t = pen.TouchInjector()
        t.frame([(1, 100, 100, True)])
        t.frame([(1, 101, 100, True), (2, 200, 200, True)])
        t.frame([(1, 102, 100, True), (2, 201, 200, True)])
        t.frame([(1, 103, 100, True)])                  # finger 2 missing -> lifted
        t.frame([(1, 103, 100, False)])
        t.frame([])                                     # nothing down: no injection
        P = POINTER_FLAG_PRIMARY
        self.assertEqual(
            [[(c['id'], c['flags']) for c in f] for f in self.frames],
            [
                [(1, T_DOWN | P)],
                [(1, T_MOVE | P), (2, T_DOWN)],
                [(1, T_MOVE | P), (2, T_MOVE)],
                [(1, T_MOVE | P), (2, T_UP)],
                [(1, T_UP | P)],
            ],
        )
        self.assertEqual(t._down, {})

    def test_new_gesture_gets_new_primary(self):
        t = pen.TouchInjector()
        t.frame([(3, 0, 0, True)])
        t.frame([])
        t.frame([(4, 0, 0, True)])
        self.assertTrue(self.frames[-1][0]['flags'] & POINTER_FLAG_PRIMARY)


MONITOR = SimpleNamespace(x=0, y=0, width=1920, height=1080)


class PenLoop(MockInjection):
    def run_loop(self, packets, threshold=600):
        p = pen.PenInjector()
        selector = pen.MonitorSelector.fixed(MONITOR, 'fill', 'right', 0)
        pen._pen_loop(FakeStream(packets), p, selector, threshold=threshold, smoothing=False)
        return p

    def test_btn_touch_decides_contact_not_pressure(self):
        packets = [
            ev(EV_KEY, BTN_TOOL_PEN, 1), ev(EV_ABS, ABS_X, 10000), ev(EV_ABS, ABS_Y, 8000), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_KEY, BTN_TOUCH, 1), ev(EV_ABS, ABS_PRESSURE, 100), ev(EV_SYN, SYN_REPORT, 0),   # light touch, below 600
            ev(EV_ABS, ABS_PRESSURE, 2000), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_KEY, BTN_TOUCH, 0), ev(EV_ABS, ABS_PRESSURE, 0), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_KEY, BTN_TOOL_PEN, 0), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_SYN, SYN_REPORT, 0),                                                              # trailing report: ignored
        ]
        self.run_loop(packets)
        self.assertEqual(self.pen_flags(), [
            (HOVER, PEN_FLAG_NONE, 0),
            (DOWN,  PEN_FLAG_NONE, 100 * 1024 // 4095),
            (MOVE,  PEN_FLAG_NONE, 2000 * 1024 // 4095),
            (LIFT,  PEN_FLAG_NONE, 0),
            (LEAVE, PEN_FLAG_NONE, 0),
        ])

    def test_pressure_fallback_without_btn_touch(self):
        packets = [
            ev(EV_ABS, ABS_PRESSURE, 100),  ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_PRESSURE, 1000), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets, threshold=600)
        self.assertEqual([f for f, _, _ in self.pen_flags()], [HOVER, DOWN])

    def test_rubber_tool_sets_eraser(self):
        packets = [
            ev(EV_KEY, BTN_TOOL_RUBBER, 1), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_KEY, BTN_TOUCH, 1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([pf for _, pf, _ in self.pen_flags()],
                         [PEN_FLAG_INVERTED, PEN_FLAG_ERASER | PEN_FLAG_INVERTED])

    def test_eof_then_close_sends_leave(self):
        packets = [ev(EV_KEY, BTN_TOOL_PEN, 1), ev(EV_SYN, SYN_REPORT, 0)]
        p = self.run_loop(packets)
        self.assertTrue(p.in_range)       # the loop alone leaves the pointer; read_tablet's finally closes it
        p.close()
        self.assertEqual(self.frames[-1][0]['flags'], LEAVE)


class TouchMapping(unittest.TestCase):
    def test_rm2_corners_map_to_wacom_frame(self):
        W, H = pen.wacom_max_x, pen.wacom_max_y
        # bottom-left of the portrait display (touch y=0 is the bottom)
        self.assertEqual(pen.mt_to_wacom(0, 0, 1403, 1871, False), (0.0, 0.0))
        # top-right
        self.assertEqual(pen.mt_to_wacom(1403, 1871, 1403, 1871, False), (float(W), float(H)))
        # top-left: top -> wacom x max, left -> wacom y 0
        self.assertEqual(pen.mt_to_wacom(0, 1871, 1403, 1871, False), (float(W), 0.0))

    def test_rm1_x_is_mirrored(self):
        W, H = pen.wacom_max_x, pen.wacom_max_y
        self.assertEqual(pen.mt_to_wacom(0, 0, 767, 1023, True), (0.0, float(H)))
        self.assertEqual(pen.mt_to_wacom(767, 1023, 767, 1023, True), (float(W), 0.0))

    def test_touch_lands_inside_monitor_for_every_orientation(self):
        for orientation in ('top', 'bottom', 'left', 'right'):
            to_monitor = pen._make_mapper(MONITOR, 'fill', orientation, 0)
            for mt_x, mt_y in ((0, 0), (700, 900), (1403, 1871), (100, 1700)):
                mx, my = to_monitor(*pen.mt_to_wacom(mt_x, mt_y, 1403, 1871, False))
                self.assertTrue(0 <= mx <= MONITOR.width - 1, (orientation, mt_x, mt_y, mx))
                self.assertTrue(0 <= my <= MONITOR.height - 1, (orientation, mt_x, mt_y, my))


class TrackpadPlane(unittest.TestCase):
    MT_W, MT_H = 1403, 1871          # rM2 panel, 1 unit is about 0.11 mm on both axes

    def plane_points(self, orientation, points):
        to_plane = pen.trackpad_plane_mapper(orientation)
        return [to_plane(*pen.mt_to_wacom(x, y, self.MT_W, self.MT_H, False)) for x, y in points]

    def test_circle_on_panel_is_circle_on_plane(self):
        import math
        cx, cy, r = 700, 900, 300
        circle = [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in (i * math.pi / 8 for i in range(16))]
        for orientation in ('top', 'bottom', 'left', 'right'):
            pts = self.plane_points(orientation, circle)
            ox, oy = self.plane_points(orientation, [(cx, cy)])[0]
            radii = [math.hypot(x - ox, y - oy) for x, y in pts]
            self.assertLess((max(radii) - min(radii)) / max(radii), 0.01, orientation)

    def test_whole_panel_is_used_without_clamping(self):
        for orientation, long_axis in (('right', 0), ('left', 0), ('top', 1), ('bottom', 1)):
            pts = self.plane_points(orientation, [(0, 0), (self.MT_W, 0), (0, self.MT_H), (self.MT_W, self.MT_H)])
            span = max(p[long_axis] for p in pts) - min(p[long_axis] for p in pts)
            self.assertAlmostEqual(span, pen.TRACKPAD_PLANE, delta=2, msg=orientation)

    def test_direction_follows_orientation(self):
        # Moving the finger towards the tablet's top edge (mt_y up): with the port
        # on the right that edge is on the left, so the cursor moves left; with
        # the port on the left it moves right; with the port down it moves up.
        start, up = (700, 900), (700, 1100)
        (x0, y0), (x1, y1) = self.plane_points('right', [start, up])
        self.assertLess(x1 - x0, -50); self.assertAlmostEqual(y1, y0, delta=1)
        (x0, y0), (x1, y1) = self.plane_points('left', [start, up])
        self.assertGreater(x1 - x0, 50); self.assertAlmostEqual(y1, y0, delta=1)
        (x0, y0), (x1, y1) = self.plane_points('bottom', [start, up])
        self.assertLess(y1 - y0, -50); self.assertAlmostEqual(x1, x0, delta=1)


class TouchLoop(MockInjection):
    def run_loop(self, packets, near=False):
        t = pen.TouchInjector()
        pen._touch_loop(FakeStream(packets), t, lambda x, y: (x, y), lambda: near)
        return t

    def test_protocol_b_slots(self):
        packets = [
            ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_TRACKING_ID, 40),
            ev(EV_ABS, ABS_MT_POSITION_X, 100), ev(EV_ABS, ABS_MT_POSITION_Y, 200), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_SLOT, 1), ev(EV_ABS, ABS_MT_TRACKING_ID, 41),
            ev(EV_ABS, ABS_MT_POSITION_X, 300), ev(EV_ABS, ABS_MT_POSITION_Y, 400), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_POSITION_X, 110), ev(EV_SYN, SYN_REPORT, 0),  # slot 1 unchanged
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),                            # slot 0 lifts
            ev(EV_ABS, ABS_MT_SLOT, 1), ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        P = POINTER_FLAG_PRIMARY
        self.assertEqual(
            [[(c['id'], c['x'], c['y'], c['flags']) for c in f] for f in self.frames],
            [
                [(1, 100, 200, T_DOWN | P)],
                [(1, 100, 200, T_MOVE | P), (2, 300, 400, T_DOWN)],
                [(1, 110, 200, T_MOVE | P), (2, 300, 400, T_MOVE)],
                [(1, 110, 200, T_UP | P),   (2, 300, 400, T_MOVE)],
                [(2, 300, 400, T_UP)],
            ],
        )

    def test_palm_rejection_while_pen_near(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 5), ev(EV_ABS, ABS_MT_POSITION_Y, 5),
            ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 6), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets, near=True)
        self.assertEqual(self.frames, [])

    def test_pen_arriving_mid_gesture_lifts_finger(self):
        near = [False]
        t = pen.TouchInjector()
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 5), ev(EV_ABS, ABS_MT_POSITION_Y, 5),
            ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 6), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 7), ev(EV_SYN, SYN_REPORT, 0),
        ]
        stream = FakeStream(packets)
        orig_read = stream.read
        reads = [0]

        def read(n):
            reads[0] += 1
            if reads[0] == 6:      # the second report's SYN is the 6th packet
                near[0] = True
            return orig_read(n)

        stream.read = read
        pen._touch_loop(stream, t, lambda x, y: (x, y), lambda: near[0])
        flags = [[c['flags'] for c in f] for f in self.frames]
        self.assertEqual(flags[0], [T_DOWN | POINTER_FLAG_PRIMARY])
        self.assertEqual(flags[1], [T_UP | POINTER_FLAG_PRIMARY])
        self.assertEqual(len(flags), 2)      # third report: finger stays ignored

    def test_palm_sized_contact_is_never_injected(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 1100),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 44), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 61), ev(EV_ABS, ABS_MT_PRESSURE, 173),
            ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 905), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual(self.frames, [])

    def test_fingertip_sizes_pass(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 900),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 17), ev(EV_ABS, ABS_MT_PRESSURE, 110),
            ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([[c['flags'] for c in f] for f in self.frames],
                         [[T_DOWN | POINTER_FLAG_PRIMARY], [T_UP | POINTER_FLAG_PRIMARY]])

    def test_hard_finger_press_is_not_a_palm(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 900),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_ABS, ABS_MT_PRESSURE, 230), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 910), ev(EV_ABS, ABS_MT_PRESSURE, 250), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([[c['flags'] for c in f] for f in self.frames],
                         [[T_DOWN | POINTER_FLAG_PRIMARY], [T_MOVE | POINTER_FLAG_PRIMARY], [T_UP | POINTER_FLAG_PRIMARY]])

    def test_contact_growing_into_a_palm_is_cancelled(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 900),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 52), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 61), ev(EV_SYN, SYN_REPORT, 0),  # grows: cancelled
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 17), ev(EV_SYN, SYN_REPORT, 0),  # shrinks: still ignored
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([[c['flags'] for c in f] for f in self.frames],
                         [[T_DOWN | POINTER_FLAG_PRIMARY], [T_UP | POINTER_FLAG_PRIMARY]])

    def test_light_palm_reading_is_still_rejected(self):
        # smallest palm body measured: major 35, minor 44
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 822), ev(EV_ABS, ABS_MT_POSITION_Y, 928),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 35), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 44), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual(self.frames, [])

    def test_finger_pressed_flat_while_dragging_is_kept(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 900),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 17), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_POSITION_X, 920), ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 35), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 26),
            ev(EV_ABS, ABS_MT_PRESSURE, 240), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([[c['flags'] for c in f] for f in self.frames],
                         [[T_DOWN | POINTER_FLAG_PRIMARY], [T_MOVE | POINTER_FLAG_PRIMARY], [T_UP | POINTER_FLAG_PRIMARY]])

    def test_new_contact_in_reused_slot_starts_with_fresh_size(self):
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 900),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 52), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 70), ev(EV_SYN, SYN_REPORT, 0),  # palm
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, 2), ev(EV_ABS, ABS_MT_POSITION_X, 910), ev(EV_SYN, SYN_REPORT, 0),  # finger, size not yet reported
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        self.run_loop(packets)
        self.assertEqual([[c['flags'] for c in f] for f in self.frames],
                         [[T_DOWN | POINTER_FLAG_PRIMARY], [T_UP | POINTER_FLAG_PRIMARY]])


from remarkable_mouse.hotkeys import ModifierState
from remarkable_mouse.pen import (
    MOUSEEVENTF_MOVE as M_MOVE, MOUSEEVENTF_ABSOLUTE as M_ABS, MOUSEEVENTF_VIRTUALDESK as M_VDESK,
    MOUSEEVENTF_LEFTDOWN as M_LDOWN, MOUSEEVENTF_LEFTUP as M_LUP,
    MOUSEEVENTF_RIGHTDOWN as M_RDOWN, MOUSEEVENTF_RIGHTUP as M_RUP,
    MOUSEEVENTF_WHEEL as M_WHEEL, MOUSEEVENTF_HWHEEL as M_HWHEEL,
    KEYEVENTF_KEYUP, VK_CONTROL,
)
M_ABSMOVE = M_MOVE | M_ABS | M_VDESK
CTRL_DOWN = ('key', VK_CONTROL, 0)
CTRL_UP   = ('key', VK_CONTROL, KEYEVENTF_KEYUP)


class MouseInjection(MockInjection):
    def test_absolute_move_button_and_release(self):
        m = pen.MouseInjector()
        cx, cy = m._vx + m._vw // 2, m._vy + m._vh // 2
        m.update(in_range=True,  contact=False, x=cx, y=cy)
        m.update(in_range=True,  contact=True,  x=cx, y=cy)
        m.update(in_range=True,  contact=True,  x=cx + 1, y=cy)
        m.update(in_range=False, contact=False, x=0, y=0)
        self.assertEqual(self.mouse_flags(), [M_ABSMOVE, M_ABSMOVE | M_LDOWN, M_ABSMOVE, M_LUP])
        self.assertEqual(self.mouse_events[0][1:3], ((m._vw // 2) * 65536 // m._vw, (m._vh // 2) * 65536 // m._vh))
        self.assertFalse(m.down)

    def test_trackpad_primitives(self):
        m = pen.MouseInjector()
        m.move_relative(-3, 7)
        m.click(left=True)
        m.click(left=False)
        m.wheel(-120)
        m.wheel(30, horizontal=True)
        m.key(VK_CONTROL, down=True)
        m.key(VK_CONTROL, down=False)
        self.assertEqual(self.mouse_events[0], ('mouse', -3, 7, M_MOVE, 0))
        self.assertEqual(self.mouse_flags()[1:], [M_LDOWN, M_LUP, M_RDOWN, M_RUP, M_WHEEL, M_HWHEEL,
                                                   CTRL_DOWN, CTRL_UP])
        self.assertEqual(self.mouse_events[5][4], -120)
        self.assertEqual(self.mouse_events[6][4], 30)


class TrackpadGestures(MockInjection):
    BOUNDS = (1920.0, 1440.0)

    def setUp(self):
        super().setUp()
        self.pad = pen.Trackpad(pen.MouseInjector(), timer=False)      # no bounds: no edge motion

    def with_edges(self):
        self.pad = pen.Trackpad(pen.MouseInjector(), bounds=self.BOUNDS, timer=False)

    def at(self, t, contacts, cancelled=()):
        self.clock.t = t
        self.pad.frame(contacts, cancelled)

    def tick(self, t):
        self.clock.t = t
        self.pad.tick(t, 0.016)

    def tap(self, t=0.00, x=100, y=100, pid=1):
        """A quick tap; the left button is down afterwards, held open for a second touch."""
        self.at(t, [(pid, x, y, True)])
        self.at(t + 0.10, [(pid, x, y, False)])

    # -- one finger ----------------------------------------------------------

    def test_one_finger_moves_cursor_without_clicking(self):
        self.at(0.00, [(1, 100, 100, True)])
        self.at(0.02, [(1, 110, 100, True)])
        self.at(0.04, [(1, 120, 100, True)])
        self.at(0.06, [(1, 120, 110, True)])
        self.at(0.08, [(1, 120, 110, False)])
        # 10 px * GAIN 0.7 = 7 px per report
        self.assertEqual(self.mouse_events, [
            ('mouse', 7, 0, M_MOVE, 0), ('mouse', 7, 0, M_MOVE, 0), ('mouse', 0, 7, M_MOVE, 0),
        ])

    def test_fast_movement_is_accelerated(self):
        self.at(0.00, [(1, 100, 100, True)])
        self.at(0.02, [(1, 130, 100, True)])       # 30 px in one report
        self.assertGreater(self.mouse_events[0][1], 30 * pen.Trackpad.GAIN)

    def test_slow_touch_is_not_a_tap(self):
        self.at(0.00, [(1, 100, 100, True)])
        self.at(0.50, [(1, 100, 100, False)])
        self.assertEqual(self.mouse_events, [])
        self.assertFalse(self.pad._needs_ticks())

    def test_jitter_in_place_is_still_a_tap(self):
        self.at(0.00, [(1, 100, 100, True)])
        for i in range(1, 12):                     # 11 reports wobbling 3 px around the landing point
            self.at(0.015 * i, [(1, 100 + (3 if i % 2 else -3), 100, True)])
        self.at(0.20, [(1, 100, 100, False)])
        self.assertIn(M_LDOWN, self.mouse_flags())

    # -- taps: the press is held open for a second touch ---------------------

    def test_tap_presses_and_releases_when_the_window_passes(self):
        self.tap()
        self.assertEqual(self.mouse_flags(), [M_LDOWN])           # no click completed yet
        self.assertTrue(self.pad._needs_ticks())
        self.tick(0.30)
        self.assertEqual(self.mouse_flags(), [M_LDOWN])
        self.tick(0.10 + pen.Trackpad.DRAG_WINDOW + 0.01)
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])
        self.assertFalse(self.pad._needs_ticks())

    def test_tap_then_touch_and_move_is_one_continuous_press(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])       # second touch: the same press continues
        self.at(0.22, [(2, 104, 100, True)])       # still within tap distance: cursor kept still
        self.assertEqual(self.mouse_flags(), [M_LDOWN])
        self.at(0.25, [(2, 115, 100, True)])       # left the tap radius: dragging
        self.at(0.30, [(2, 125, 100, True)])
        self.tick(0.50)                            # the old tap deadline must not release the button
        self.at(0.60, [(2, 125, 100, False)])
        # One press, movement, one release: nothing is clicked before the drag.
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_MOVE, M_MOVE, M_LUP])

    def test_quick_double_tap_is_a_double_click(self):
        self.tap()
        self.at(0.20, [(2, 101, 100, True)])
        self.at(0.30, [(2, 101, 100, False)])      # lifted quickly without moving: second click
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP, M_LDOWN])
        self.tick(0.30 + pen.Trackpad.DRAG_WINDOW + 0.01)
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP, M_LDOWN, M_LUP])

    def test_double_tap_then_drag_selects_from_the_second_press(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])
        self.at(0.30, [(2, 100, 100, False)])      # double-click, second press held open
        self.at(0.40, [(3, 100, 100, True)])
        self.at(0.45, [(3, 140, 100, True)])
        self.at(0.80, [(3, 140, 100, False)])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP, M_LDOWN, M_MOVE, M_LUP])

    def test_tap_and_hold_keeps_the_button_down_without_reports(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])
        self.assertTrue(self.pad._needs_ticks())
        self.tick(0.50)                            # finger perfectly still, no touch reports
        self.assertEqual(self.pad._gesture['kind'], 'drag')
        self.tick(2.00)
        self.assertEqual(self.mouse_flags(), [M_LDOWN])
        self.at(2.50, [(2, 100, 100, False)])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])

    def test_touch_after_the_window_is_a_plain_move(self):
        self.tap()
        self.at(0.60, [(2, 100, 100, True)])       # the timer has not run, but the window is over
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])
        self.at(0.62, [(2, 120, 100, True)])
        self.at(0.70, [(2, 120, 100, False)])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP, M_MOVE])

    def test_two_fingers_after_a_tap_finish_the_click_first(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True), (3, 140, 100, True)])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])

    def test_second_finger_during_held_tap_finishes_the_click(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])
        self.at(0.22, [(2, 100, 100, True), (3, 140, 100, True)])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])
        self.assertEqual(self.pad._gesture['kind'], 'two')

    # -- two fingers ---------------------------------------------------------

    def test_two_fingers_moving_together_scroll(self):
        self.at(0.00, [(1, 100, 100, True), (2, 140, 100, True)])
        self.at(0.02, [(1, 100, 110, True), (2, 140, 110, True)])   # travel 10: undecided
        self.at(0.04, [(1, 100, 120, True), (2, 140, 120, True)])   # travel 20: scroll
        self.at(0.06, [(1, 100, 130, True), (2, 140, 130, True)])
        self.at(0.50, [(1, 100, 130, False), (2, 140, 130, False)])
        self.assertEqual(self.mouse_events, [
            ('mouse', 0, 0, M_WHEEL, 60), ('mouse', 0, 0, M_WHEEL, 60),   # natural: fingers down -> wheel up
        ])

    def test_horizontal_scroll(self):
        self.at(0.00, [(1, 100, 100, True), (2, 100, 140, True)])
        self.at(0.02, [(1, 120, 100, True), (2, 120, 140, True)])
        self.at(0.50, [(1, 120, 100, False), (2, 120, 140, False)])
        self.assertEqual(self.mouse_events, [('mouse', 0, 0, M_HWHEEL, -120)])

    def test_horizontal_scroll_with_one_finger_leading_is_not_a_pinch(self):
        # Fingers side by side; the left one starts moving three reports before
        # the right one.  The gap between them changes, but they move the same way.
        self.at(0.00, [(1, 500, 500, True), (2, 700, 500, True)])
        for i in range(1, 15):
            a, b = 5 * i, 5 * max(0, i - 3)
            self.at(0.012 * i, [(1, 500 + a, 500, True), (2, 700 + b, 500, True)])
        self.assertEqual(self.pad._gesture['kind'], 'scroll')
        self.assertTrue(self.mouse_events)
        self.assertEqual({e[3] for e in self.mouse_events if e[0] == 'mouse'}, {M_HWHEEL})
        self.assertFalse([e for e in self.mouse_events if e[0] == 'key'])

    def test_vertical_scroll_ignores_sideways_wobble(self):
        self.at(0.00, [(1, 500, 500, True), (2, 700, 500, True)])
        for i in range(1, 15):
            wobble = 3 if i % 2 else -3
            self.at(0.012 * i, [(1, 500 + wobble, 500 + 10 * i, True), (2, 700 + wobble, 500 + 10 * i, True)])
        self.assertEqual({e[3] for e in self.mouse_events}, {M_WHEEL})

    def test_diagonal_scroll_moves_both_axes(self):
        self.at(0.00, [(1, 500, 500, True), (2, 700, 500, True)])
        for i in range(1, 10):
            self.at(0.012 * i, [(1, 500 + 8 * i, 500 + 8 * i, True), (2, 700 + 8 * i, 500 + 8 * i, True)])
        self.assertEqual({e[3] for e in self.mouse_events}, {M_WHEEL, M_HWHEEL})

    def test_pinch_zooms_with_ctrl_wheel(self):
        self.at(0.00, [(1, 100, 100, True), (2, 140, 100, True)])
        self.at(0.02, [(1, 90, 100, True), (2, 150, 100, True)])    # 10 px each: undecided
        self.at(0.04, [(1, 80, 100, True), (2, 160, 100, True)])    # moving apart: pinch, gap +20
        self.at(0.06, [(1, 85, 100, True), (2, 155, 100, True)])    # gap -10: zoom out
        self.at(0.50, [(1, 85, 100, False), (2, 155, 100, False)])
        self.assertEqual(self.mouse_events, [
            CTRL_DOWN,
            ('mouse', 0, 0, M_WHEEL, 40), ('mouse', 0, 0, M_WHEEL, -20),
            CTRL_UP,
        ])

    def test_pinch_with_one_finger_resting(self):
        self.at(0.00, [(1, 500, 500, True), (2, 700, 500, True)])
        for i in range(1, 8):
            self.at(0.012 * i, [(1, 500, 500, True), (2, 700 + 6 * i, 500, True)])
        self.assertEqual(self.pad._gesture['kind'], 'pinch')
        self.assertEqual(self.mouse_events[0], CTRL_DOWN)

    def test_two_finger_tap_right_clicks(self):
        self.at(0.00, [(1, 100, 100, True), (2, 140, 100, True)])
        self.at(0.10, [(1, 100, 100, False), (2, 140, 100, False)])
        self.assertEqual(self.mouse_flags(), [M_RDOWN, M_RUP])

    def test_second_finger_ends_move_and_scrolls(self):
        self.at(0.00, [(1, 100, 100, True)])
        self.at(0.02, [(1, 110, 100, True)])
        self.at(0.04, [(1, 110, 100, True), (2, 150, 100, True)])   # second finger: re-reference
        self.at(0.06, [(1, 110, 120, True), (2, 150, 120, True)])   # both travelled 20: scroll
        self.at(0.50, [(1, 110, 120, False), (2, 150, 120, False)])
        self.assertEqual(self.mouse_events, [('mouse', 7, 0, M_MOVE, 0), ('mouse', 0, 0, M_WHEEL, 120)])

    def test_lifting_one_finger_mid_scroll_freezes(self):
        self.at(0.00, [(1, 100, 100, True), (2, 140, 100, True)])
        self.at(0.02, [(1, 100, 120, True), (2, 140, 120, True)])
        self.at(0.04, [(1, 100, 120, False), (2, 140, 120, True)])
        self.at(0.06, [(2, 140, 160, True)])                        # remaining finger moves: ignored
        self.at(0.50, [(2, 140, 160, False)])
        self.assertEqual(self.mouse_events, [('mouse', 0, 0, M_WHEEL, 120)])

    # -- cancellation (palm, pen arriving) -----------------------------------

    def test_cancelled_touch_never_clicks(self):
        self.at(0.00, [(1, 100, 100, True)])
        self.at(0.05, [], cancelled=[1])           # palm detected, or pen arrived
        self.assertEqual(self.mouse_events, [])
        self.assertFalse(self.pad._needs_ticks())
        self.tap(t=0.20, pid=2)                    # a genuine tap right after
        self.tick(0.30 + pen.Trackpad.DRAG_WINDOW + 0.01)
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])

    def test_cancelled_drag_releases_the_button(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])
        self.at(0.25, [(2, 130, 100, True)])       # dragging
        self.at(0.30, [], cancelled=[2])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_MOVE, M_LUP])
        self.assertFalse(self.pad._needs_ticks())

    def test_cancelled_second_touch_releases_without_a_double_click(self):
        self.tap()
        self.at(0.20, [(2, 100, 100, True)])
        self.at(0.22, [], cancelled=[2])
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])
        self.assertFalse(self.pad._needs_ticks())

    def test_palm_in_touch_loop_does_not_click_trackpad(self):
        pad = pen.Trackpad(pen.MouseInjector(), timer=False)
        packets = [
            ev(EV_ABS, ABS_MT_TRACKING_ID, 1), ev(EV_ABS, ABS_MT_POSITION_X, 900), ev(EV_ABS, ABS_MT_POSITION_Y, 1100),
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 17), ev(EV_SYN, SYN_REPORT, 0),      # looks like a finger at first
            ev(EV_ABS, ABS_MT_TOUCH_MAJOR, 52), ev(EV_ABS, ABS_MT_TOUCH_MINOR, 70), ev(EV_ABS, ABS_MT_PRESSURE, 194),
            ev(EV_SYN, SYN_REPORT, 0),
            ev(EV_ABS, ABS_MT_TRACKING_ID, -1), ev(EV_SYN, SYN_REPORT, 0),
        ]
        pen._touch_loop(FakeStream(packets), pad, lambda x, y: (x, y), lambda: False)
        self.assertEqual(self.mouse_events, [])

    # -- edge motion ---------------------------------------------------------

    def test_edge_motion_while_dragging(self):
        self.with_edges()
        self.tap(x=500, y=500)
        self.at(0.20, [(1, 500, 500, True)])
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))
        self.at(0.25, [(1, 1900, 500, True)])      # finger reaches the right border: dragging there
        self.assertEqual(self.pad._edge_vec, (1.0, 0.0))
        self.mouse_events.clear()
        self.pad.edge_tick(0.1)                    # 0.1 s at 500 px/s
        self.pad.edge_tick(0.1)
        self.assertEqual(self.mouse_events, [('mouse', 50, 0, M_MOVE, 0), ('mouse', 50, 0, M_MOVE, 0)])
        self.at(0.50, [(1, 1900, 1420, True)])     # bottom-right corner: diagonal
        vx, vy = self.pad._edge_vec
        self.assertAlmostEqual(vx, 0.7071, places=3); self.assertAlmostEqual(vy, 0.7071, places=3)
        self.at(0.60, [(1, 1900, 1420, False)])    # lift: edge motion stops, button released
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))
        self.assertEqual(self.mouse_flags()[-1], M_LUP)
        self.mouse_events.clear()
        self.pad.edge_tick(0.1)
        self.assertEqual(self.mouse_events, [])

    def test_edge_band_is_about_13_mm_wide(self):
        self.with_edges()
        zone = pen.Trackpad.EDGE_ZONE
        self.assertGreaterEqual(zone, 100)         # a plane px is about 0.11 mm
        w, h = self.BOUNDS
        self.tap(x=500, y=500)
        self.at(0.20, [(1, 500, 500, True)])
        self.at(0.25, [(1, w - zone + 5, 500, True)])
        self.assertEqual(self.pad._edge_vec, (1.0, 0.0))
        self.at(0.30, [(1, w - zone - 5, 500, True)])
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))
        self.at(0.35, [(1, 500, zone - 5, True)])
        self.assertEqual(self.pad._edge_vec, (0.0, -1.0))

    def test_no_edge_motion_when_just_moving(self):
        self.with_edges()
        self.at(0.00, [(1, 500, 500, True)])
        self.at(0.05, [(1, 1900, 500, True)])
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))

    def test_finger_held_at_the_border_starts_edge_motion_by_timer(self):
        self.with_edges()
        self.tap(x=10, y=500)
        self.at(0.20, [(1, 10, 500, True)])        # second touch at the left border, perfectly still
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))
        self.tick(0.50)                            # held past the tap time: a drag
        self.assertEqual(self.pad._edge_vec, (-1.0, 0.0))
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_MOVE])     # the tick already moved the cursor
        self.at(0.55, [], cancelled=[1])
        self.assertEqual(self.pad._edge_vec, (0.0, 0.0))
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_MOVE, M_LUP])

    # -- shutdown ------------------------------------------------------------

    def test_release_ends_held_tap_drag_and_pinch(self):
        self.tap()
        self.pad.release()                         # a tap's press still held open
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_LUP])
        self.assertFalse(self.pad._needs_ticks())

        self.mouse_events.clear()
        self.tap(t=1.00)
        self.at(1.20, [(1, 100, 100, True)])
        self.at(1.25, [(1, 140, 100, True)])       # dragging
        self.pad.release()
        self.assertEqual(self.mouse_flags(), [M_LDOWN, M_MOVE, M_LUP])

        self.at(2.00, [(1, 100, 100, True), (2, 140, 100, True)])
        self.at(2.02, [(1, 80, 100, True), (2, 160, 100, True)])
        self.pad.release()
        self.assertEqual(self.mouse_flags()[-1], CTRL_UP)


class PenLoopModifiers(MockInjection):
    def run_loop(self, packets, mods, stream=None):
        p = pen.PenInjector()
        selector = pen.MonitorSelector.fixed(MONITOR, 'fill', 'right', 0)
        pen._pen_loop(stream or FakeStream(packets), p, selector,
                      threshold=600, smoothing=False,
                      modifiers=mods, mouse=pen.MouseInjector())
        return p

    STROKE = [
        ev(EV_KEY, BTN_TOOL_PEN, 1), ev(EV_ABS, ABS_X, 10000), ev(EV_ABS, ABS_Y, 8000), ev(EV_SYN, SYN_REPORT, 0),
        ev(EV_KEY, BTN_TOUCH, 1), ev(EV_ABS, ABS_PRESSURE, 1000), ev(EV_SYN, SYN_REPORT, 0),
        ev(EV_KEY, BTN_TOUCH, 0), ev(EV_ABS, ABS_PRESSURE, 0), ev(EV_SYN, SYN_REPORT, 0),
        ev(EV_KEY, BTN_TOOL_PEN, 0), ev(EV_SYN, SYN_REPORT, 0),
    ]

    def test_mouse_mode_drives_mouse_and_hides_pen(self):
        mods = ModifierState(); mods.mouse = True
        self.run_loop(self.STROKE, mods)
        self.assertEqual(self.frames, [])
        self.assertEqual(self.mouse_flags(), [M_ABSMOVE, M_ABSMOVE | M_LDOWN, M_ABSMOVE | M_LUP])

    def test_eraser_modifier_inverts_pen(self):
        mods = ModifierState(); mods.eraser = True
        self.run_loop(self.STROKE, mods)
        self.assertEqual([pf for _, pf, _ in self.pen_flags()],
                         [PEN_FLAG_INVERTED, PEN_FLAG_ERASER | PEN_FLAG_INVERTED, PEN_FLAG_INVERTED, PEN_FLAG_INVERTED])
        self.assertEqual(self.mouse_events, [])

    def test_eraser_modifier_ignored_in_mouse_mode(self):
        mods = ModifierState(); mods.eraser = True; mods.mouse = True
        self.run_loop(self.STROKE, mods)
        self.assertEqual(self.frames, [])
        self.assertEqual(len(self.mouse_events), 3)

    def test_switching_to_mouse_mid_stroke_lifts_pen(self):
        mods = ModifierState()
        stream = FakeStream(self.STROKE)
        orig_read, reads = stream.read, [0]

        def read(n):
            reads[0] += 1
            if reads[0] == 8:          # just before the third report (pen lifting)
                mods.mouse = True
            return orig_read(n)

        stream.read = read
        self.run_loop(self.STROKE, mods, stream=stream)
        self.assertEqual([f for f, _, _ in self.pen_flags()], [HOVER, DOWN, POINTER_FLAG_UP])  # lift + leave
        self.assertEqual(self.mouse_flags(), [M_ABSMOVE])   # hover as mouse; the last report is out of range


MON0 = SimpleNamespace(x=0,    y=0, width=1920, height=1080)
MON1 = SimpleNamespace(x=1920, y=0, width=2560, height=1080)


class FollowCursor(MockInjection):
    """monitor_num == FOLLOW_CURSOR: the monitor under the cursor is picked when the pen comes near."""

    def setUp(self):
        super().setUp()
        self.cursor_on = MON0
        self._orig_under = pen.monitor_under_cursor
        pen.monitor_under_cursor = lambda monitors=None: self.cursor_on

    def tearDown(self):
        pen.monitor_under_cursor = self._orig_under
        super().tearDown()

    def run_loop(self, packets, stream=None):
        selector = pen.MonitorSelector.fixed(MON0, 'fill', 'right', 0)
        selector.follow = True
        pen._pen_loop(stream or FakeStream(packets), pen.PenInjector(), selector,
                      threshold=600, smoothing=False)
        return selector

    HOVER_ENTER = [ev(EV_KEY, BTN_TOOL_PEN, 1), ev(EV_ABS, ABS_X, 10000), ev(EV_ABS, ABS_Y, 8000), ev(EV_SYN, SYN_REPORT, 0)]
    HOVER_MOVE  = [ev(EV_ABS, ABS_X, 10100), ev(EV_SYN, SYN_REPORT, 0)]
    LEAVE       = [ev(EV_KEY, BTN_TOOL_PEN, 0), ev(EV_SYN, SYN_REPORT, 0)]

    def xs(self):
        return [f[0]['x'] for f in self.frames]

    def test_monitor_chosen_on_enter_and_kept_while_hovering(self):
        self.cursor_on = MON1
        packets = self.HOVER_ENTER + self.HOVER_MOVE
        stream = FakeStream(packets)
        orig_read, reads = stream.read, [0]

        def read(n):
            reads[0] += 1
            if reads[0] == 5:              # after the first report: cursor moves back to MON0
                self.cursor_on = MON0
            return orig_read(n)

        stream.read = read
        selector = self.run_loop(packets, stream=stream)
        self.assertEqual(len(self.frames), 2)
        self.assertTrue(all(x >= 1920 for x in self.xs()))     # both frames on MON1
        self.assertIs(selector.mapping.monitor, MON1)

    def test_re_enter_switches_monitor(self):
        self.cursor_on = MON1
        packets = self.HOVER_ENTER + self.LEAVE + self.HOVER_ENTER
        stream = FakeStream(packets)
        orig_read, reads = stream.read, [0]

        def read(n):
            reads[0] += 1
            if reads[0] == 7:              # while the pen is out of range the cursor moves to MON0
                self.cursor_on = MON0
            return orig_read(n)

        stream.read = read
        self.run_loop(packets, stream=stream)
        flags = [f[0]['flags'] for f in self.frames]
        self.assertEqual(flags, [HOVER, LEAVE, HOVER])
        self.assertGreaterEqual(self.xs()[0], 1920)      # first hover on MON1
        self.assertLess(self.xs()[2], 1920)              # after re-entry on MON0

    def test_fixed_selector_ignores_cursor(self):
        self.cursor_on = MON1
        selector = pen.MonitorSelector.fixed(MON0, 'fill', 'right', 0)
        pen._pen_loop(FakeStream(self.HOVER_ENTER), pen.PenInjector(), selector,
                      threshold=600, smoothing=False)
        self.assertLess(self.xs()[0], 1920)


class TouchModes(unittest.TestCase):
    def test_read_tablet_rejects_unknown_mode(self):
        with self.assertRaises(ValueError):
            pen.read_tablet({'pen': FakeStream([])}, orientation='right', monitor_num=0, region=False,
                            threshold=600, mode='fill', touch='sideways')


if __name__ == "__main__":
    unittest.main()
