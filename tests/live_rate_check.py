"""
Measure how the tablet's pen and finger frames arrive (manual tool).

For each stream it prints, once per second:
  fps        complete frames (SYN_REPORT) received that second
  arrival    gaps between frame arrivals on this PC: median / 90th percentile / max
  burst%     share of arrival gaps under 1 ms (high = frames arrive in bursts)
  device     the same gaps computed from the tablet's own event timestamps,
             i.e. the panel's true cadence regardless of the transport
  bad        events with an impossible type (would indicate a corrupted stream)

Two SSH connections are opened: "plain" (Windows default delayed ACKs) and
"fastack" (ACK every segment at once, as the app does), each streaming the
pen and the touch device, so the transports can be compared side by side.
Move the pen for a few seconds, then a finger.  Ctrl+C stops.

Run from the project root with the build environment's Python:
    .venv-build\\Scripts\\python.exe tests\\live_rate_check.py --password XXXX
"""
import argparse, os, struct, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import paramiko
from remarkable_mouse.ssh_stream import open_event_stream, tune_connection

EV_SYN = 0


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()
        self.last_arrival = None
        self.last_device = None

    def reset(self):
        self.frames = 0
        self.bad = 0
        self.arrival_gaps = []
        self.device_gaps = []

    def frame(self, device_ts):
        now = time.perf_counter()
        with self.lock:
            self.frames += 1
            if self.last_arrival is not None:
                self.arrival_gaps.append(now - self.last_arrival)
            if self.last_device is not None:
                self.device_gaps.append(device_ts - self.last_device)
            self.last_arrival = now
            self.last_device = device_ts

    def snapshot(self):
        with self.lock:
            out = (self.frames, self.bad, self.arrival_gaps, self.device_gaps)
            self.reset()
        return out


def reader(stream, stats):
    while True:
        data = stream.read(16)
        if len(data) < 16:
            return
        sec, usec, e_type, e_code, e_value = struct.unpack('2IHHi', data)
        if e_type > 0x1F:
            with stats.lock:
                stats.bad += 1
            continue
        if e_type == EV_SYN:
            stats.frame(sec + usec / 1e6)


def pct(gaps, q):
    s = sorted(gaps)
    return s[min(len(s) - 1, int(q * len(s)))] * 1000


def fmt(gaps):
    if not gaps:
        return f"{'-':>20}"
    return f"{pct(gaps, 0.5):5.1f}/{pct(gaps, 0.9):5.1f}/{max(gaps) * 1000:6.1f} ms"


def connect(args):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = dict(username='root', look_for_keys=False, timeout=10,
                  disabled_algorithms=dict(pubkeys=["rsa-sha2-512", "rsa-sha2-256"]))
    if args.key:
        kwargs['key_filename'] = os.path.expanduser(args.key)
    else:
        kwargs['password'] = args.password
    client.connect(args.address, **kwargs)
    return client


def main():
    ap = argparse.ArgumentParser(description="measure reMarkable pen / touch frame timing")
    ap.add_argument('--address', default='10.11.99.1')
    ap.add_argument('--password', default=None)
    ap.add_argument('--key', default=None)
    ap.add_argument('--plain-only', action='store_true', help="do not open the fastack connection")
    args = ap.parse_args()

    clients = {"plain": connect(args)}
    print("Server:", clients["plain"].get_transport().remote_version)
    if not args.plain_only:
        clients["fastack"] = connect(args)
        print("fastack connection: immediate ACKs", "enabled" if tune_connection(clients["fastack"]) else "FAILED")

    pen_file = clients["plain"].exec_command("readlink -f /dev/input/touchscreen0")[1].read().decode().strip()
    touch_file = "/dev/input/event1" if pen_file == "/dev/input/event0" else "/dev/input/event2"
    print(f"pen={pen_file} touch={touch_file}  (model {'rm1' if pen_file.endswith('event0') else 'rm2'})")

    streams = {}
    for label, client in clients.items():
        for name, path in (("pen", pen_file), ("touch", touch_file)):
            streams[f"{name} {label}"] = open_event_stream(client, path)

    stats = {name: Stats() for name in streams}
    for name, stream in streams.items():
        threading.Thread(target=reader, args=(stream, stats[name]), daemon=True).start()

    print("Move the pen for a few seconds, then a finger. Ctrl+C stops.")
    print(f"{'s':>3} {'stream':<14} {'fps':>4}  {'arrival p50/p90/max':>22} {'burst%':>7}  {'device p50/p90/max':>22} {'bad':>4}")
    second = 0
    try:
        while True:
            time.sleep(1.0)
            second += 1
            for name in streams:
                frames, bad, agaps, dgaps = stats[name].snapshot()
                if not frames and not bad:
                    continue
                burst = 100 * sum(1 for g in agaps if g < 0.001) / len(agaps) if agaps else 0
                print(f"{second:>3} {name:<14} {frames:>4}  {fmt(agaps):>22} {burst:6.0f}%  {fmt(dgaps):>22} {bad:>4}")
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
