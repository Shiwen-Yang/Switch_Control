"""``nxbt`` command line: start the webapp, or probe a Bluetooth radio."""
from __future__ import annotations

import argparse
import logging
import sys

from .radio import DEFAULT_TRANSPORT, new_event_loop

TRANSPORT_HELP = ("Bumble HCI transport. Linux built-in adapter: hci-socket:0 (needs root "
                  "and the adapter released from BlueZ); USB dongle on any OS: usb:0. "
                  f"Default: {DEFAULT_TRANSPORT} (or $NXBT_TRANSPORT).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nxbt", description=__doc__)
    parser.add_argument("-v", "--verbose", action="count", default=0)
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Start the webapp (default)")
    serve.add_argument("--transport", default=DEFAULT_TRANSPORT, help=TRANSPORT_HELP)
    serve.add_argument("--host", default="127.0.0.1",
                       help="Address to listen on. Anything other than localhost "
                            "requires the printed access token. Default: 127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--ssl", action="store_true",
                       help="Serve HTTPS with a self-signed certificate")
    serve.add_argument("--token", help="Use this access token instead of a random one")

    probe = sub.add_parser("probe", help="Check whether a radio can run each profile")
    probe.add_argument("--transport", default=DEFAULT_TRANSPORT, help=TRANSPORT_HELP)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.WARNING - 10 * min(args.verbose, 2),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.command == "probe":
        try:
            loop = new_event_loop()
            try:
                return loop.run_until_complete(_probe(args.transport))
            finally:
                loop.close()
        except Exception as e:  # noqa: BLE001 - show a readable message
            print(f"Could not open {args.transport}: {e}\n\n"
                  "Linux built-in adapter: run as root and release it from BlueZ first\n"
                  "  (sudo btmgmt --index 0 power off).\n"
                  "USB dongle: use --transport usb:0 (WinUSB driver on Windows).",
                  file=sys.stderr)
            return 1

    if args.command is None:
        args = parser.parse_args(["serve", *(argv or sys.argv[1:])])
    from .runtime import Runtime
    from .web import serve as serve_web
    serve_web(Runtime(args.transport), host=args.host, port=args.port,
              use_ssl=args.ssl, token=args.token)
    return 0


async def _probe(transport: str) -> int:
    """Print what the radio supports, as a go/no-go for each profile."""
    from bumble import hci
    from bumble.device import DeviceConfiguration

    from .radio import open_device

    cfg = DeviceConfiguration()
    cfg.classic_enabled = True
    cfg.le_enabled = True
    async with open_device(cfg, transport) as device:
        host = device.host
        v = host.local_version
        le = host.local_le_features
        print(f"Radio:        {device.public_address}")
        if v is not None:
            names = {getattr(hci, n): n.removeprefix("HCI_VERSION_BLUETOOTH_CORE_").replace("_", ".")
                     for n in dir(hci) if n.startswith("HCI_VERSION_BLUETOOTH_CORE_")}
            print(f"HCI version:  Bluetooth {names.get(v.hci_version, v.hci_version)}")
            print(f"Manufacturer: {v.company_identifier:#06x}")
        classic = bool(host.local_lmp_features)
        print(f"Classic:      {'yes' if classic else 'no'}  "
              f"-> Switch 1 profile {'OK' if classic else 'unavailable'}")
        le_ok = host.supports_command(hci.HCI_LE_SET_ADVERTISING_PARAMETERS_COMMAND)
        print(f"LE:           {'yes' if le_ok else 'no'}")
        sci = bool(le & hci.LeFeatureMask.SHORTER_CONNECTION_INTERVALS)
        print(f"LE shorter connection intervals (BT 6.0): {'yes' if sci else 'no'}")
        print()
        print("Switch 2 native mode needs the radio to accept the console's 5 ms\n"
              "connection interval, which is below the classic 7.5 ms minimum.\n"
              + ("This radio advertises shorter intervals: good sign.\n" if sci else
                 "This radio doesn't advertise shorter intervals. It may still work\n"
                 "(many controllers accept 5 ms silently); try pairing with -vv and\n"
                 "look for 'interval 5.00 ms' in the log. If the link drops right\n"
                 "after pairing, use the Switch 1 profile or an ESP32-C6.\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
