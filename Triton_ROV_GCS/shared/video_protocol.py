"""Camera stream protocol (R31): JPEG frames fragmented over UDP.

Packet (big-endian), 20-byte header + up to MAX_PAYLOAD bytes of JPEG:

    magic "TV" | camera_id u8 | flags u8 | frame_id u32 |
    capture_time f64 (sender time.time()) | frag_index u16 | frag_count u16

The assembler keeps only the NEWEST in-progress frame per camera, so a
lost packet costs one frame and never adds latency.
"""

import struct
import threading
from dataclasses import dataclass

MAGIC = b"TV"
HEADER = struct.Struct(">2sBBIdHH")
MAX_PAYLOAD = 1200                      # keeps packets under a 1500 MTU


@dataclass(frozen=True)
class CompletedFrame:
    camera_id: int
    frame_id: int
    capture_time: float
    jpeg: bytes


def fragment_frame(camera_id, frame_id, capture_time, jpeg, max_payload=MAX_PAYLOAD):
    count = max(1, -(-len(jpeg) // max_payload))

    if count > 0xFFFF:
        raise ValueError("frame too large")

    return [
        HEADER.pack(MAGIC, camera_id, 0, frame_id & 0xFFFFFFFF,
                    capture_time, index, count)
        + jpeg[index * max_payload:(index + 1) * max_payload]
        for index in range(count)
    ]


def parse_packet(packet):
    """Return (camera_id, frame_id, capture_time, index, count, payload) or None."""
    if len(packet) < HEADER.size:
        return None

    magic, camera, _flags, frame_id, stamp, index, count = HEADER.unpack_from(packet)

    if magic != MAGIC or count == 0 or index >= count:
        return None

    return camera, frame_id, stamp, index, count, packet[HEADER.size:]


def frame_is_newer(a, b):
    """True if uint32 frame id a is newer than b (wrap-around safe)."""
    return a != b and ((a - b) & 0xFFFFFFFF) < 0x80000000


class FrameAssembler:

    def __init__(self):
        self._lock = threading.Lock()
        self._current = {}      # camera -> [frame_id, stamp, count, parts{}]
        self._last_done = {}    # camera -> last delivered frame_id
        self.frames_incomplete = 0
        self.packets_stale = 0
        self.packets_bad = 0

    def reset(self, camera_id):
        """Forget a camera (used after it went offline: streamer restarted)."""
        with self._lock:
            self._current.pop(camera_id, None)
            self._last_done.pop(camera_id, None)

    def add(self, packet):
        parsed = parse_packet(packet)

        if parsed is None:
            self.packets_bad += 1
            return None

        camera, frame_id, stamp, index, count, payload = parsed

        with self._lock:
            last = self._last_done.get(camera)

            if last is not None and not frame_is_newer(frame_id, last):
                self.packets_stale += 1
                return None

            current = self._current.get(camera)

            if current is None or frame_is_newer(frame_id, current[0]):
                if current is not None:
                    self.frames_incomplete += 1     # superseded before finishing

                current = [frame_id, stamp, count, {}]
                self._current[camera] = current

            elif frame_id != current[0] or count != current[2]:
                self.packets_stale += 1             # older frame's late packet
                return None

            current[3][index] = payload

            if len(current[3]) < count:
                return None

            jpeg = b"".join(current[3][i] for i in range(count))
            self._last_done[camera] = frame_id
            del self._current[camera]

        return CompletedFrame(camera, frame_id, stamp, jpeg)
