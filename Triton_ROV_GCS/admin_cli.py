"""Command-line front end for the admin client.

  python admin_cli.py status
  python admin_cli.py restart_service bridge
  python admin_cli.py reboot        (asks for confirmation; --yes skips it)
"""

import argparse
import json
import os
import sys
from pathlib import Path

from core.config_manager import ConfigManager
from vehicle.admin_client import AdminClient


def main():
    parser = argparse.ArgumentParser(description="Triton ROV admin client")
    parser.add_argument(
        "command", choices=["status", "reboot", "power_off", "restart_service"]
    )
    parser.add_argument("service", nargs="?", help="service name for restart_service")
    parser.add_argument("--yes", action="store_true", help="skip confirmation")
    args = parser.parse_args()

    config_dir = Path(__file__).resolve().parent / "config"
    admin = ConfigManager(config_dir).load("settings.yaml")["admin"]

    client = AdminClient(
        admin["host"],
        admin["port"],
        os.environ.get("TRITON_ADMIN_TOKEN", admin["token"]),
        admin.get("timeout", 5.0),
    )

    if args.command == "restart_service":
        if not args.service:
            parser.error("restart_service needs a service name")
        send = lambda: client.restart_service(args.service)  # noqa: E731
    else:
        send = getattr(client, args.command)

    if args.command in ("reboot", "power_off") and not args.yes:
        if input(f"Really {args.command} the vehicle? (yes/no): ") != "yes":
            print("Cancelled.")
            return 1

    response = send()
    print(json.dumps(response, indent=2))
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
