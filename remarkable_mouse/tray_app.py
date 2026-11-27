"""
Tray icon application for reMarkable Mouse (Windows).
Runs without a console window; all settings are accessible from the tray menu.

Profiles are persisted to %APPDATA%\\remouse\\profiles.json.
Each profile stores its own address, password and all display settings so
switching profiles or changing settings never re-prompts for credentials.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError as _exc:
    import tkinter.messagebox as _mb
    if getattr(sys, "frozen", False):
        _hint = "This exe was built without them.\nRebuild with Build_exe.bat."
    else:
        _hint = "Install with:\n  pip install pystray Pillow"
    _mb.showerror(
        "Missing dependencies",
        f"pystray and Pillow are required.\n\nError: {_exc}\n\n{_hint}",
    )
    sys.exit(1)

import paramiko
import paramiko.agent
import paramiko.config
from screeninfo import get_monitors

from remarkable_mouse.hotkeys import (
    KINDS, KeyListener, ModifierState, default_bindings, normalize_bindings,
)
from remarkable_mouse.ssh_stream import tune_connection
from remarkable_mouse.common import ALL_MONITORS, FOLLOW_CURSOR

log = logging.getLogger("remouse")

_CONFIG_DIR  = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "remouse")
_CONFIG_FILE = os.path.join(_CONFIG_DIR, "profiles.json")
_DEFAULT_KEY = os.path.expanduser("~/.ssh/remarkable")
_SSH_CONFIG  = os.path.expanduser("~/.ssh/config")

TOUCH_MODES = ("off", "touch", "trackpad")

# Scheduled task registered by Autostart_elevated.bat: starts the exe with
# administrator rights at logon, without a UAC prompt.
TASK_NAME = "reMarkable Mouse"


def _is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_hidden(args) -> int:
    return subprocess.run(args, capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode


def _scheduled_task_exists() -> bool:
    try:
        return _run_hidden(["schtasks", "/Query", "/TN", TASK_NAME]) == 0
    except Exception:
        return False


def _launch_elevated() -> bool:
    """
    Start a new instance with administrator rights: through the scheduled
    task when it is installed (no prompt), otherwise with a UAC prompt.
    Windows does not let a normal process send input to elevated windows
    (Task Manager, Device Manager, ...), so this is the way to reach them.
    """
    try:
        if _scheduled_task_exists() and _run_hidden(["schtasks", "/Run", "/TN", TASK_NAME]) == 0:
            return True
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, ""
    else:
        exe, params = sys.executable, f'"{os.path.abspath(sys.argv[0])}"'
    try:
        return ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1) > 32
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Profile data model
# ---------------------------------------------------------------------------

@dataclass
class Profile:
    name:        str
    address:     str       = "10.11.99.1"
    password:    str|None  = None
    key:         str|None  = None
    mode:        str       = "fill"
    orientation: str       = "right"
    monitor_num: int       = 0
    threshold:   int       = 600
    padding:     int       = 0
    smoothing:   bool      = False
    touch:       str       = "touch"      # off | touch | trackpad

    @classmethod
    def from_dict(cls, d: dict) -> Profile:
        known = cls.__dataclass_fields__
        d = {k: v for k, v in d.items() if k in known}
        if isinstance(d.get("touch"), bool):          # older profiles stored a bool
            d["touch"] = "touch" if d["touch"] else "off"
        if d.get("touch") not in TOUCH_MODES:
            d.pop("touch", None)
        return cls(**d)


class ProfileStore:
    """Loads and saves profiles from/to a JSON file."""

    def __init__(self):
        self.profiles: dict[str, Profile] = {}
        self.active:   str|None = None
        self.modifiers: dict = default_bindings()   # global, not per profile
        self._load()

    def _load(self):
        if not os.path.exists(_CONFIG_FILE):
            return
        try:
            with open(_CONFIG_FILE, encoding="utf-8") as f:
                data = json.load(f)
            for name, d in data.get("profiles", {}).items():
                d["name"] = name
                self.profiles[name] = Profile.from_dict(d)
            last = data.get("active")
            self.active = last if last in self.profiles else next(iter(self.profiles), None)
            self.modifiers = normalize_bindings(data.get("modifiers"))
        except Exception as exc:
            log.warning("Could not load profiles: %s", exc)

    def save(self):
        os.makedirs(_CONFIG_DIR, exist_ok=True)
        data = {
            "active": self.active,
            "profiles": {
                name: {k: v for k, v in asdict(p).items() if k != "name"}
                for name, p in self.profiles.items()
            },
            "modifiers": self.modifiers,
        }
        with open(_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def set_modifier(self, kind: str, **fields):
        self.modifiers[kind].update(fields)
        self.save()

    def current(self) -> Profile|None:
        return self.profiles.get(self.active) if self.active else None

    def add(self, p: Profile):
        self.profiles[p.name] = p
        if self.active is None:
            self.active = p.name
        self.save()

    def remove(self, name: str):
        self.profiles.pop(name, None)
        if self.active == name:
            self.active = next(iter(self.profiles), None)
        self.save()

    def set_active(self, name: str):
        if name in self.profiles:
            self.active = name
            self.save()

    def update_current(self, **kwargs):
        p = self.current()
        if p:
            for k, v in kwargs.items():
                if hasattr(p, k):
                    setattr(p, k, v)
            self.save()

    def replace_profile(self, old_name: str, new_data: dict):
        """Replace a profile, handling optional rename."""
        old = self.profiles.pop(old_name, None)
        if old is None:
            return
        base = asdict(old)
        base.update(new_data)
        new_name = base["name"]
        self.profiles[new_name] = Profile.from_dict(base)
        if self.active == old_name:
            self.active = new_name
        self.save()


# ---------------------------------------------------------------------------
# Tkinter dialog manager
# ---------------------------------------------------------------------------

class _DialogManager:
    """
    Runs a tk mainloop in a dedicated daemon thread.
    All dialogs are dispatched to it so they never conflict with pystray's
    win32 message loop.  The _busy flag prevents re-entrancy when a dialog's
    wait_window() sub-loop fires the next after() callback.
    """

    def __init__(self):
        self._q:    queue.Queue = queue.Queue()
        self._busy: bool = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        import tkinter as tk
        self._root = tk.Tk()
        self._root.withdraw()
        self._root.after(50, self._drain)
        self._root.mainloop()

    def _drain(self):
        if self._busy:
            self._root.after(50, self._drain)
            return
        try:
            fn, holder, ev = self._q.get_nowait()
            self._busy = True
            try:
                holder[0] = fn(self._root)
            except Exception:
                holder[0] = None
            self._busy = False
            ev.set()
        except queue.Empty:
            pass
        self._root.after(50, self._drain)

    def _call(self, fn):
        holder, ev = [None], threading.Event()
        self._q.put((fn, holder, ev))
        ev.wait()
        return holder[0]

    def ask_string(self, title: str, prompt: str, show: str = "") -> str|None:
        from tkinter import simpledialog
        return self._call(
            lambda root: simpledialog.askstring(title, prompt, show=show, parent=root)
        )

    def ask_integer(self, title: str, prompt: str, initial: int = 0) -> int|None:
        from tkinter import simpledialog
        return self._call(
            lambda root: simpledialog.askinteger(
                title, prompt, initialvalue=initial, minvalue=0, maxvalue=9999, parent=root
            )
        )

    def ask_yes_no(self, title: str, message: str) -> bool:
        from tkinter import messagebox
        return self._call(
            lambda root: messagebox.askyesno(title, message, parent=root)
        )

    def show_error(self, title: str, message: str):
        from tkinter import messagebox
        self._call(lambda root: messagebox.showerror(title, message, parent=root) or None)

    def record_key(self, title: str, prompt: str, listener) -> tuple|None:
        """
        Shows `prompt` and returns (vk, name) for the next key pressed anywhere,
        captured by the keyboard hook, or None when cancelled (Esc / Cancel).
        """

        def _build(root):
            import tkinter as tk

            holder: list = []
            dlg = tk.Toplevel(root)
            dlg.title(title)
            dlg.resizable(False, False)
            tk.Label(dlg, text=prompt, justify="left", padx=24, pady=18).pack()
            tk.Button(dlg, text="Cancel", width=10, command=dlg.destroy).pack(pady=(0, 14))

            listener.start_recording(lambda vk, name: holder.append((vk, name)))

            def poll():
                if holder:
                    dlg.destroy()
                else:
                    dlg.after(40, poll)
            dlg.after(40, poll)

            dlg.update_idletasks()
            w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
            dlg.geometry(f"+{(dlg.winfo_screenwidth()-w)//2}+{(dlg.winfo_screenheight()-h)//2}")
            dlg.attributes("-topmost", True)
            dlg.lift()
            dlg.wait_window()
            listener.cancel_recording()
            if holder and holder[0][0] is not None:
                return holder[0]
            return None

        return self._call(_build)

    def show_profile_dialog(
        self,
        title: str,
        initial: dict|None = None,
    ) -> dict|None:
        """Multi-field form for creating or editing a profile."""

        def _build(root):
            import tkinter as tk
            from tkinter import messagebox

            result = [None]
            dlg = tk.Toplevel(root)
            dlg.title(title)
            dlg.resizable(False, False)
            dlg.grab_set()

            init = initial or {}
            rows = [
                ("Profile name",            "name",     "",           False),
                ("Device address",          "address",  "10.11.99.1", False),
                ("Root password",           "password", "",           True),
                ("SSH key path (optional)", "key",      "",           False),
            ]
            vars_: dict[str, tk.StringVar] = {}
            first_entry = None
            for i, (label, key, default, is_pw) in enumerate(rows):
                tk.Label(dlg, text=label + ":", anchor="w").grid(
                    row=i, column=0, padx=12, pady=5, sticky="w"
                )
                v = tk.StringVar(value=init.get(key) or default)
                e = tk.Entry(dlg, textvariable=v, width=34, show="*" if is_pw else "")
                e.grid(row=i, column=1, padx=12, pady=5)
                vars_[key] = v
                if first_entry is None:
                    first_entry = e

            def on_ok(*_):
                name = vars_["name"].get().strip()
                addr = vars_["address"].get().strip()
                if not name:
                    messagebox.showerror("Required", "Profile name cannot be empty.", parent=dlg)
                    return
                if not addr:
                    messagebox.showerror("Required", "Device address cannot be empty.", parent=dlg)
                    return
                result[0] = {
                    "name":     name,
                    "address":  addr,
                    "password": vars_["password"].get() or None,
                    "key":      vars_["key"].get().strip() or None,
                }
                dlg.destroy()

            def on_cancel(*_):
                dlg.destroy()

            btn_row = tk.Frame(dlg)
            btn_row.grid(row=len(rows), column=0, columnspan=2, pady=10)
            tk.Button(btn_row, text="OK",     command=on_ok,     width=10).pack(side="left", padx=6)
            tk.Button(btn_row, text="Cancel", command=on_cancel, width=10).pack(side="left", padx=6)

            dlg.bind("<Return>", on_ok)
            dlg.bind("<Escape>", on_cancel)

            dlg.update_idletasks()
            w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
            dlg.geometry(f"+{(dlg.winfo_screenwidth()-w)//2}+{(dlg.winfo_screenheight()-h)//2}")

            if first_entry:
                first_entry.focus_set()
            dlg.wait_window()
            return result[0]

        return self._call(_build)


# ---------------------------------------------------------------------------
# Tray icon image factory
# ---------------------------------------------------------------------------

def _make_icon(connected: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d   = ImageDraw.Draw(img)

    glyph_drawn = False
    try:
        from PIL import ImageFont
        font_path = os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "segmdl2.ttf"
        )
        # U+EF15 = Pen (stylus) glyph in Segoe MDL2 Assets
        font  = ImageFont.truetype(font_path, 52)
        glyph = "\uED63"
        fill  = (230, 230, 230, 255) if connected else (110, 110, 110, 255)
        bbox  = d.textbbox((0, 0), glyph, font=font)
        x = (size - (bbox[2] - bbox[0])) // 2 - bbox[0]
        y = (size - (bbox[3] - bbox[1])) // 2 - bbox[1]
        # Draw with 1px offsets first to thicken the strokes, then draw centred
        for ox, oy in ((-1, -1), (1, -1), (-1, -1), (1, 1)):
            d.text((x + ox, y + oy), glyph, font=font, fill=fill)
        d.text((x, y), glyph, font=font, fill=fill)
        glyph_drawn = True
    except Exception:
        pass

    if not glyph_drawn:
        # Fallback: hand-drawn pen shape (no system font required)
        pen_fill = (230, 230, 230, 255) if connected else (110, 110, 110, 255)
        nib_fill = (210, 170,  60, 255) if connected else (100,  85,  40, 255)
        d.ellipse([2, 2, 62, 62], fill=(30, 30, 30, 255), outline=(160, 160, 160, 255), width=2)
        d.polygon([(27, 11), (37, 11), (41, 43), (32, 53), (23, 43)], fill=pen_fill)
        d.polygon([(27, 43), (37, 43), (32, 56)], fill=nib_fill)

    if connected:
        # Green status dot, bottom-right corner
        d.ellipse([44, 44, 62, 62], fill=(50, 200, 80, 255), outline=(20, 120, 40, 255), width=1)

    return img


# ---------------------------------------------------------------------------
# Main tray application
# ---------------------------------------------------------------------------

class TrayApp:
    def __init__(self):
        self._store   = ProfileStore()
        self._dialogs = _DialogManager()

        self.connected:  bool = False
        self.connecting: bool = False

        self._ssh_client:  paramiko.SSHClient|None = None
        self._conn_thread: threading.Thread|None   = None
        self.icon:         pystray.Icon|None       = None

        # Keyboard modifiers (eraser / mouse).  The hook only consumes keys
        # while connected; bindings are read live from the store.
        self._mods = ModifierState()
        self._keys = KeyListener(
            self._mods,
            bindings=lambda: self._store.modifiers,
            active=lambda: self.connected,
        )
        self._keys.start()

    def _p(self) -> Profile|None:
        return self._store.current()

    def _mode_suffix(self) -> str:
        if self._mods.mouse:
            return "   [mouse mode]"
        if self._mods.eraser:
            return "   [eraser]"
        return ""

    # ------------------------------------------------------------------
    # SSH connection
    # ------------------------------------------------------------------

    _CONNECT_TIMEOUT = 10  # seconds before giving up on an unreachable device

    def _open_rm_inputs(self, silent: bool = False):
        """
        silent=True: suppresses all dialogs and password prompts so a
        background auto-connect attempt fails quietly when the tablet is
        not present.
        """
        p = self._p()
        if p is None:
            if not silent:
                self._dialogs.show_error(
                    "No profile",
                    "No device profile selected.\nUse the tray menu → Profiles → Add Profile.",
                )
            return None, None

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        agent = paramiko.agent.Agent()
        config_entry: dict = {}
        if os.path.exists(_SSH_CONFIG):
            cfg = paramiko.config.SSHConfig.from_path(_SSH_CONFIG)
            config_entry = cfg.lookup("remarkable")

        def load_key(path: str):
            expanded = os.path.expanduser(path)
            for klass in (paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey):
                try:
                    return klass.from_private_key_file(expanded)
                except paramiko.ssh_exception.PasswordRequiredException:
                    if silent:
                        return None
                    pp = self._dialogs.ask_string(
                        "SSH Key Passphrase",
                        f"Passphrase for key '{expanded}':",
                        show="*",
                    )
                    if pp is None:
                        return None
                    try:
                        return klass.from_private_key_file(expanded, password=pp)
                    except Exception:
                        return None
                except paramiko.ssh_exception.SSHException:
                    continue
            return None

        pkey     = None
        password = p.password

        if p.key:
            password = None
            pkey = load_key(p.key)
        elif config_entry.get("identityfile"):
            password = None
            pkey = load_key(config_entry["identityfile"][0])
        elif password:
            pkey = None
        elif os.path.exists(_DEFAULT_KEY):
            password = None
            pkey = load_key(_DEFAULT_KEY)
        elif not agent.get_keys():
            if silent:
                return None, None   # no credentials stored — skip silently
            password = self._dialogs.ask_string(
                "SSH Password",
                f"Password for root@{p.address}\n(Save it in the profile to avoid this prompt):",
                show="*",
            )
            if password is None:
                return None, None

        try:
            client.connect(
                p.address,
                username="root",
                password=password,
                pkey=pkey,
                look_for_keys=False,
                timeout=self._CONNECT_TIMEOUT,
                disabled_algorithms=dict(pubkeys=["rsa-sha2-512", "rsa-sha2-256"]),
            )
        except Exception as exc:
            if not silent:
                self._dialogs.show_error("Connection failed", str(exc))
            return None, None

        # Acknowledge every segment at once so the tablet's small writes are
        # not held back by Nagle + delayed ACK (smooth finger input).
        tune_connection(client)

        session = client.get_transport().open_session()
        paramiko.agent.AgentRequestHandler(session)

        pen_file = (
            client.exec_command("readlink -f /dev/input/touchscreen0")[1]
            .read().decode().rstrip("\n")
        )

        if pen_file == "/dev/input/event0":     # rM 1
            touch_file, button_file = "/dev/input/event1", "/dev/input/event2"
        else:                                    # rM 2
            touch_file, button_file = "/dev/input/event2", "/dev/input/event0"

        pen    = client.exec_command("cat " + pen_file)[1]
        touch  = client.exec_command("cat " + touch_file)[1]
        button = client.exec_command("cat " + button_file)[1]

        model = "rm1" if pen_file == "/dev/input/event0" else "rm2"
        return {"pen": pen, "touch": touch, "button": button, "model": model}, client

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def _connection_worker(self, silent: bool = False):
        self.connecting = True
        self._refresh()

        rm_inputs, client = self._open_rm_inputs(silent=silent)
        if rm_inputs is None:
            self.connecting = False
            self._refresh()
            return

        self._ssh_client = client
        self.connected   = True
        self.connecting  = False
        self._refresh()

        p = self._p()
        try:
            from remarkable_mouse.pen import read_tablet
            read_tablet(
                rm_inputs,
                orientation=p.orientation  if p else "right",
                monitor_num=p.monitor_num  if p else 0,
                region=False,
                threshold=p.threshold      if p else 600,
                mode=p.mode                if p else "fill",
                padding=p.padding          if p else 0,
                smoothing=p.smoothing      if p else False,
                touch=p.touch              if p else "touch",
                modifiers=self._mods,
            )
        except Exception:
            pass
        finally:
            self.connected   = False
            self._ssh_client = None
            self._keys.release_all()
            self._refresh()

    def connect(self, *_, silent: bool = False):
        if self.connected or self.connecting:
            return
        if self._p() is None:
            if not silent:
                self._dialogs.show_error("No profile", "Add a device profile first.")
            return
        self._conn_thread = threading.Thread(
            target=self._connection_worker, kwargs={"silent": silent}, daemon=True
        )
        self._conn_thread.start()

    def disconnect(self, *_):
        if self._ssh_client:
            try:
                self._ssh_client.close()
            except Exception:
                pass
            self._ssh_client = None
        self.connected   = False
        self.connecting  = False
        self._keys.release_all()
        if self._conn_thread and self._conn_thread.is_alive():
            self._conn_thread.join(timeout=2.0)
        self._refresh()

    def toggle_connection(self, icon, item):
        if self.connected or self.connecting:
            self.disconnect()
        else:
            self.connect()

    # ------------------------------------------------------------------
    # Settings – save to current profile and reconnect if live
    # ------------------------------------------------------------------

    def _apply_setting(self, **kwargs):
        self._store.update_current(**kwargs)
        was = self.connected
        if was:
            self.disconnect()
            self.connect()
        else:
            self._refresh()

    def _make_monitor_action(self, num: int):
        def _action(icon, item):
            self._apply_setting(monitor_num=num)
        return _action

    def _make_mode_action(self, mode: str):
        def _action(icon, item):
            self._apply_setting(mode=mode)
        return _action

    def _make_orientation_action(self, orient: str):
        def _action(icon, item):
            self._apply_setting(orientation=orient)
        return _action

    def _toggle_smoothing(self, icon, item):
        p = self._p()
        self._apply_setting(smoothing=not (p.smoothing if p else False))

    def _make_touch_action(self, touch_mode: str):
        def _action(icon, item):
            self._apply_setting(touch=touch_mode)
        return _action

    # ------------------------------------------------------------------
    # Modifier keys (eraser / mouse)
    # ------------------------------------------------------------------

    def _record_key(self, kind: str):
        if not self._keys.installed:
            self._dialogs.show_error(
                "Keyboard hook unavailable",
                "The keyboard hook could not be installed, so modifier keys cannot be recorded.",
            )
            return
        result = self._dialogs.record_key(
            f"Record {kind} key",
            f"Press the key to use as the {kind} modifier.\n\n"
            "While the tablet is connected this key is reserved for\n"
            "reMarkable Mouse and will not reach other programs.\n"
            "Combinations with Ctrl, Alt or Win still pass through.\n\n"
            "Esc cancels.",
            self._keys,
        )
        if result is None:
            return
        vk, name = result
        for other in KINDS:
            if other != kind and self._store.modifiers[other]["vk"] == vk:
                self._store.set_modifier(other, vk=None, name="")
        self._store.set_modifier(kind, vk=vk, name=name)
        self._keys.release_all()
        self._refresh()

    def _make_record_action(self, kind: str):
        def _action(icon, item):
            self._record_key(kind)
        return _action

    def _make_clear_key_action(self, kind: str):
        def _action(icon, item):
            self._store.set_modifier(kind, vk=None, name="")
            self._keys.release_all()
            self._refresh()
        return _action

    def _make_key_mode_action(self, kind: str, mode: str):
        def _action(icon, item):
            self._store.set_modifier(kind, mode=mode)
            self._keys.release_all()
            self._refresh()
        return _action

    def _modifier_menu(self, kind: str, label: str) -> pystray.MenuItem:
        def title(item, k=kind, l=label):
            name = self._store.modifiers[k]["name"] or "not set"
            mode = self._store.modifiers[k]["mode"]
            active = "  ●" if getattr(self._mods, k) else ""
            return f"{l}: {name}  ({mode}){active}"

        return pystray.MenuItem(title, pystray.Menu(
            pystray.MenuItem("Record key…", self._make_record_action(kind)),
            pystray.MenuItem(
                "Clear key", self._make_clear_key_action(kind),
                enabled=lambda item, k=kind: self._store.modifiers[k]["vk"] is not None,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Hold  (active while the key is down)",
                self._make_key_mode_action(kind, "hold"),
                checked=lambda item, k=kind: self._store.modifiers[k]["mode"] == "hold",
                radio=True,
            ),
            pystray.MenuItem(
                "Toggle  (press to switch on, press again to switch off)",
                self._make_key_mode_action(kind, "toggle"),
                checked=lambda item, k=kind: self._store.modifiers[k]["mode"] == "toggle",
                radio=True,
            ),
        ))

    def _change_padding(self, icon, item):
        p = self._p()
        current = p.padding if p else 0
        value = self._dialogs.ask_integer(
            "Border padding",
            "Pixels of border snap zone\n"
            "(tablet edge area that clamps to screen border):",
            initial=current,
        )
        if value is not None:
            self._apply_setting(padding=value)

    # ------------------------------------------------------------------
    # Profile management
    # ------------------------------------------------------------------

    def _add_profile(self, icon, item):
        data = self._dialogs.show_profile_dialog("Add Profile")
        if data is None:
            return
        name = data["name"]
        if name in self._store.profiles:
            self._dialogs.show_error("Duplicate", f"A profile named '{name}' already exists.")
            return
        was = self.connected
        if was:
            self.disconnect()
        self._store.add(Profile(
            name=name,
            address=data["address"],
            password=data["password"],
            key=data["key"],
        ))
        self._refresh()
        if was:
            self.connect()

    def _edit_profile(self, icon, item):
        p = self._p()
        if p is None:
            return
        data = self._dialogs.show_profile_dialog(
            f"Edit Profile — {p.name}",
            initial={
                "name":     p.name,
                "address":  p.address,
                "password": p.password or "",
                "key":      p.key or "",
            },
        )
        if data is None:
            return
        was = self.connected
        if was:
            self.disconnect()
        self._store.replace_profile(p.name, data)
        self._refresh()
        if was:
            self.connect()

    def _remove_profile(self, icon, item):
        p = self._p()
        if p is None:
            return
        if not self._dialogs.ask_yes_no("Remove Profile", f"Remove profile '{p.name}'?"):
            return
        if self.connected:
            self.disconnect()
        self._store.remove(p.name)
        self._refresh()

    def _make_switch_action(self, name: str):
        def _action(icon, item):
            if self._store.active == name:
                return
            was = self.connected
            if was:
                self.disconnect()
            self._store.set_active(name)
            self._refresh()
            if was:
                self.connect()
        return _action

    # ------------------------------------------------------------------
    # Menu – generator called by pystray on every open so profile list
    # and checked states are always current.
    # ------------------------------------------------------------------

    def _menu_items(self):
        p = self._p()

        # --- status (disabled label) ---
        yield pystray.MenuItem(
            lambda item: (
                f"Connected  →  {p.name}  ({p.address}){self._mode_suffix()}" if self.connected and p
                else ("Connecting…" if self.connecting
                      else (f"Ready: {p.name}  ({p.address})" if p else "No profile — add one below"))
            ),
            None,
            enabled=False,
        )
        yield pystray.Menu.SEPARATOR

        # --- connect / disconnect ---
        yield pystray.MenuItem(
            lambda item: "Disconnect" if (self.connected or self.connecting) else "Connect",
            self.toggle_connection,
            enabled=lambda item: bool(self._store.profiles) and not self.connecting,
        )
        yield pystray.Menu.SEPARATOR

        # --- profiles submenu (rebuilt every open) ---
        profile_items: list = []
        for name in self._store.profiles:
            profile_items.append(pystray.MenuItem(
                name,
                self._make_switch_action(name),
                checked=lambda item, n=name: self._store.active == n,
                radio=True,
            ))
        if profile_items:
            profile_items.append(pystray.Menu.SEPARATOR)
        profile_items += [
            pystray.MenuItem("Add Profile…",    self._add_profile),
            pystray.MenuItem("Edit Profile…",   self._edit_profile,
                             enabled=lambda item: bool(self._store.profiles)),
            pystray.MenuItem("Remove Profile…", self._remove_profile,
                             enabled=lambda item: bool(self._store.profiles)),
        ]
        yield pystray.MenuItem("Profiles", pystray.Menu(*profile_items))

        # --- monitor submenu ---
        monitors = get_monitors()
        total_w = sum(m.width  for m in monitors)   # rough label only
        total_h = max(m.height for m in monitors)
        monitor_items = [
            pystray.MenuItem(
                "Follow the mouse cursor  (monitor the cursor is on when the pen comes near)",
                self._make_monitor_action(FOLLOW_CURSOR),
                checked=lambda item: (self._p() or Profile("")).monitor_num == FOLLOW_CURSOR,
                radio=True,
            ),
            pystray.MenuItem(
                f"All monitors  ({total_w}×{total_h} virtual)",
                self._make_monitor_action(ALL_MONITORS),
                checked=lambda item: (self._p() or Profile("")).monitor_num == ALL_MONITORS,
                radio=True,
            ),
        ] + [
            pystray.MenuItem(
                f"Monitor {i}: {m.width}×{m.height}" + (f" — {m.name}" if m.name else ""),
                self._make_monitor_action(i),
                checked=lambda item, i=i: (self._p() or Profile("")).monitor_num == i,
                radio=True,
            )
            for i, m in enumerate(monitors)
        ]
        yield pystray.MenuItem("Monitor", pystray.Menu(*monitor_items))

        # --- mode submenu ---
        _mode_labels = {
            "fit":     "Fit  (tablet-sized, keep ratio)",
            "fill":    "Fill  (monitor-sized, keep ratio)",
            "stretch": "Stretch  (fill both, ignore ratio)",
        }
        yield pystray.MenuItem("Mode", pystray.Menu(*[
            pystray.MenuItem(
                _mode_labels[m],
                self._make_mode_action(m),
                checked=lambda item, m=m: (self._p() or Profile("")).mode == m,
                radio=True,
            )
            for m in ("fit", "fill", "stretch")
        ]))

        # --- orientation submenu ---
        _orient_labels = {
            "top":    "Top  (port/buttons up)",
            "bottom": "Bottom  (port/buttons down)",
            "left":   "Left  (port/buttons left)",
            "right":  "Right  (port/buttons right)",
        }
        yield pystray.MenuItem("Orientation", pystray.Menu(*[
            pystray.MenuItem(
                _orient_labels[o],
                self._make_orientation_action(o),
                checked=lambda item, o=o: (self._p() or Profile("")).orientation == o,
                radio=True,
            )
            for o in ("top", "bottom", "left", "right")
        ]))

        # --- padding ---
        yield pystray.MenuItem(
            lambda item: f"Border padding: {(self._p() or Profile('')).padding} px",
            self._change_padding,
        )

        # --- jitter reduction ---
        yield pystray.MenuItem(
            "Reduce jitter  (EMA smoothing)",
            self._toggle_smoothing,
            checked=lambda item: (self._p() or Profile("")).smoothing,
        )

        # --- finger touch submenu ---
        _touch_labels = {
            "off":      "Off",
            "touch":    "Touch  (fingers pan / zoom / select, like a Wacom)",
            "trackpad": "Trackpad  (fingers move the cursor, tap to click, two fingers scroll / zoom)",
        }
        yield pystray.MenuItem("Touch input", pystray.Menu(*[
            pystray.MenuItem(
                _touch_labels[t],
                self._make_touch_action(t),
                checked=lambda item, t=t: (self._p() or Profile("")).touch == t,
                radio=True,
            )
            for t in TOUCH_MODES
        ]))

        # --- modifier keys submenu ---
        yield pystray.MenuItem("Modifier keys", pystray.Menu(
            self._modifier_menu("eraser", "Eraser"),
            self._modifier_menu("mouse",  "Mouse"),
        ))

        yield pystray.Menu.SEPARATOR
        if not _is_elevated():
            yield pystray.MenuItem(
                "Run as administrator…  (needed for admin windows such as Task Manager)",
                self._run_as_admin,
            )
        yield pystray.MenuItem("Exit", self._exit)

        # Left-click triggers the default item.  We post WM_RBUTTONUP to the
        # icon's hidden window so the win32 message loop shows the menu on the
        # correct thread (calling _show_menu() directly from a worker thread
        # doesn't work because TrackPopupMenuEx must run on the owner thread).
        yield pystray.MenuItem(
            "open",
            self._left_click_handler,
            default=True,
            visible=False,
        )


    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _left_click_handler(self, icon, item):
        """
        Triggered by pystray on a left single-click (default item).
        Posts WM_RBUTTONUP to the icon's hidden win32 window so that
        pystray's own message loop calls TrackPopupMenuEx on the right
        thread, showing the context menu.
        """
        try:
            import ctypes
            # 0x0205 = WM_RBUTTONUP — pystray's WndProc handles this by
            # calling _show_menu(), which must run on the window's thread.
            # PostMessageW is thread-safe; SendMessageW would deadlock.
            tray_msg = getattr(icon, "_TASK_BAR_ICON_NOTIFY_MESSAGE", None)
            hwnd      = getattr(icon, "_hwnd", None)
            if hwnd and tray_msg:
                ctypes.windll.user32.PostMessageW(hwnd, tray_msg, 0, 0x0205)
        except Exception:
            pass

    def _refresh(self):
        if self.icon:
            self.icon.icon = _make_icon(self.connected)
            self.icon.update_menu()

    def _exit(self, icon, item):
        self.disconnect()
        self._keys.stop()
        icon.stop()

    def _run_as_admin(self, icon, item):
        """Hand over to a new elevated instance and quit this one."""
        if _launch_elevated():
            self._exit(icon, item)
        else:
            self._dialogs.show_error(
                "Could not run as administrator",
                "Starting an elevated instance was cancelled or failed.\n\n"
                "Run Autostart_elevated.bat once to register a scheduled task\n"
                "that starts reMarkable Mouse elevated without prompts.",
            )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def run(self):
        self.icon = pystray.Icon(
            "remouse",
            _make_icon(False),
            "reMarkable Mouse",
            menu=pystray.Menu(self._menu_items),   # callable → rebuilt on every open
        )
        # Auto-connect on startup: short delay lets the icon finish registering
        # before the SSH attempt begins.  Fails silently if the tablet is absent.
        def _auto_connect():
            import time
            time.sleep(1.0)
            self.connect(silent=True)
        threading.Thread(target=_auto_connect, daemon=True).start()
        self.icon.run()


def main():
    logging.basicConfig(format="%(message)s")
    log.setLevel(logging.INFO)
    TrayApp().run()


if __name__ == "__main__":
    main()
