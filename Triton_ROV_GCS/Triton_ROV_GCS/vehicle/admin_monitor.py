"""Background admin-channel worker (R12, R33, R34).

The admin client does blocking socket calls, so they never run on the GUI
thread. This worker polls ``status`` periodically and runs operator
requests (reboot, restart a service ...) from a queue.

Events published:
  admin_link    {state: online|offline, detail, status, host, port}
  admin_result  {command, ok, detail, timestamp}
"""

import logging
import queue
import threading
import time


class AdminMonitor:

    def __init__(self, event_bus, client, poll_interval=5.0,
                 clock=time.monotonic):
        self.event_bus = event_bus
        self.client = client
        self.poll_interval = poll_interval
        self.clock = clock
        self.logger = logging.getLogger(__name__)

        self._requests = queue.Queue()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="Admin-Monitor", daemon=True
            )
            self._thread.start()

    def stop(self):
        self._stop.set()

        if self._thread:
            self._thread.join(timeout=getattr(self.client, "timeout", 5.0) + 2)
            self._thread = None

    def set_host(self, host):
        self.client.host = host

    def request(self, command, **args):
        """Queue an admin command (thread-safe)."""
        self._requests.put((command, args))

    # -- worker -------------------------------------------------------------

    def _run(self):
        next_poll = self.clock()

        while not self._stop.is_set():
            try:
                command, args = self._requests.get(timeout=0.2)
            except queue.Empty:
                command = None

            if command is not None:
                self._execute(command, args)
                continue

            if self.clock() >= next_poll:
                self._execute("status", {}, quiet=True)
                next_poll = self.clock() + self.poll_interval

    def _execute(self, command, args, quiet=False):
        try:
            response = self.client.send(command, **args)
        except Exception as error:          # the client should not raise
            response = {"ok": False, "error": f"client error: {error}"}

        ok = bool(response.get("ok"))

        if command == "status":
            self.event_bus.publish("admin_link", {
                "state": "online" if ok else "offline",
                "detail": "" if ok else str(response.get("error")),
                "status": response.get("result") if ok else None,
                "host": getattr(self.client, "host", None),
                "port": getattr(self.client, "port", None),
            })

        if not quiet:
            detail = response.get("result") if ok else response.get("error")
            log = self.logger.info if ok else self.logger.warning
            log("Admin %s %s: %s", command, args or "", "OK" if ok else detail)

            self.event_bus.publish("admin_result", {
                "command": command,
                "ok": ok,
                "detail": detail,
                "timestamp": time.time(),
            })
