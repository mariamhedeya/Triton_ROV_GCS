"""GCS camera viewer (R30, R32): receive, decode and publish frames.

Threads (the GUI/main thread never waits on any of them):
  receive : UDP socket -> FrameAssembler -> "latest JPEG" slot per camera.
            A new frame overwrites an undecoded one, so we always decode the
            newest data and never build a backlog.
  decode  : JPEG -> numpy BGR, FPS / latency stats, overlay, publish.
            Also marks cameras offline when frames stop and online again
            when they resume.

Events published:
  camera_frame   {camera_id, frame, fps, latency_ms, timestamp}
  camera_status  {camera_id, online, fps, latency_ms, reason?}
                 sent on every change and once per second.

Latency is approximate: capture-to-publish time measured against the best
(smallest) delay seen since the camera came online, so it works without
synchronised clocks and shows queueing/decode delay, not constant path delay.
"""

import collections
import logging
import socket
import threading
import time

import cv2
import numpy as np

from shared.video_protocol import FrameAssembler
from vehicle.video_overlay import draw_overlay


class _Camera:

    def __init__(self):
        self.online = False
        self.last_frame = None              # monotonic
        self.times = collections.deque()    # decoded-frame times (fps window)
        self.base_offset = None
        self.latency_ms = 0.0
        self.in_flight = 0
        self.frames = 0

    def fps(self, now):
        while self.times and now - self.times[0] > 1.0:
            self.times.popleft()
        return float(len(self.times))


class VideoViewer:

    def __init__(
        self,
        event_bus,
        port=5600,
        bind="0.0.0.0",
        max_cameras=4,
        offline_timeout=2.0,
        overlay=True,
        max_in_flight=2,
        clock=time.monotonic,
        wall_clock=time.time,
    ):
        self.event_bus = event_bus
        self.port, self.bind = port, bind
        self.max_cameras = max_cameras
        self.offline_timeout = offline_timeout
        self.overlay = overlay
        self.max_in_flight = max_in_flight
        self.clock, self.wall = clock, wall_clock
        self.logger = logging.getLogger(__name__)

        self.assembler = FrameAssembler()
        self.cameras = {i: _Camera() for i in range(max_cameras)}
        self.frames_dropped_stale = 0       # replaced before being decoded
        self.frames_dropped_backlog = 0     # consumer (GUI) too slow
        self.decode_errors = 0

        self._cond = threading.Condition()
        self._slots = {}                    # camera -> (jpeg, capture_ts, recv_wall)
        self._stop = threading.Event()
        self._threads = []
        self._sock = None
        self._next_status = 0.0
        self._flight_lock = threading.Lock()

        # Our own delivery callback tells us when the GUI consumed a frame.
        event_bus.subscribe("camera_frame", self._on_delivered)

    # -- lifecycle ------------------------------------------------------

    def start(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self._sock.bind((self.bind, self.port))
        self._sock.settimeout(0.1)
        self.port = self._sock.getsockname()[1]

        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._receive_loop, name="Video-Rx", daemon=True),
            threading.Thread(target=self._decode_loop, name="Video-Decode", daemon=True),
        ]

        for thread in self._threads:
            thread.start()

        self.logger.info("Video viewer listening on UDP %s:%s", self.bind, self.port)

    def stop(self):
        self._stop.set()

        with self._cond:
            self._cond.notify_all()

        for thread in self._threads:
            thread.join(timeout=2)

        if self._sock:
            self._sock.close()

    # -- receive thread ---------------------------------------------------

    def _receive_loop(self):
        while not self._stop.is_set():
            try:
                packet, _ = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break

            done = self.assembler.add(packet)

            if done is None:
                continue

            if done.camera_id >= self.max_cameras:
                continue

            with self._cond:
                if done.camera_id in self._slots:
                    self.frames_dropped_stale += 1      # drop the older frame
                self._slots[done.camera_id] = (
                    done.jpeg, done.capture_time, self.wall()
                )
                self._cond.notify()

    # -- decode thread ----------------------------------------------------

    def _decode_loop(self):
        while not self._stop.is_set():
            with self._cond:
                self._cond.wait_for(
                    lambda: self._slots or self._stop.is_set(), timeout=0.25
                )
                work, self._slots = self._slots, {}

            for camera_id, (jpeg, sent, received) in work.items():
                try:
                    self._process(camera_id, jpeg, sent, received)
                except Exception:
                    self.logger.exception("Frame processing failed")

            self.tick(self.clock())

    def _process(self, camera_id, jpeg, sent, received):
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)

        if frame is None:
            self.decode_errors += 1
            return

        camera = self.cameras[camera_id]
        now = self.clock()

        if not camera.online:
            camera.online = True
            camera.times.clear()
            camera.base_offset = None
            self.logger.info("Camera %d online", camera_id)
            self._publish_status(camera_id, camera, now)

        camera.last_frame = now
        camera.times.append(now)
        camera.frames += 1

        offset = received - sent
        if camera.base_offset is None or offset < camera.base_offset:
            camera.base_offset = offset

        camera.latency_ms = max(0.0, (self.wall() - sent - camera.base_offset) * 1000)
        fps = camera.fps(now)

        if self.overlay:
            draw_overlay(frame, camera_id, fps, camera.latency_ms)

        with self._flight_lock:
            backlog = camera.in_flight >= self.max_in_flight

            if not backlog:
                camera.in_flight += 1

        if backlog:
            self.frames_dropped_backlog += 1        # GUI is behind: drop
            return

        self.event_bus.publish("camera_frame", {
            "camera_id": camera_id,
            "frame": frame,
            "fps": fps,
            "latency_ms": camera.latency_ms,
            "timestamp": self.wall(),
        })

    def _on_delivered(self, data):
        camera = self.cameras.get(data["camera_id"])

        if camera:
            with self._flight_lock:
                camera.in_flight = max(0, camera.in_flight - 1)

    # -- offline detection / status ------------------------------------

    def tick(self, now):
        """Offline detection + 1 Hz status. Called by the decode thread."""
        for camera_id, camera in self.cameras.items():
            if (
                camera.online
                and now - camera.last_frame > self.offline_timeout
            ):
                camera.online = False
                camera.times.clear()
                with self._flight_lock:
                    camera.in_flight = 0
                self.assembler.reset(camera_id)     # streamer may have restarted
                self.logger.warning("Camera %d offline", camera_id)
                self._publish_status(
                    camera_id, camera, now,
                    reason=f"no frames for {self.offline_timeout:.1f}s",
                )

        if now >= self._next_status:
            self._next_status = now + 1.0

            for camera_id, camera in self.cameras.items():
                if camera.frames or camera.online:
                    self._publish_status(camera_id, camera, now)

    def _publish_status(self, camera_id, camera, now, reason=None):
        status = {
            "camera_id": camera_id,
            "online": camera.online,
            "fps": camera.fps(now) if camera.online else 0.0,
            "latency_ms": camera.latency_ms if camera.online else None,
        }

        if reason:
            status["reason"] = reason

        self.event_bus.publish("camera_status", status)
