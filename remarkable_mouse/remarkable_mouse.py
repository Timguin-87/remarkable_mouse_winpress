# Evan Widloski - 2019-02-23
# Use reMarkable as mouse input

import argparse
import logging
import os
import sys
import struct
from getpass import getpass
from itertools import cycle

import paramiko
import paramiko.agent
import paramiko.config

from remarkable_mouse.ssh_stream import tune_connection

logging.basicConfig(format='%(message)s')
log = logging.getLogger('remouse')

default_key = os.path.expanduser('~/.ssh/remarkable')
config_path = os.path.expanduser('~/.ssh/config')


def open_rm_inputs(*, address, key, password):
    """
    Open a remote input device via SSH.

    Args:
        address (str): address to reMarkable
        key (str, optional): path to reMarkable ssh key
        password (str, optional): reMarkable ssh password
    Returns:
        (paramiko.ChannelFile): read-only stream of pen events
        (paramiko.ChannelFile): read-only stream of touch events
        (paramiko.ChannelFile): read-only stream of button events
    """
    log.debug("Connecting to input '{}'".format(address))

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    pkey = None

    agent = paramiko.agent.Agent()

    # lookup "remarkable" in ssh config
    config_entry = {}
    if os.path.exists(config_path):
        config = paramiko.config.SSHConfig.from_path(config_path)
        config_entry = config.lookup('remarkable')

    # open key at provided path
    def use_key(key):
        for key_type in [paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey]:
            try:
                pkey = key_type.from_private_key_file(os.path.expanduser(key))
            except paramiko.ssh_exception.PasswordRequiredException:
                passphrase = getpass(
                    "Enter passphrase for key '{}': ".format(os.path.expanduser(key))
                )
                pkey = paramiko.RSAKey.from_private_key_file(
                    os.path.expanduser(key), password=passphrase
                )
                break
            except paramiko.ssh_exception.SSHException:
                continue
        return pkey

    # use provided key
    if key is not None:
        password = None
        pkey = use_key(key)
    # fallback to "remarkable" entry in ssh config
    elif 'identityfile' in config_entry and len(config_entry['identityfile']) > 0:
        password = None
        pkey = use_key(config_entry['identityfile'][0])
    # fallback to user-provided password
    elif password is not None:
        pkey = None
    # fallback to default pubkey location
    elif os.path.exists(default_key):
        password = None
        pkey = use_key(default_key)
    # finally prompt user for password
    elif not agent.get_keys():
        password = getpass(
            "Password for '{}': ".format(address)
        )
        pkey = None

    client.connect(
        address,
        username='root',
        password=password,
        pkey=pkey,
        look_for_keys=False,
        disabled_algorithms=dict(pubkeys=["rsa-sha2-512", "rsa-sha2-256"])
    )

    # Acknowledge every segment at once so the tablet's small writes are not
    # held back by Nagle + delayed ACK (smooth finger input).
    tune_connection(client)

    session = client.get_transport().open_session()

    paramiko.agent.AgentRequestHandler(session)

    pen_file = client.exec_command(
        'readlink -f /dev/input/touchscreen0'
    )[1].read().decode('utf8').rstrip('\n')

    # handle both reMarkable versions
    # https://github.com/Eeems/oxide/issues/48#issuecomment-690830572
    if pen_file == '/dev/input/event0':
        # rM 1
        touch_file = '/dev/input/event1'
        button_file = '/dev/input/event2'
    else:
        # rM 2
        touch_file = '/dev/input/event2'
        button_file = '/dev/input/event0'

    log.debug('Pen:{}\nTouch:{}\nButton:{}'.format(pen_file, touch_file, button_file))

    # Start reading events
    pen = client.exec_command('cat ' + pen_file)[1]
    touch = client.exec_command('cat ' + touch_file)[1]
    button = client.exec_command('cat ' + button_file)[1]

    model = 'rm1' if pen_file == '/dev/input/event0' else 'rm2'
    return {'pen': pen, 'touch': touch, 'button': button, 'model': model}


def main():
    try:
        parser = argparse.ArgumentParser(description="use reMarkable tablet as a mouse input")
        parser.add_argument('--debug', action='store_true', default=False, help="enable debug messages")
        parser.add_argument('--key', type=str, metavar='PATH', help="ssh private key")
        parser.add_argument('--password', default=None, type=str, help="ssh password")
        parser.add_argument('--address', default='10.11.99.1', type=str, help="device address")
        parser.add_argument('--mode', default='fill', choices=['fit', 'fill', 'stretch'], help="""Scale setting.
        Fit: take up the entire tablet, but not necessarily the entire monitor.
        Fill (default): take up the entire monitor, but not necessarily the entire tablet.
        Stretch: take up both the entire tablet and monitor, but don't maintain aspect ratio.""")
        parser.add_argument('--orientation', default='right', choices=['top', 'left', 'right', 'bottom'], help="position of tablet buttons")
        parser.add_argument('--monitor', default=0, type=int, metavar='NUM', help="monitor to output to (default 0; -1 for all monitors combined)")
        parser.add_argument('--region', action='store_true', default=False, help="Use a GUI to position the output area. Overrides --monitor")
        parser.add_argument('--threshold', metavar='THRESH', default=600, type=int, help="stylus pressure threshold (default 600)")
        parser.add_argument('--evdev', action='store_true', default=False, help="use evdev to support pen pressure (requires root, Linux only)")
        parser.add_argument('--pen', action='store_true', default=False, help="inject a Windows pen with pressure, tilt, hover and eraser (Windows only)")
        parser.add_argument('--touch', action='store_true', default=False, help="with --pen: also forward finger touches as Windows touch input")
        parser.add_argument('--trackpad', action='store_true', default=False, help="with --pen: use finger touches as a trackpad (relative cursor, tap to click, two-finger scroll and pinch)")
        parser.add_argument('--eraser-key', type=str, default=None, metavar='KEY', help="with --pen: key that turns the pen into an eraser (e.g. tab, f8, capslock)")
        parser.add_argument('--mouse-key', type=str, default=None, metavar='KEY', help="with --pen: key that turns the pen into a mouse")
        parser.add_argument('--key-mode', default='hold', choices=['hold', 'toggle'], help="how the modifier keys work (default hold)")
        parser.add_argument('--follow-cursor', action='store_true', default=False, help="map to the monitor under the mouse cursor, chosen each time the pen comes near (overrides --monitor)")

        args = parser.parse_args()
        if args.follow_cursor:
            from remarkable_mouse.common import FOLLOW_CURSOR
            args.monitor = FOLLOW_CURSOR

        if args.debug:
            log.setLevel(logging.DEBUG)
            print('Debugging enabled...')
        else:
            log.setLevel(logging.INFO)

        # ----- Connect to device -----

        rm_inputs = open_rm_inputs(
            address=args.address,
            key=args.key,
            password=args.password,
        )
        print("Connected to", args.address)

        # ----- Handle events -----

        if args.evdev:
            from remarkable_mouse.evdev import read_tablet

        elif args.pen:
            from remarkable_mouse.pen import read_tablet
            extra = {'touch': 'trackpad' if args.trackpad else ('touch' if args.touch else 'off')}
            if args.eraser_key or args.mouse_key:
                from remarkable_mouse.hotkeys import KeyListener, ModifierState, parse_key, default_bindings
                bindings = default_bindings()
                for kind, text in (('eraser', args.eraser_key), ('mouse', args.mouse_key)):
                    if text:
                        vk, name = parse_key(text)
                        bindings[kind].update(vk=vk, name=name, mode=args.key_mode)
                        print(f"{kind.capitalize()} modifier: {name} ({args.key_mode})")
                    else:
                        bindings[kind].update(vk=None, name='')
                state = ModifierState()
                KeyListener(state, lambda: bindings).start()
                extra['modifiers'] = state

        else:
            from remarkable_mouse.pynput import read_tablet

        extra = locals().get('extra', {})

        read_tablet(
            rm_inputs,
            orientation=args.orientation,
            monitor_num=args.monitor,
            region=args.region,
            threshold=args.threshold,
            mode=args.mode,
            **extra,
        )

    except PermissionError:
        log.error('Insufficient permissions for creating a virtual input device')
        log.error('Make sure you run this program as root')
        sys.exit(1)
    except KeyboardInterrupt:
        pass
    except EOFError:
        pass

if __name__ == '__main__':
    main()
