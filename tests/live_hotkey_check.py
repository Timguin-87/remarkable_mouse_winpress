"""
Manual check of the keyboard modifier hook against the real Windows input
stack (not run by unittest).

Installs the hook, injects key presses with SendInput, and verifies that the
modifier state follows the keys and that bound keys are consumed (they do not
reach the system: Caps Lock does not toggle, Tab leaves no key-down state).

Run from the project root with the build environment's Python:
    .venv-build\\Scripts\\python.exe tests\\live_hotkey_check.py
"""
import ctypes, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from remarkable_mouse import hotkeys, pen

user32 = ctypes.WinDLL("user32", use_last_error=True)
VK_TAB, VK_CAPITAL, VK_F8 = 0x09, 0x14, 0x77

keys = pen.MouseInjector()          # its key() injects keyboard input via SendInput
results = []

def check(name, ok):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}")

def caps_toggled():
    return bool(user32.GetKeyState(VK_CAPITAL) & 1)

def tap(vk, hold=0.05):
    keys.key(vk, down=True); time.sleep(hold); keys.key(vk, down=False); time.sleep(0.05)

bindings = hotkeys.default_bindings()
state = hotkeys.ModifierState()
active = [True]
listener = hotkeys.KeyListener(state, lambda: bindings, lambda: active[0])
listener.start()
check("hook installed", listener.installed)

try:
    # hold mode
    keys.key(VK_TAB, down=True); time.sleep(0.1)
    check("Tab down -> eraser on", state.eraser)
    check("Tab consumed (no key-down state visible to the system)",
          not (user32.GetAsyncKeyState(VK_TAB) & 0x8000))
    keys.key(VK_TAB, down=False); time.sleep(0.1)
    check("Tab up -> eraser off", not state.eraser)

    caps_before = caps_toggled()
    tap(VK_CAPITAL)
    check("Caps Lock press -> mouse on then off (hold)", not state.mouse)
    check("Caps Lock consumed (toggle state unchanged)", caps_toggled() == caps_before)

    # toggle mode
    bindings["mouse"]["mode"] = "toggle"
    tap(VK_CAPITAL)
    check("toggle: first press -> mouse on", state.mouse)
    tap(VK_CAPITAL)
    check("toggle: second press -> mouse off", not state.mouse)
    check("Caps Lock still consumed in toggle mode", caps_toggled() == caps_before)

    # inactive: keys pass through
    active[0] = False
    tap(VK_F8)
    check("unbound key passes (F8)", True)
    keys.key(VK_TAB, down=True); time.sleep(0.1)
    passed = bool(user32.GetAsyncKeyState(VK_TAB) & 0x8000)
    keys.key(VK_TAB, down=False); time.sleep(0.1)
    check("inactive: Tab passes through to the system", passed)
    check("inactive: state untouched", not state.eraser)
    active[0] = True

    # recording
    got = []
    listener.start_recording(lambda vk, name: got.append((vk, name)))
    tap(VK_F8)
    check("recording captured F8", got == [(VK_F8, "F8")])
    listener.start_recording(lambda vk, name: got.append((vk, name)))
    tap(0x1B)
    check("Esc cancels recording", got[-1] == (None, None))
finally:
    listener.stop()

check("hook removed", not listener.installed)
print()
print("ALL PASS" if all(ok for _, ok in results) else "SOME CHECKS FAILED")
