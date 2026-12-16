"""Admin client used inside the GCS (R33, R34).

Talks to bottomside/admin_server.py over its own TCP port, never the
MAVLink or payload channels. Every call returns a dict:
{"ok": True, "result": ...} or {"ok": False, "error": "..."}.
"""

import json
import socket

COMMANDS = ("power_off", "reboot", "status", "restart_service")
MAX_RESPONSE_BYTES = 65536


class AdminClient:

    def __init__(self, host, port=9100, token="", timeout=5.0):
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout

    def send(self, command, **args):
        if command not in COMMANDS:
            return {"ok": False, "error": f"unsupported command: {command}"}

        request = {"token": self.token, "command": command, "args": args}

        try:
            with socket.create_connection(
                (self.host, self.port), timeout=self.timeout
            ) as sock:
                sock.settimeout(self.timeout)
                sock.sendall(json.dumps(request).encode() + b"\n")
                data = self._read_line(sock)

        except OSError as error:
            return {"ok": False, "error": f"connection failed: {error}"}

        try:
            return json.loads(data)
        except ValueError:
            return {"ok": False, "error": "invalid response from server"}

    @staticmethod
    def _read_line(sock):
        buffer = b""

        while b"\n" not in buffer and len(buffer) < MAX_RESPONSE_BYTES:
            chunk = sock.recv(4096)

            if not chunk:
                break

            buffer += chunk

        return buffer

    def status(self):
        return self.send("status")

    def reboot(self):
        return self.send("reboot")

    def power_off(self):
        return self.send("power_off")

    def restart_service(self, name):
        return self.send("restart_service", service=name)
