"""Camera streamer (R29): up to four cameras -> JPEG over UDP (R31).

  python3 -m bottomside.camera_streamer --dest 192.168.2.1:5600 \
      --camera 0=0 --camera 1=/dev/video2 --camera 2=test --fps 20

--camera ID=SOURCE  ID is 0..3. SOURCE is an OpenCV device index, a device
path / URL, or "test" for a synthetic pattern (no hardware needed).
Each camera has its own thread; a camera that disappears is reopened with
back-off without disturbing the others.
"""

import argparse
import logging
import socket
import threading
import time

import cv2
import numpy as np

from shared.video_protocol import fragment_frame

logger = logging.getLogger("camera-streamer")
MAX_CAMERAS = 4


class SyntheticSource:
    """Synthetic moving pattern, one colour per camera."""

    def __init__(self, camera_id, width=640, height=480):
        self.camera_id, self.width, self.height = camera_id, width, height
        self.count = 0

    def open(self):
        return True

    def read(self):
        self.count += 1
        hue = 40 * (self.camera_id + 1)
        frame = np.full((self.height, self.width, 3), (hue, 255 - hue, 128), np.uint8)
        x = (self.count * 8) % self.width
        cv2.rectangle(frame, (x, 0), (x + 40, self.height), (255, 255, 255), -1)
        cv2.putText(frame, f"TEST CAM {self.camera_id}  #{self.count}", (20, 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 3)
        return frame

    def close(self):
        pass


class OpenCVSource:

    def __init__(self, spec):
        self.spec = int(spec) if str(spec).isdigit() else spec
        self.capture = None

    def open(self):
        self.capture = cv2.VideoCapture(self.spec)
        # Small driver buffer: we want the newest frame, not a queue of old ones.
        self.capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return self.capture.isOpened()

    def read(self):
        if self.capture is None:
            return None

        ok, frame = self.capture.read()
        return frame if ok else None

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


def make_source(camera_id, spec):
    return SyntheticSource(camera_id) if spec == "test" else OpenCVSource(spec)


class UdpFrameSender:

    def __init__(self, destination):
        self.destination = destination
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)

    def send(self, camera_id, frame_id, timestamp, jpeg):
        for packet in fragment_frame(camera_id, frame_id, timestamp, jpeg):
            self.sock.sendto(packet, self.destination)

    def close(self):
        self.sock.close()


class CameraWorker(threading.Thread):

    def __init__(self, camera_id, source, sender, fps=20, width=640, quality=70):
        super().__init__(name=f"Camera-{camera_id}", daemon=True)
        self.camera_id, self.source, self.sender = camera_id, source, sender
        self.interval = 1.0 / fps
        self.width, self.quality = width, quality
        self.stop_event = threading.Event()
        self.frames_sent = 0
        # Time-seeded so a restarted streamer's ids are newer than before.
        self.frame_id = int(time.time()) & 0xFFFFFFFF

    def stop(self):
        self.stop_event.set()

    def run(self):
        backoff, failures = 0.5, 0

        while not self.stop_event.is_set():
            if not self.source.open():
                logger.warning("Camera %d: cannot open, retry in %.1fs",
                               self.camera_id, backoff)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, 8.0)
                continue

            logger.info("Camera %d opened", self.camera_id)
            backoff, failures = 0.5, 0
            next_frame = time.monotonic()

            while not self.stop_event.is_set():
                frame = self.source.read()
                captured = time.time()

                if frame is None:
                    failures += 1
                    if failures >= 10:
                        logger.warning("Camera %d lost", self.camera_id)
                        break
                    self.stop_event.wait(0.05)
                    continue

                failures = 0
                self._send(frame, captured)

                next_frame += self.interval
                delay = next_frame - time.monotonic()

                if delay > 0:
                    self.stop_event.wait(delay)
                else:
                    next_frame = time.monotonic()      # behind: don't burst

            self.source.close()

    def _send(self, frame, captured):
        if frame.shape[1] > self.width:
            height = int(frame.shape[0] * self.width / frame.shape[1])
            frame = cv2.resize(frame, (self.width, height))

        ok, jpeg = cv2.imencode(
            ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality]
        )

        if not ok:
            return

        self.frame_id = (self.frame_id + 1) & 0xFFFFFFFF
        self.sender.send(self.camera_id, self.frame_id, captured, jpeg.tobytes())
        self.frames_sent += 1


def parse_camera_args(items):
    cameras = {}

    for item in items:
        camera_id, _, spec = item.partition("=")

        if not camera_id.isdigit() or not spec:
            raise ValueError(f"bad --camera {item!r}, expected ID=SOURCE")

        camera_id = int(camera_id)

        if camera_id >= MAX_CAMERAS or camera_id in cameras:
            raise ValueError(f"camera id must be unique and 0..{MAX_CAMERAS - 1}")

        cameras[camera_id] = spec

    if not cameras or len(cameras) > MAX_CAMERAS:
        raise ValueError(f"give between 1 and {MAX_CAMERAS} cameras")

    return cameras


def main():
    parser = argparse.ArgumentParser(description="Triton camera streamer")
    parser.add_argument("--dest", default="192.168.2.1:5600", help="GCS host:port")
    parser.add_argument("--camera", action="append", required=True,
                        metavar="ID=SOURCE")
    parser.add_argument("--fps", type=float, default=20)
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--quality", type=int, default=70)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s | %(levelname)s | %(message)s")

    try:
        cameras = parse_camera_args(args.camera)
    except ValueError as error:
        parser.error(str(error))

    host, _, port = args.dest.rpartition(":")
    sender = UdpFrameSender((host, int(port)))

    workers = [
        CameraWorker(cid, make_source(cid, spec), sender,
                     args.fps, args.width, args.quality)
        for cid, spec in sorted(cameras.items())
    ]

    for worker in workers:
        worker.start()

    logger.info("Streaming %d camera(s) to %s", len(workers), args.dest)

    try:
        while True:
            time.sleep(5)
            logger.info("frames sent: %s",
                        {w.camera_id: w.frames_sent for w in workers})
    except KeyboardInterrupt:
        pass
    finally:
        for worker in workers:
            worker.stop()
        for worker in workers:
            worker.join(timeout=2)
        sender.close()


if __name__ == "__main__":
    main()
