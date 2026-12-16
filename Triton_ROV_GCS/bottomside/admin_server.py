"""Bottomside admin server (R33, R34). Python standard library only.

Runs on the vehicle's computer on its OWN port, separate from MAVLink and
the payload/video streams. Protocol: one TCP connection per request, one
JSON object per line.

  request : {"token": "...", "command": "status", "args": {}}
  response: {"ok": true, "result": {...}}  or  {"ok": false, "error": "..."}

Commands: status, reboot, power_off, restart_service (whitelisted names only)

Example:
  sudo python3 admin_server.py --token SECRET \
      --service bridge=mavproxy.service --service camera=camera-streamer.service
"""

import argparse
import hmac
import json
import logging
import os
import shutil
import socket
import socketserver
import subprocess
import threading
import time
from types import SimpleNamespace

DEFAULT_SERVICES = {
    "bridge": "mavproxy.service",
    "camera": "camera-streamer.service",
}
MAX_REQUEST_BYTES = 4096


def default_runner(command):
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=15
        )
    except FileNotFoundError:
        return SimpleNamespace(returncode=127, stdout="", stderr="not found")
    except subprocess.TimeoutExpired:
        return SimpleNamespace(returncode=124, stdout="", stderr="timed out")


def timer_scheduler(delay):
    def schedule(function):
        threading.Timer(delay, function).start()
    return schedule


class AdminService:
    """Command handling, kept separate from the socket code for testing."""

    def __init__(
        self,
        token,
        services=None,
        dry_run=False,
        use_sudo=False,
        runner=default_runner,
        scheduler=None,
        auth_fail_delay=0.5,
    ):
        if not token:
            raise ValueError("an admin token is required")

        self.token = token
        self.services = dict(DEFAULT_SERVICES if services is None else services)
        self.dry_run = dry_run
        self.use_sudo = use_sudo
        self.runner = runner
        # Power commands run shortly AFTER the reply so the client sees it.
        self.scheduler = scheduler or timer_scheduler(1.0)
        self.auth_fail_delay = auth_fail_delay
        self.logger = logging.getLogger("admin-server")

        self._commands = {
            "status": self._status,
            "reboot": lambda args: self._power("reboot"),
            "power_off": lambda args: self._power("poweroff"),
            "restart_service": self._restart_service,
        }

    # -- request entry point ------------------------------------------

    def handle(self, request):
        if not isinstance(request, dict):
            return {"ok": False, "error": "request must be a JSON object"}

        supplied = str(request.get("token", "")).encode()

        if not hmac.compare_digest(supplied, self.token.encode()):
            self.logger.warning("Rejected request: bad token")
            time.sleep(self.auth_fail_delay)
            return {"ok": False, "error": "unauthorized"}

        command = request.get("command")
        args = request.get("args") or {}
        handler = self._commands.get(command)

        if handler is None or not isinstance(args, dict):
            return {
                "ok": False,
                "error": f"unknown command; supported: {sorted(self._commands)}",
            }

        self.logger.info("Command: %s %s", command, args)

        try:
            return handler(args)
        except Exception:
            self.logger.exception("Command failed: %s", command)
            return {"ok": False, "error": "command failed on bottomside"}

    # -- helpers ----------------------------------------------------------

    def _run(self, command):
        if self.use_sudo:
            command = ["sudo", "-n"] + command

        if self.dry_run:
            self.logger.info("[dry-run] %s", " ".join(command))
            return SimpleNamespace(returncode=0, stdout="dry-run", stderr="")

        return self.runner(command)

    def _unit_state(self, unit):
        return self._run(["systemctl", "is-active", unit]).stdout.strip() or "unknown"

    @staticmethod
    def _read_number(path, scale=1.0):
        try:
            with open(path, "r", encoding="utf-8") as file:
                return float(file.read().split()[0]) / scale
        except (OSError, ValueError, IndexError):
            return None

    # -- commands ---------------------------------------------------------

    def _status(self, args):
        try:
            load = os.getloadavg()
        except (AttributeError, OSError):
            load = None

        disk = shutil.disk_usage("/")

        return {
            "ok": True,
            "result": {
                "hostname": socket.gethostname(),
                "uptime_s": self._read_number("/proc/uptime"),
                "load_avg": load,
                "cpu_temp_c": self._read_number(
                    "/sys/class/thermal/thermal_zone0/temp", 1000.0
                ),
                "disk_free_gb": round(disk.free / 1e9, 2),
                "services": {
                    name: self._unit_state(unit)
                    for name, unit in self.services.items()
                },
                "dry_run": self.dry_run,
            },
        }

    def _power(self, verb):
        self.scheduler(lambda: self._run(["systemctl", verb]))

        return {"ok": True, "result": f"{verb} scheduled"}

    def _restart_service(self, args):
        name = args.get("service")
        unit = self.services.get(name)

        if unit is None:
            return {
                "ok": False,
                "error": f"service not allowed; whitelist: {sorted(self.services)}",
            }

        process = self._run(["systemctl", "restart", unit])

        if process.returncode != 0:
            return {
                "ok": False,
                "error": f"restart failed ({process.returncode}): "
                         f"{process.stderr.strip()}",
            }

        return {"ok": True, "result": f"{name} restarted ({unit})"}


class _Handler(socketserver.StreamRequestHandler):

    def handle(self):
        self.request.settimeout(5.0)

        try:
            line = self.rfile.readline(MAX_REQUEST_BYTES + 1)

            if not line or len(line) > MAX_REQUEST_BYTES:
                response = {"ok": False, "error": "bad or oversized request"}
            else:
                response = self.server.service.handle(json.loads(line))

        except (ValueError, OSError):
            response = {"ok": False, "error": "invalid request"}

        try:
            self.wfile.write((json.dumps(response) + "\n").encode())
        except OSError:
            pass


class AdminServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, service):
        super().__init__(address, _Handler)
        self.service = service


def main():
    parser = argparse.ArgumentParser(description="Triton bottomside admin server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--token", default=os.environ.get("TRITON_ADMIN_TOKEN"))
    parser.add_argument(
        "--service", action="append", metavar="NAME=UNIT",
        help="whitelisted service (repeatable); default: bridge, camera",
    )
    parser.add_argument("--sudo", action="store_true", help="prefix commands with sudo -n")
    parser.add_argument("--dry-run", action="store_true", help="log commands, do not run them")
    args = parser.parse_args()

    if not args.token:
        parser.error("--token or TRITON_ADMIN_TOKEN is required")

    services = None
    if args.service:
        services = dict(item.split("=", 1) for item in args.service)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    service = AdminService(
        args.token, services, dry_run=args.dry_run, use_sudo=args.sudo
    )

    with AdminServer((args.host, args.port), service) as server:
        logging.getLogger("admin-server").info(
            "Listening on %s:%s (services: %s)",
            args.host, args.port, sorted(service.services),
        )
        server.serve_forever()


if __name__ == "__main__":
    main()
