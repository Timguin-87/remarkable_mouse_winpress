"""
Unit tests for the keyboard modifier logic (no hook is installed).
Run with:  python -m unittest tests.test_hotkeys
"""
import unittest

from remarkable_mouse import hotkeys
from remarkable_mouse.hotkeys import KeyListener, ModifierState

TAB, CAPS, ESC, Q, LCTRL = 0x09, 0x14, 0x1B, 0x51, 0xA2


def bindings(eraser=TAB, mouse=CAPS, eraser_mode="hold", mouse_mode="hold"):
    return {
        "eraser": {"vk": eraser, "name": "Tab", "mode": eraser_mode},
        "mouse":  {"vk": mouse, "name": "Caps Lock", "mode": mouse_mode},
    }


def listener(b=None, active=True, combo=False):
    b = b or bindings()
    lst = KeyListener(ModifierState(), lambda: b, lambda: active)
    lst.other_modifiers_down = lambda: combo
    return lst


class HoldAndToggle(unittest.TestCase):
    def test_hold_key_is_consumed_and_sets_state_while_down(self):
        lst = listener()
        self.assertTrue(lst.handle(TAB, True))
        self.assertTrue(lst.state.eraser)
        self.assertTrue(lst.handle(TAB, True))        # auto-repeat: still consumed
        self.assertTrue(lst.state.eraser)
        self.assertTrue(lst.handle(TAB, False))
        self.assertFalse(lst.state.eraser)

    def test_toggle_key_flips_on_each_press(self):
        lst = listener(bindings(mouse_mode="toggle"))
        self.assertTrue(lst.handle(CAPS, True))
        self.assertTrue(lst.handle(CAPS, False))
        self.assertTrue(lst.state.mouse)
        self.assertTrue(lst.handle(CAPS, True))
        self.assertTrue(lst.handle(CAPS, False))
        self.assertFalse(lst.state.mouse)

    def test_unbound_keys_pass_through(self):
        lst = listener()
        self.assertFalse(lst.handle(Q, True))
        self.assertFalse(lst.handle(Q, False))
        self.assertFalse(lst.state.eraser or lst.state.mouse)

    def test_inactive_listener_passes_everything(self):
        lst = listener(active=False)
        self.assertFalse(lst.handle(TAB, True))
        self.assertFalse(lst.handle(TAB, False))
        self.assertFalse(lst.state.eraser)

    def test_combination_with_ctrl_alt_win_passes_through(self):
        lst = listener(combo=True)
        self.assertFalse(lst.handle(TAB, True))      # Alt+Tab must keep working
        self.assertFalse(lst.handle(TAB, False))
        self.assertFalse(lst.state.eraser)

    def test_bound_modifier_key_ignores_combo_check(self):
        lst = listener(bindings(eraser=LCTRL), combo=True)
        self.assertTrue(lst.handle(LCTRL, True))
        self.assertTrue(lst.state.eraser)

    def test_unbound_key_set_to_none(self):
        lst = listener(bindings(eraser=None))
        self.assertFalse(lst.handle(TAB, True))

    def test_release_all_clears_state(self):
        lst = listener(bindings(mouse_mode="toggle"))
        lst.handle(TAB, True)
        lst.handle(CAPS, True); lst.handle(CAPS, False)
        self.assertTrue(lst.state.eraser and lst.state.mouse)
        lst.release_all()
        self.assertFalse(lst.state.eraser or lst.state.mouse)
        self.assertFalse(lst.handle(TAB, False))      # the old down was forgotten

    def test_bindings_are_read_live(self):
        b = bindings()
        lst = listener(b)
        b["eraser"]["vk"] = Q
        self.assertFalse(lst.handle(TAB, True))
        self.assertTrue(lst.handle(Q, True))
        self.assertTrue(lst.state.eraser)


class Recording(unittest.TestCase):
    def test_next_key_is_reported_and_consumed(self):
        lst = listener()
        got = []
        lst.start_recording(lambda vk, name: got.append((vk, name)))
        self.assertFalse(lst.handle(Q, False))         # a stray key-up is not a recording
        self.assertTrue(lst.handle(CAPS, True))
        self.assertEqual(got, [(CAPS, "Caps Lock")])
        self.assertFalse(lst.recording)
        self.assertTrue(lst.handle(CAPS, False))       # its release is swallowed too
        self.assertFalse(lst.state.mouse)              # and did not act as a modifier
        self.assertFalse(lst.handle(Q, True))          # normal operation resumes

    def test_escape_cancels(self):
        lst = listener()
        got = []
        lst.start_recording(lambda vk, name: got.append((vk, name)))
        self.assertTrue(lst.handle(ESC, True))
        self.assertEqual(got, [(None, None)])

    def test_cancel_recording(self):
        lst = listener()
        lst.start_recording(lambda vk, name: None)
        lst.cancel_recording()
        self.assertFalse(lst.recording)
        self.assertTrue(lst.handle(TAB, True))         # bound key works normally again
        self.assertTrue(lst.state.eraser)


class KeyNames(unittest.TestCase):
    def test_parse_names(self):
        self.assertEqual(hotkeys.parse_key("Caps Lock"), (0x14, "Caps Lock"))
        self.assertEqual(hotkeys.parse_key("capslock")[0], 0x14)
        self.assertEqual(hotkeys.parse_key("tab")[0], 0x09)
        self.assertEqual(hotkeys.parse_key("F8"), (0x77, "F8"))
        self.assertEqual(hotkeys.parse_key("q"), (0x51, "Q"))
        self.assertEqual(hotkeys.parse_key("0x14")[0], 0x14)
        self.assertEqual(hotkeys.parse_key("right ctrl")[0], 0xA3)

    def test_parse_rejects_unknown(self):
        with self.assertRaises(ValueError):
            hotkeys.parse_key("no such key")
        with self.assertRaises(ValueError):
            hotkeys.parse_key("0x0")
        self.assertEqual(hotkeys.parse_key("0"), (0x30, "0"))   # the digit key, not "nothing"

    def test_key_name_falls_back_to_windows_names(self):
        self.assertEqual(hotkeys.key_name(0x14), "Caps Lock")
        self.assertIsInstance(hotkeys.key_name(0xE2), str)   # OEM key: whatever Windows calls it


class Normalize(unittest.TestCase):
    def test_defaults_when_missing_or_invalid(self):
        self.assertEqual(hotkeys.normalize_bindings(None), hotkeys.default_bindings())
        self.assertEqual(hotkeys.normalize_bindings({"eraser": "bad"}), hotkeys.default_bindings())

    def test_merges_partial(self):
        b = hotkeys.normalize_bindings({"mouse": {"vk": None, "mode": "toggle"}, "eraser": {"vk": 0x77}})
        self.assertEqual(b["mouse"], {"vk": None, "name": "", "mode": "toggle"})
        self.assertEqual(b["eraser"], {"vk": 0x77, "name": "F8", "mode": "hold"})

    def test_rejects_bad_mode_and_vk(self):
        b = hotkeys.normalize_bindings({"eraser": {"vk": 999, "mode": "sometimes"}})
        self.assertEqual(b["eraser"], hotkeys.default_bindings()["eraser"])


if __name__ == "__main__":
    unittest.main()
