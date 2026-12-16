"""MNFLTY bridge (R26): network clients <-> microcontroller over PySerial.

Transport: TCP. Payload commands are rare and small but must not be lost or
reordered ("close gripper" then "stop"), and TCP gives ordered delivery,
per-client connection state and a natural multi-client model for free. The
frames carry their own SOF/LEN/CRC so the stream can resynchronise, and the
GCS adds an application heartbeat to detect half-open links quickly.

Multiple clients: every forwarded frame gets a bridge-wide sequence number;
the reply is mapped back to the originating client and its own sequence
number. Unsolicited frames from the MCU are broadcast to every client.

Run on the vehicle computer:
  python3 -m bottomside.mnflty_bridge --serial /dev/ttyACM0 --port 9200 \
      --log-file /var/log/mnflty_bridge.log
"""

import argparse
import itertools
import logging
import socket
import socketserver
import threading
import time
from logging.handlers import RotatingFileHandler

from shared.mnflty_protocol import REPLY_TYPES, Error, FrameParser, nack_frame

logger = logging.getLogger("mnflty-bridge")


# ----------------------------------------------------------------------
# Serial side
# ----------------------------------------------------------------------

def open_serial(port, baud):
    import serial       # imported lazily so the module loads without pyserial
    return serial.Serial(port, baud, timeout=0.1, write_timeout=1.0)


class SerialLink:
    """Owns the serial port: reads in a thread and reconnects on failure."""

    def __init__(
        self,
        port,
        baud,
        on_frame,
        serial_factory=open_serial,
        settle_time=2.0,
        backoff_initial=0.5,
        backoff_max=5.0,
    ):
        self.port, self.baud = port, baud
        self.on_frame = on_frame
        self._factory = serial_factory
        self.settle_time = settle_time
        self.backoff_initial, self.backoff_max = backoff_initial, backoff_max

        self._serial = None
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.parser = FrameParser()

    @property
    def connected(self):
        return self._serial is not None

    def start(self):
        self._thread = threading.Thread(
            target=self._run, name="MNFLTY-Serial", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()

        if self._thread:
            self._thread.join(timeout=3)

    def write(self, data):
        with self._write_lock:
            if self._serial is None:
                return False

            try:
                self._serial.write(data)
                return True
            except Exception as error:
                logger.error("Serial write failed: %s", error)
                self._drop()
                return False

    def _drop(self):
        serial_port, self._serial = self._serial, None

        if serial_port is not None:
            try:
                serial_port.close()
            except Exception:
                pass

    def _run(self):
        backoff = self.backoff_initial

        while not self._stop.is_set():
            try:
                port = self._factory(self.port, self.baud)
            except Exception as error:
                logger.warning(
                    "Serial %s unavailable (%s); retry in %.1fs",
                    self.port, error, backoff,
                )
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)
                continue

            self._stop.wait(self.settle_time)       # Arduino resets on open
            self.parser = FrameParser()
            self._serial = port
            backoff = self.backoff_initial
            logger.info("Serial connected: %s @ %s", self.port, self.baud)

            try:
                while not self._stop.is_set() and self._serial is port:
                    data = port.read(256)

                    if data:
                        for frame in self.parser.feed(data):
                            self.on_frame(frame)
            except Exception as error:
                logger.error("Serial read failed: %s", error)

            with self._write_lock:
                if self._serial is port:
                    self._drop()

            if not self._stop.is_set():
                logger.warning("Serial disconnected; reconnecting")

        with self._write_lock:
            self._drop()


# ----------------------------------------------------------------------
# Routing (independent of sockets and serial, so easy to test)
# ----------------------------------------------------------------------

class Bridge:

    def __init__(self, serial_link, reply_timeout=2.0, clock=time.monotonic):
        self.serial = serial_link
        self.reply_timeout = reply_timeout
        self.clock = clock

        self._lock = threading.Lock()
        self._clients = {}      # client_id -> send(bytes) callable
        self._pending = {}      # bridge_seq -> (client_id, client_seq, time)
        self._next_seq = itertools.count(1)

    def add_client(self, client_id, send):
        with self._lock:
            self._clients[client_id] = send

        logger.info("Client connected: %s (%d total)", client_id, len(self._clients))

    def remove_client(self, client_id):
        with self._lock:
            self._clients.pop(client_id, None)
            self._pending = {
                seq: entry for seq, entry in self._pending.items()
                if entry[0] != client_id
            }

        logger.info("Client disconnected: %s", client_id)

    @property
    def client_count(self):
        return len(self._clients)

    def _new_seq(self):
        for _ in range(255):
            seq = next(self._next_seq) % 255 + 1            # 1..255, never 0
            if seq not in self._pending:
                return seq
        return None

    def from_client(self, client_id, frame):
        logger.info("RX %s <- %s", client_id, frame.describe())

        with self._lock:
            now = self.clock()
            self._pending = {
                seq: e for seq, e in self._pending.items()
                if now - e[2] < self.reply_timeout
            }

            seq = self._new_seq() if self.serial.connected else None

            if seq is not None:
                self._pending[seq] = (client_id, frame.seq, now)

        if seq is None:
            self._send_to(client_id, nack_frame(frame.seq, Error.SERIAL_DOWN))
            return

        if not self.serial.write(frame.with_seq(seq).encode()):
            with self._lock:
                self._pending.pop(seq, None)
            self._send_to(client_id, nack_frame(frame.seq, Error.SERIAL_DOWN))
            return

        logger.info("TX serial -> %s (bridge seq %d)", frame.describe(), seq)

    def from_serial(self, frame):
        logger.info("RX serial <- %s", frame.describe())

        if frame.type in REPLY_TYPES and frame.seq != 0:
            with self._lock:
                entry = self._pending.pop(frame.seq, None)

            if entry is None:
                logger.warning("Unmatched reply dropped: %s", frame.describe())
                return

            client_id, client_seq, _ = entry
            self._send_to(client_id, frame.with_seq(client_seq))
        else:
            self._broadcast(frame)      # seq 0 errors and unsolicited frames

    def _send_to(self, client_id, frame):
        send = self._clients.get(client_id)

        if send is None:
            return

        logger.info("TX %s -> %s", client_id, frame.describe())

        try:
            send(frame.encode())
        except OSError as error:
            logger.warning("Send to %s failed: %s", client_id, error)

    def _broadcast(self, frame):
        for client_id in list(self._clients):
            self._send_to(client_id, frame)


# ----------------------------------------------------------------------
# Network side (TCP)
# ----------------------------------------------------------------------

class _ClientHandler(socketserver.BaseRequestHandler):

    def handle(self):
        bridge = self.server.bridge
        sock = self.request
        client_id = "%s:%s" % self.client_address
        send_lock = threading.Lock()

        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(self.server.client_idle_timeout)

        def send(data):
            with send_lock:
                sock.sendall(data)

        bridge.add_client(client_id, send)
        self.server.track(sock, True)
        parser = FrameParser()

        try:
            while True:
                data = sock.recv(1024)

                if not data:
                    break

                for frame in parser.feed(data):
                    bridge.from_client(client_id, frame)

        except socket.timeout:
            logger.warning("Client %s idle too long, dropping", client_id)
        except OSError as error:
            logger.info("Client %s error: %s", client_id, error)
        finally:
            self.server.track(sock, False)
            bridge.remove_client(client_id)


class BridgeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, bridge, client_idle_timeout=10.0):
        super().__init__(address, _ClientHandler)
        self.bridge = bridge
        self.client_idle_timeout = client_idle_timeout
        self._connections = set()
        self._connections_lock = threading.Lock()

    def track(self, sock, add):
        with self._connections_lock:
            (self._connections.add if add else self._connections.discard)(sock)

    def close_all(self):
        """Drop every client connection (used on shutdown)."""
        with self._connections_lock:
            connections = list(self._connections)

        for sock in connections:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def setup_logging(log_file=None):
    handlers = [logging.StreamHandler()]

    if log_file:
        handlers.append(
            RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=3)
        )

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=handlers,
    )


def main():
    parser = argparse.ArgumentParser(description="MNFLTY payload bridge")
    parser.add_argument("--serial", required=True, help="e.g. /dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9200)
    parser.add_argument("--log-file")
    parser.add_argument("--settle", type=float, default=2.0,
                        help="seconds to wait after opening serial (Arduino reset)")
    args = parser.parse_args()

    setup_logging(args.log_file)

    holder = {}
    link = SerialLink(
        args.serial, args.baud,
        on_frame=lambda frame: holder["bridge"].from_serial(frame),
        settle_time=args.settle,
    )
    bridge = holder["bridge"] = Bridge(link)

    link.start()

    with BridgeServer((args.host, args.port), bridge) as server:
        logger.info("MNFLTY bridge listening on %s:%s", args.host, args.port)

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.close_all()
            link.stop()


if __name__ == "__main__":
    main()
