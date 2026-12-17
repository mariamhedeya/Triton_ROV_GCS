"""GCS-side MNFLTY client (R27).

Connects to the bottomside bridge over TCP, sends payload commands, keeps a
heartbeat running and publishes on the event bus:

  payload_link    {state, detail, host, port}
        state: disconnected | connecting | connected | online
          connected = TCP to the bridge is up but the microcontroller is not
                      answering (bridge says serial down / heartbeat misses)
          online    = microcontroller answers heartbeats
  payload_status  {active: {name: bool}, watchdog_tripped}
  payload_result  {payload, action, success, detail}

Phase 4 additions: set_target() to change the bridge address from the GUI,
and a "toggle" command for pumps (stop if running, forward if not).
"""

import itertools
import logging
import queue
import socket
import threading
import time

from shared.mnflty_protocol import (
    Error,
    FLAG_WATCHDOG_TRIPPED,
    FrameParser,
    MsgType,
    Payload,
    PUMPS,
    command_frame,
    heartbeat_frame,
    parse_heartbeat_reply,
    parse_nack,
    resolve_payload,
    validate_command,
)

DISCONNECTED, CONNECTING, CONNECTED, ONLINE = (
    "disconnected", "connecting", "connected", "online"
)


class PayloadClient:

    def __init__(
        self,
        event_bus,
        host="192.168.2.2",
        port=9200,
        connect_timeout=3.0,
        reply_timeout=1.0,
        heartbeat_interval=1.0,
        heartbeat_misses=3,
        backoff_initial=0.5,
        backoff_max=8.0,
        clock=time.monotonic,
    ):
        self.event_bus = event_bus
        self.host, self.port = host, port
        self.connect_timeout = connect_timeout
        self.reply_timeout = reply_timeout
        self.heartbeat_interval = heartbeat_interval
        self.heartbeat_misses = heartbeat_misses
        self.backoff_initial, self.backoff_max = backoff_initial, backoff_max
        self.clock = clock
        self.logger = logging.getLogger(__name__)

        self.state = DISCONNECTED
        self._outgoing = queue.Queue()
        self._stop = threading.Event()
        self._reconnect = threading.Event()
        self._thread = None
        self._seq = itertools.count(1)
        self._active = {}                 # payload name -> running, from heartbeats

    # -- public API ---------------------------------------------------------

    def start(self):
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="MNFLTY-Client", daemon=True
            )
            self._thread.start()

    def stop(self):
        self._stop.set()

        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def set_target(self, host, port=None):
        """Point the client at another bridge; reconnects immediately."""
        if host == self.host and port in (None, self.port):
            return

        self.logger.info("Payload bridge target -> %s:%s", host, port or self.port)
        self.host = host

        if port is not None:
            self.port = port

        self._reconnect.set()

    def send_command(self, payload, action, param=None):
        """Queue a command. Returns False (and publishes a failed result)
        when it is invalid or the link is down; commands are never queued
        for later, so nothing fires unexpectedly after a reconnect."""
        try:
            payload, action, param = validate_command(payload, action, param)
        except ValueError as error:
            self._result(str(payload), str(action), False, str(error))
            return False

        if self.state in (DISCONNECTED, CONNECTING):
            self._result(payload.name, action.name, False, "not connected to bridge")
            return False

        self._outgoing.put((payload, action, param))
        return True

    def resolve_toggle(self, payload, param=None):
        """Return ("stop", None) or ("forward", param) for a pump toggle,
        or None (after publishing a failed result) if it cannot toggle."""
        try:
            resolved = resolve_payload(payload)
        except ValueError as error:
            self._result(str(payload), "TOGGLE", False, str(error))
            return None

        if resolved not in PUMPS:
            self._result(resolved.name, "TOGGLE", False,
                         "toggle is only supported by pumps")
            return None

        if self._active.get(resolved.name):
            return "stop", None

        return "forward", param

    def handle_action(self, data):
        """Event-bus callback for "payload_action" events."""
        payload, command = data["payload"], data["command"]
        param = data.get("param")

        if isinstance(command, str) and command.lower() == "toggle":
            resolved = self.resolve_toggle(payload, param)

            if resolved is None:
                return

            command, param = resolved

        self.send_command(payload, command, param)

    # -- events -------------------------------------------------------------

    def _set_state(self, state, detail=""):
        if state == self.state and not detail:
            return

        if state != self.state:
            self.logger.info("Payload link %s -> %s %s", self.state, state, detail)

        self.state = state
        self.event_bus.publish("payload_link", {
            "state": state, "detail": detail,
            "host": self.host, "port": self.port,
        })

    def _result(self, payload, action, success, detail):
        self.event_bus.publish("payload_result", {
            "payload": payload, "action": action,
            "success": success, "detail": detail,
        })

    # -- connection loop with back-off -----------------------------------

    def _run(self):
        backoff = self.backoff_initial

        while not self._stop.is_set():
            self._reconnect.clear()
            self._set_state(CONNECTING, f"{self.host}:{self.port}")

            try:
                sock = socket.create_connection(
                    (self.host, self.port), timeout=self.connect_timeout
                )
            except OSError as error:
                self._set_state(DISCONNECTED, f"connect failed: {error}")

                if self._reconnect.is_set():        # target changed: no wait
                    continue

                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)
                continue

            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(0.05)
            self._set_state(CONNECTED, "bridge reachable")

            try:
                if self._session(sock):
                    backoff = self.backoff_initial
            except OSError as error:
                detail = f"link lost: {error}"
            else:
                detail = "link lost"
            finally:
                sock.close()

            self._active = {}
            self._fail_pending_and_flush()
            self._set_state(DISCONNECTED, detail)

            if not self._stop.is_set() and not self._reconnect.is_set():
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)

    def _fail_pending_and_flush(self):
        while True:
            try:
                payload, action, _ = self._outgoing.get_nowait()
            except queue.Empty:
                break
            self._result(payload.name, action.name, False, "link lost")

    def _session(self, sock):
        """Run one connection. Returns True once the bridge has answered."""
        parser = FrameParser()
        pending = {}                      # seq -> (kind, payload, action, deadline)
        last_rx = self.clock()
        next_heartbeat = self.clock()
        misses = 0
        got_reply = False

        def next_seq():
            return next(self._seq) % 255 + 1

        while not self._stop.is_set():
            if self._reconnect.is_set():
                raise ConnectionError("target changed")

            now = self.clock()

            while True:
                try:
                    payload, action, param = self._outgoing.get_nowait()
                except queue.Empty:
                    break

                seq = next_seq()
                pending[seq] = ("cmd", payload, action, now + self.reply_timeout)
                sock.sendall(command_frame(seq, payload, action, param).encode())

            if now >= next_heartbeat:
                seq = next_seq()
                pending[seq] = ("hb", None, None, now + self.reply_timeout)
                sock.sendall(heartbeat_frame(seq).encode())
                next_heartbeat = now + self.heartbeat_interval

            try:
                data = sock.recv(4096)
            except socket.timeout:
                data = None

            if data == b"":
                raise ConnectionError("closed by bridge")

            if data:
                last_rx = now

                for frame in parser.feed(data):
                    got_reply = True
                    misses = 0
                    self._handle_frame(frame, pending)

            for seq, (kind, payload, action, deadline) in list(pending.items()):
                if now < deadline:
                    continue

                del pending[seq]

                if kind == "cmd":
                    self._result(payload.name, action.name, False, "timeout")
                else:
                    misses += 1

                    if misses >= self.heartbeat_misses and self.state == ONLINE:
                        self._set_state(CONNECTED, "microcontroller not answering")

            # Silent for several heartbeats: half-open TCP, reconnect.
            if now - last_rx > self.heartbeat_interval * self.heartbeat_misses + self.reply_timeout:
                raise ConnectionError("bridge silent")

        return got_reply

    def _handle_frame(self, frame, pending):
        entry = pending.pop(frame.seq, None)

        if frame.type == MsgType.HEARTBEAT_REPLY:
            try:
                mask, flags = parse_heartbeat_reply(frame)
            except ValueError:
                return

            active = {p.name: bool(mask & (1 << (p - 1))) for p in Payload}
            self._active = active

            self._set_state(ONLINE, "microcontroller answering")
            self.event_bus.publish("payload_status", {
                "active": active,
                "watchdog_tripped": bool(flags & FLAG_WATCHDOG_TRIPPED),
            })
            return

        if entry is None:
            return                                  # late / unsolicited

        kind, payload, action, _ = entry

        if frame.type == MsgType.ACK and kind == "cmd":
            self._result(payload.name, action.name, True, "acknowledged")

        elif frame.type == MsgType.NACK:
            error = None

            try:
                error, _, _ = parse_nack(frame)
                name = Error(error).name
            except (ValueError, KeyError):
                name = "UNKNOWN_ERROR"

            if error == Error.SERIAL_DOWN:
                self._set_state(CONNECTED, "bridge up, microcontroller serial down")

            if kind == "cmd":
                self._result(payload.name, action.name, False, name)
