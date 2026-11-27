# remarkable_mouse for Windows: pen, touch and trackpad

Use a reMarkable tablet as a pen tablet for a Windows PC. Windows sees the pen as
a real pen, with pressure, tilt, hover and eraser. The tablet's touch surface
works as a touchscreen or as a trackpad. Everything is set from a tray icon.

<img src="photo.gif" width=800>

This project builds on [remarkable_mouse](https://github.com/evidlo/remarkable_mouse)
by Evan Widloski and on the *remarkable_mouse_winpress* fork, which first added
pen injection for Windows. The original command line tool is still included,
with its mouse mode for any platform and its pressure mode for Linux. See
[Command line](#command-line).

## What it does

- **Pen**: pressure, tilt, hover and the eraser end, delivered to Windows as pen input.
- **Touch input**: fingers act as a touchscreen (pan, zoom, select) or as a laptop-style trackpad.
- **Palm rejection**: touch is ignored while the pen is near, and palm-sized contacts are rejected.
- **Modifier keys**: hold a key to turn the pen into an eraser, or into a plain mouse.
- **Monitors**: map the tablet to one monitor, to all monitors, or to the monitor the mouse cursor is on.
- **Tray app**: one profile per tablet, all settings in a menu, connects by itself at start.
- **Single exe**: runs on a PC that has no Python installed.

## Requirements

- Windows 10 version 1809 or newer, or Windows 11. The pen, touch and tray features are Windows only.
- A reMarkable tablet reachable over SSH. With a USB cable the tablet is at `10.11.99.1`.
- The tablet's root password, found in the reMarkable's
  [settings menu](https://remarkablewiki.com/tech/ssh), or an SSH key.

Developed and tested with a reMarkable 2 over USB on Windows 11. See [Known limits](#known-limits).

## Quick start

### With the exe

1. Build `dist\remouse-tray.exe` with `Build_exe.bat` (see [Building the exe](#building-the-exe)),
   or copy the exe from a PC where it was built. It needs nothing else installed.
2. Connect the tablet with USB and start the exe. A pen icon appears in the notification area.
3. Click the icon, choose **Profiles > Add Profile…** and enter a name, the address
   (`10.11.99.1` for USB) and the root password.
4. Choose **Connect**. The icon shows a green dot while the tablet is connected.

From then on the app connects by itself when it starts.

### From source

Run this in the project folder:

```
pip install .
remouse-tray
```

`remouse-tray` starts the tray app. `remouse --pen` gives the same pen input from
the command line.

Note that `pip install remarkable-mouse` installs the original project from PyPI,
which has none of the Windows features described here.

## The tray app

Click the icon, left or right, to open the menu.

| Menu item | What it does |
|---|---|
| Connect / Disconnect | Starts or stops the connection to the tablet of the active profile. |
| Profiles | Add, edit, remove and switch profiles. A profile holds a tablet's address, its root password or SSH key path, and the settings below. |
| Monitor | One monitor, *All monitors*, or *Follow the mouse cursor*. See [Monitors](#monitors). |
| Mode | How the tablet's shape is fitted to the monitor. *Fill* (default) uses the whole monitor, *Fit* uses the whole tablet, *Stretch* uses both and distorts. |
| Orientation | The side the tablet's charging port points to: top, bottom, left or right. |
| Border padding | Makes a band along the tablet's edge map onto the edge of the screen, so edges and corners are easy to reach. Given in screen pixels. |
| Reduce jitter | Smooths the pen position, at the cost of a little lag. |
| Touch input | *Off*, *Touch* or *Trackpad*. See [Touch input](#touch-input). |
| Modifier keys | The eraser key and the mouse key. See [Modifier keys](#modifier-keys). |
| Run as administrator… | Restarts the app with administrator rights. See [Windows that run as administrator](#windows-that-run-as-administrator). |

Changing a setting while connected reconnects, which takes a moment.

Profiles and settings are saved in `%APPDATA%\remouse\profiles.json`. The root
password is stored there in plain text. Use an SSH key if that is a concern.

### Signing in to the tablet

The app tries these in order:

1. the SSH key path in the profile
2. the `IdentityFile` of a host named `remarkable` in `~/.ssh/config`
3. the password in the profile
4. the key `~/.ssh/remarkable`
5. keys held by a running SSH agent
6. a password prompt

To create a key and install it on the tablet (on Windows, run this in Git Bash,
which includes `ssh-copy-id`):

``` bash
ssh-keygen -m PEM -t rsa -f ~/.ssh/remarkable -N ''
ssh-copy-id -i ~/.ssh/remarkable.pub root@10.11.99.1
```

## Pen

Windows receives the tablet's pen as a pen, not as a mouse. Drawing programs get:

- pressure and tilt
- hover, so the cursor follows the pen before it touches the surface
- the eraser end of a Marker Plus, which programs switch to by themselves

The pen counts as down when the tablet itself reports contact, so light strokes
register and a stroke starts where the tip lands. The `--threshold` option, a
pressure level, is only a fallback for input that carries no contact reports.

Many programs treat a pen differently from a mouse. Microsoft Whiteboard, for
example, draws with a pen even when another tool is selected. To pan or select
there, use a finger ([Touch input](#touch-input)) or hold the mouse key
([Modifier keys](#modifier-keys)).

## Touch input

The **Touch input** menu, or `--touch` and `--trackpad` on the command line,
decides what the tablet's finger touch surface does.

### Touch

Fingers become Windows touch contacts, as on a pen tablet with touch. Windows and
the programs handle pinch, pan, rotate and selection themselves. A finger lands
where the pen would: positions are absolute.

### Trackpad

Fingers move the mouse cursor relatively, as on a laptop touchpad.

| Gesture | Result |
|---|---|
| One finger | Moves the cursor. |
| Tap | Left click. |
| Tap, then touch again and move or hold | Drag. The button stays down until the finger lifts. |
| Double tap | Double-click. |
| Two fingers moving together | Scroll, vertically or horizontally. The content follows the fingers. |
| Two fingers moving apart or together | Zoom. |
| Two-finger tap | Right click. |

Details worth knowing:

- **Taps** work as on a Windows laptop touchpad. A tap presses the button and
  holds it for 225 ms. If nothing follows, the button is released, and that is
  the click. If a finger touches again within that time, the same press
  continues as a drag, so nothing is clicked first. This is what makes it
  possible to drag files and Start menu folders. The price is the short delay
  on a plain click, the same as on a laptop. The 225 ms was measured on a
  laptop's own touchpad with `tests/live_touchpad_probe.py`.
- **Edge motion**: while dragging, a finger within about 13 mm of the tablet's
  border keeps the cursor moving in that direction, so a drag can go further
  than the tablet is wide.
- **Scrolling** along one axis stays on that axis. Diagonal movement scrolls both.
- **Zoom** is sent as Ctrl plus the mouse wheel, which is what Windows itself
  sends to programs for a touchpad pinch.
- The trackpad uses the whole touch surface at one scale, so a circle drawn with
  a finger is a circle on screen. It follows the Orientation setting. Mode and
  Border padding do not apply to it.
- Windows offers no way to feed its own touchpad gesture engine without a
  driver, so these gestures are recognised by this program. System gestures
  such as three-finger swipes are not available.

Speeds and timings are constants at the top of the `Trackpad` class in
`remarkable_mouse/pen.py`.

### Palm rejection

In both modes:

- Touch is ignored while the pen is near the surface, and for a moment after it
  leaves: a quarter of a second in touch mode, a tenth in trackpad mode.
- A contact as large as a palm is rejected for as long as it stays down. The
  touch surface reports the size of each contact.

A hand resting on the tablet therefore neither moves the cursor nor clicks. The
size threshold is `PALM_SIZE` near the top of `remarkable_mouse/pen.py`.

## Modifier keys

Two keys on the keyboard change what the pen does:

| Key | Default | Effect |
|---|---|---|
| Eraser | Tab | The pen tip acts as the eraser end, so programs erase instead of draw. |
| Mouse | Caps Lock | The pen drives the normal mouse pointer, with a left click on contact. Programs then use whatever tool is selected, for example Select or Pan. |

Each key works as **hold** (active while the key is down, the default) or as
**toggle** (one press on, the next press off). The eraser key has no effect while
the mouse key is active. Choose **Modifier keys > … > Record key…** and press any
key to change one.

While the tablet is connected, a chosen key is reserved for this program and
does not reach other programs. Caps Lock will not switch capitals, for instance.
Combinations with Ctrl, Alt or the Windows key still work, so Alt+Tab is not
affected. While the tablet is not connected, every key behaves as usual.

The modifier keys are the same for all profiles. On the command line they are
off unless given with `--eraser-key` and `--mouse-key`.

## Monitors

The **Monitor** menu lists each monitor, plus two special choices:

- **All monitors** maps the tablet across the whole desktop.
- **Follow the mouse cursor** maps the tablet to the monitor the cursor is on.
  The choice is made each time the pen comes near the tablet and holds until it
  leaves. To switch monitors, lift the pen, move the cursor to the other monitor
  with the trackpad or a mouse, and bring the pen back.

On the command line these are `--monitor -1` and `--follow-cursor`.

## Windows that run as administrator

Windows does not let a normal program send input to a window that runs as
administrator, such as Task Manager or Device Manager. While such a window is in
front, the pen and touch do nothing. The program has to run as administrator
itself. There are three ways:

- **Run as administrator…** in the tray menu restarts the app elevated, with one
  confirmation prompt.
- `Autostart_elevated.bat`, run once, registers a scheduled task that starts
  `remouse-tray.exe` elevated at every logon, without a prompt. The tray menu
  item then uses that task too. `Autostart_elevated.bat remove` undoes it. The
  script looks for the exe next to itself, then in `dist\`.
- In the exe's Properties, on the Compatibility tab, tick *Run this program as
  an administrator*. Windows then asks for confirmation at every start.

## Command line

`remouse` connects to the tablet and forwards its input until stopped with Ctrl+C.
It has three ways of delivering that input:

| Option | The PC receives | Platform |
|---|---|---|
| none | Mouse movement and clicks, no pressure. | Windows, macOS, Linux |
| `--pen` | A pen with pressure, tilt, hover and eraser. Required for `--touch`, `--trackpad` and the modifier key options. | Windows |
| `--evdev` | A pen with pressure, through a virtual input device. Needs root. | Linux |

Examples:

``` bash
# pen input on Windows
remouse --pen --password YOURPASSWORD

# pen plus trackpad, on whichever monitor the cursor is on
remouse --pen --trackpad --follow-cursor

# pen plus touchscreen, with modifier keys that toggle
remouse --pen --touch --eraser-key tab --mouse-key capslock --key-mode toggle

# plain mouse on the second monitor
remouse --orientation right --mode fit --monitor 1 --password YOURPASSWORD

# pressure on Linux
sudo --preserve-env=USER,PATH env remouse --evdev
```

Key names for `--eraser-key` and `--mouse-key` are names such as `tab`,
`capslock` or `f8`, a single letter or digit, or a key code such as `0x14`.

Without `--password` or `--key`, `remouse` looks for a key the same way the tray
app does and otherwise asks for the password.

On Linux, `--region` may need the `python3-tk` or `python3-tkinter` package.

```
usage: remouse [-h] [--debug] [--key PATH] [--password PASSWORD] [--address ADDRESS]
               [--mode {fit,fill,stretch}] [--orientation {top,left,right,bottom}] [--monitor NUM]
               [--region] [--threshold THRESH] [--evdev] [--pen] [--touch] [--trackpad]
               [--eraser-key KEY] [--mouse-key KEY] [--key-mode {hold,toggle}] [--follow-cursor]

use reMarkable tablet as a mouse input

options:
  -h, --help            show this help message and exit
  --debug               enable debug messages
  --key PATH            ssh private key
  --password PASSWORD   ssh password
  --address ADDRESS     device address
  --mode {fit,fill,stretch}
                        Scale setting. Fit: take up the entire tablet, but not necessarily the
                        entire monitor. Fill (default): take up the entire monitor, but not
                        necessarily the entire tablet. Stretch: take up both the entire tablet and
                        monitor, but don't maintain aspect ratio.
  --orientation {top,left,right,bottom}
                        position of tablet buttons
  --monitor NUM         monitor to output to (default 0; -1 for all monitors combined)
  --region              Use a GUI to position the output area. Overrides --monitor
  --threshold THRESH    stylus pressure threshold (default 600)
  --evdev               use evdev to support pen pressure (requires root, Linux only)
  --pen                 inject a Windows pen with pressure, tilt, hover and eraser (Windows only)
  --touch               with --pen: also forward finger touches as Windows touch input
  --trackpad            with --pen: use finger touches as a trackpad (relative cursor, tap to
                        click, two-finger scroll and pinch)
  --eraser-key KEY      with --pen: key that turns the pen into an eraser (e.g. tab, f8, capslock)
  --mouse-key KEY       with --pen: key that turns the pen into a mouse
  --key-mode {hold,toggle}
                        how the modifier keys work (default hold)
  --follow-cursor       map to the monitor under the mouse cursor, chosen each time the pen comes
                        near (overrides --monitor)
```

## Building the exe

Building needs Python 3 on the PATH. Then run `Build_exe.bat`. It:

1. creates a private virtual environment in `.venv-build`
2. installs the packages listed in `requirements-build.txt`
3. generates the icon
4. runs PyInstaller with `remouse-tray.spec`

The result is `dist\remouse-tray.exe`, a single file that contains Python and
every dependency. It runs on a Windows 10 or 11 PC with nothing else installed.

- Exit the tray app before building. Windows cannot overwrite an exe that is
  running, and the build then fails with a permission error.
- The exe is not signed, so Windows SmartScreen may show a warning the first
  time it runs on another PC.

## Tests and diagnostic tools

The unit tests run without a tablet and without sending any real input:

```
.venv-build\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

`.venv-build` is the environment `Build_exe.bat` creates. Any Python with the
project's dependencies works as well.

The `tests` folder also holds tools that are run by hand:

| Tool | Needs | What it shows |
|---|---|---|
| `live_pointer_check.py` | Windows | Injects pen and touch into a test window and prints what Windows delivers. |
| `live_hotkey_check.py` | Windows | Installs the modifier key hook, sends key presses and checks they are handled. |
| `live_rate_check.py` | tablet | How often and how evenly pen and finger reports arrive from the tablet. |
| `live_touch_dump.py` | tablet | Position, size and pressure of every finger contact. Used to set the palm threshold. |
| `live_touchpad_probe.py` | a laptop touchpad | How the laptop's own touchpad turns taps into button presses. Used to match its timing. |

The first two send real pen, mouse or key input for a few seconds. Run them when
nothing important has the focus.

## How it works

- The program signs in to the tablet over SSH as root and reads the tablet's raw
  pen and touch input.
- Pen and touch are passed to Windows through its pointer injection interface
  (`InjectSyntheticPointerInput`), which is why Windows 10 version 1809 is the minimum.
- The mouse key and the trackpad use ordinary mouse input (`SendInput`).
- The modifier keys are read with a keyboard hook that only holds back the two
  chosen keys, and only while the tablet is connected.
- On its connection to the tablet, the program asks Windows to acknowledge every
  network packet at once. Without that, finger input arrives in bursts and the
  trackpad feels jerky.

## Known limits

- Tested with a reMarkable 2 over USB on Windows 11. The touch layout for the
  reMarkable 1 comes from the [libremarkable](https://github.com/canselcik/libremarkable)
  project's device data and has not been tried on a device. Other models have
  not been tried.
- The tablet's identity is not checked when connecting: any host key is accepted.
- The root password in a profile is stored in plain text.
- Trackpad mode cannot produce Windows' own multi-finger system gestures.
- `CHANGELOG.md` covers the original project only.

## Credits and licence

- [remarkable_mouse](https://github.com/evidlo/remarkable_mouse) by Evan Widloski,
  the project this is based on.
- The *remarkable_mouse_winpress* fork, for the first Windows pen injection.
- [canselcik](https://github.com/canselcik/libremarkable) and
  [LinusCDE](https://github.com/LinusCDE/rmWacomToMouse), thanked by the original
  project for inspiration.

Licensed under the GNU General Public License version 3. See `LICENSE`.
