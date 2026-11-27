# remarkable_mouse with pressure and tilt for Windows

While using the excellent remarkable mouse from Evidlo I needed to have pressure sensitivity for Windows. I don't really know how to code but following the logic an through online searches came to a solution. It is probably not pretty, but it works and it also enables tilt in Windows by creating a virtual pen injection. Use the --pen flag to load this mode. Would be great of someone would take this, implement it correctly and create a tray tool out of it with some options (switch windows during usage for instance).

You can download a zip of this repo and install with 'pip install path-to-zip'.

## Pen and touch on Windows

The tray app (and `remouse --pen`) replays the tablet as a real Windows pen:
pressure, tilt, hover, and the eraser end of a Marker Plus. Pen-down follows the
tablet's own contact switch, so light strokes register and strokes start where
the tip lands. The `--threshold` value is only used as a fallback for streams
without contact events.

**Touch input** in the tray menu (or `--touch` / `--trackpad` with `--pen`) decides
what the finger touch panel does:

- **Touch**: fingers become Windows touch contacts, like a Wacom tablet with touch.
  Windows and the apps handle pinch, pan, rotate and selection natively, so apps
  that treat pen input as ink (Whiteboard, OneNote) can be panned with a finger.
  Finger positions are absolute: a finger lands where the pen would.
- **Trackpad**: fingers move the cursor relatively, like a laptop touchpad.
  - *Taps* work the way Windows' own precision touchpads do ("tap twice and drag").
    A tap presses the button and holds it open for 225 ms (the time measured on a
    ThinkPad X9's touchpad with `tests/live_touchpad_probe.py`). If nothing
    follows, it is released, and that is the click. If you touch again in that time
    the same press continues: moving that finger drags, with nothing clicked first
    (so Start menu folders and files can be dragged), and lifting it quickly makes a
    double-click. The short delay on a plain click is the price, as on a laptop.
  - *Edge motion*: while dragging, a finger within about 13 mm of the panel's border
    keeps the cursor moving in that direction, so a drag can go further than the panel.
  - *Two fingers* moving together scroll, vertically or horizontally (the content
    follows the fingers, and a scroll along one axis stays on that axis); moving
    against each other they zoom (sent as Ctrl+wheel, which is what Windows sends
    for touchpad pinch); a two-finger tap right-clicks.
  - Windows has no way to feed its own precision-touchpad engine without a kernel
    driver, so these gestures are recognised by remouse itself. The trackpad uses
    the whole panel at one uniform scale (a circle on the panel is a circle on
    screen) and follows the orientation setting; the monitor mapping mode and
    padding do not apply to it.
- **Off**.

In both modes touch is ignored while the pen is near the surface and briefly after
it leaves (a quarter second in touch mode, where Windows itself cancels earlier
contacts; a tenth of a second in trackpad mode), and contacts the size of a palm
(the panel reports the contact size) are rejected outright, so a resting hand
neither moves nor clicks.

The **Monitor** menu has a *Follow the mouse cursor* entry (`--follow-cursor` on the
command line): the pen maps to whichever monitor the cursor is on, decided each time
the pen comes near the tablet. Lift the pen, move the cursor to another monitor with
the trackpad, bring the pen back and it draws there. Touch follows the same choice.

**Modifier keys** (tray menu, or `--eraser-key` / `--mouse-key` / `--key-mode`)
turn the pen into something else while a key is held, or after a press when set
to toggle:

- **Eraser** (default **Tab**): the tip acts as the eraser end, so apps switch to
  erasing by themselves.
- **Mouse** (default **Caps Lock**): the pen drives the normal mouse pointer with a
  left click on contact, so apps honour whatever tool you selected (for example
  Select or Pan in Whiteboard). The eraser key does nothing in mouse mode.

Use *Record key...* to pick any key. While the tablet is connected a bound key is
reserved for remouse and does not reach other programs (Caps Lock will not toggle
capitals); combinations with Ctrl, Alt or Win still pass through, and when not
connected every key behaves normally.

`tests/test_pen.py` and `tests/test_hotkeys.py` cover the pointer, trackpad and key
logic without a tablet; `tests/live_pointer_check.py` and `tests/live_hotkey_check.py`
inject into the real Windows input stack to show what it delivers. `tests/live_touchpad_probe.py`
records how the laptop's own touchpad times taps and drags, for tuning the trackpad
mode to match it.

## Elevated windows (Task Manager, Device Manager, ...)

Windows does not let a normal program send input to a window that runs as
administrator, so the pen stops working while such a window is in front.
Use *Run as administrator...* in the tray menu (one UAC prompt), or run
`Autostart_elevated.bat` once: it registers a scheduled task that starts
`remouse-tray.exe` with administrator rights at logon without any prompt, and the
tray item then uses that task too. `Autostart_elevated.bat remove` undoes it.

## Building the Windows tray exe

Run `Build_exe.bat`. It creates a private virtual environment (`.venv-build`),
installs the packages listed in `requirements-build.txt`, generates the icon and
runs PyInstaller. The result is `dist
emouse-tray.exe`: a single file that
bundles Python and every dependency, so it runs on a Windows 10/11 PC that has
no Python installed.

# remarkable_mouse

Use your reMarkable as a graphics tablet.

Special thanks to [canselcik](https://github.com/canselcik/libremarkable) and [LinusCDE](https://github.com/LinusCDE/rmWacomToMouse) for inspiration.

<img src="photo.gif" width=800>

# Quick Start

On the host machine with the tablet plugged in via USB:

``` bash
pip install remarkable-mouse
remouse
```

By default, `10.11.99.1` is used as the address.  Find your password in the reMarkable's [settings menu](https://remarkablewiki.com/tech/ssh).  If you are on Linux using X11, you can use the `--evdev` option for pressure support.

To use the `--region` flag, you may need to install the `python3-tk` or `python3-tkinter` package with your package manager.

# Examples

specify monitor, orientation, password

``` bash
remouse --orientation right --mode fit --monitor 1 --password foobar
```

passwordless login

``` bash
ssh-keygen -m PEM -t rsa -f ~/.ssh/remarkable -N ''
ssh-copy-id -i ~/.ssh/remarkable.pub root@10.11.99.1
remouse
```

running with pressure sensitivity (Linux only)

``` bash
sudo --preserve-env=USER,PATH env remouse --evdev
```

# Usage

```
usage: remouse [-h] [--debug] [--key PATH] [--password PASSWORD] [--address ADDRESS] [--mode {fit,fill,stretch}] [--orientation {top,left,right,bottom}] [--monitor NUM] [--region] [--threshold THRESH]
               [--evdev]

use reMarkable tablet as a mouse input

optional arguments:
  -h, --help            show this help message and exit
  --debug               enable debug messages
  --key PATH            ssh private key
  --password PASSWORD   ssh password
  --address ADDRESS     device address
  --mode {fit,fill,stretch}
                        Scale setting. Fit (default): take up the entire tablet, but not necessarily the entire monitor. Fill: take up the entire monitor, but not necessarily the entire tablet. Stretch:
                        take up both the entire tablet and monitor, but don't maintain aspect ratio.
  --orientation {top,left,right,bottom}
                        position of tablet buttons
  --monitor NUM         monitor to output to
  --region              Use a GUI to position the output area. Overrides --monitor
  --threshold THRESH    stylus pressure threshold (default 600)
  --evdev               use evdev to support pen pressure (requires root, Linux only)
  --pen                 use pen injection to support pen pressure (Windows only)
```

