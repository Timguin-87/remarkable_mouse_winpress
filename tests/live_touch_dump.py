"""
Show what the tablet's touch panel reports per contact (manual tool).

Prints one line per touch frame with, for every active slot: tracking id,
position, touch major/minor (contact size), pressure, orientation and tool
type, plus the ranges the device advertises for each axis.  Touch with one
finger, two fingers, then rest a palm on the surface to see how a palm
differs from a finger.  Ctrl+C stops.

Run from the project root with the build environment's Python:
    .venv-build\\Scripts\\python.exe tests\\live_touch_dump.py --password XXXX
"""
import argparse, os, struct, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import paramiko
from remarkable_mouse.codes import codes
from remarkable_mouse.ssh_stream import open_event_stream, tune_connection

EV_SYN, EV_ABS = 0, 3
FIELDS = {
    'ABS_MT_TRACKING_ID': 'id', 'ABS_MT_POSITION_X': 'x', 'ABS_MT_POSITION_Y': 'y',
    'ABS_MT_TOUCH_MAJOR': 'major', 'ABS_MT_TOUCH_MINOR': 'minor', 'ABS_MT_WIDTH_MAJOR': 'wmajor',
    'ABS_MT_WIDTH_MINOR': 'wminor', 'ABS_MT_PRESSURE': 'pressure', 'ABS_MT_ORIENTATION': 'orient',
    'ABS_MT_TOOL_TYPE': 'tool', 'ABS_MT_DISTANCE': 'dist',
}


def main():
    ap = argparse.ArgumentParser(description="dump reMarkable touch contacts")
    ap.add_argument('--address', default='10.11.99.1')
    ap.add_argument('--password', default=None)
    ap.add_argument('--key', default=None)
    ap.add_argument('--every', type=int, default=5, help="print every Nth frame (default 5)")
    args = ap.parse_args()

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = dict(username='root', look_for_keys=False, timeout=10,
                  disabled_algorithms=dict(pubkeys=["rsa-sha2-512", "rsa-sha2-256"]))
    if args.key:
        kwargs['key_filename'] = os.path.expanduser(args.key)
    else:
        kwargs['password'] = args.password
    client.connect(args.address, **kwargs)
    tune_connection(client)

    pen_file = client.exec_command("readlink -f /dev/input/touchscreen0")[1].read().decode().strip()
    touch_file = "/dev/input/event1" if pen_file == "/dev/input/event0" else "/dev/input/event2"
    print(f"touch device: {touch_file}")

    # Advertised axis ranges, if the device has a sysfs capabilities entry or evtest.
    info = client.exec_command(
        f"cat /sys/class/input/{os.path.basename(touch_file)}/device/name; "
        f"cat /sys/class/input/{os.path.basename(touch_file)}/device/capabilities/abs"
    )[1].read().decode()
    print("device name / abs capability mask:", " ".join(info.split()))

    stream = open_event_stream(client, touch_file)
    slots, current, frame, unknown = {}, 0, 0, set()
    print("Touch with one finger, two fingers, then a resting palm. Ctrl+C stops.")
    try:
        while True:
            data = stream.read(16)
            if len(data) < 16:
                break
            _, _, e_type, e_code, value = struct.unpack('2IHHi', data)
            name = codes.get(e_type, {}).get(e_code, f"{e_type}:{e_code}")
            if name == 'ABS_MT_SLOT':
                current = value
            elif name in FIELDS:
                slots.setdefault(current, {})[FIELDS[name]] = value
            elif name == 'SYN_REPORT':
                frame += 1
                active = {s: c for s, c in slots.items() if c.get('id', -1) != -1}
                if frame % args.every == 0 or not active:
                    parts = []
                    for s, c in sorted(active.items()):
                        parts.append("slot%d[%s]" % (s, " ".join(f"{k}={v}" for k, v in c.items() if k != 'id')))
                    stamp = time.strftime("%H:%M:%S")
                    print(f"{stamp} {len(active)} contact(s): " + "  ".join(parts) if active else f"{stamp} no contact")
            elif e_type == EV_ABS:
                unknown.add(name)
    except KeyboardInterrupt:
        pass
    if unknown:
        print("other ABS codes seen:", ", ".join(sorted(unknown)))


if __name__ == '__main__':
    main()
