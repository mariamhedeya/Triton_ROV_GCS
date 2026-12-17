"""Camera feed bookkeeping and frame conversion (R11). No Tk imports."""

import time

import cv2


class FeedTracker:
    """Decides whether a camera cell shows video or 'Camera Offline'.

    A feed is live only if it is not flagged offline AND a frame arrived
    within ``stale_timeout`` seconds, so a frozen stream is replaced by the
    placeholder even before the viewer's own offline detection reports it.
    """

    def __init__(self, camera_ids, stale_timeout=1.0, clock=time.monotonic):
        self.stale_timeout = stale_timeout
        self.clock = clock
        self._last_frame = {i: None for i in camera_ids}
        self._online = {i: False for i in camera_ids}

    def on_frame(self, camera_id):
        if camera_id in self._last_frame:
            self._last_frame[camera_id] = self.clock()
            self._online[camera_id] = True

    def on_status(self, camera_id, online):
        if camera_id in self._online and not online:
            self._online[camera_id] = False

    def is_live(self, camera_id):
        last = self._last_frame.get(camera_id)

        return (
            last is not None
            and self._online.get(camera_id, False)
            and self.clock() - last <= self.stale_timeout
        )


def frame_to_ppm(frame, max_width, max_height):
    """BGR numpy frame -> (PPM bytes, width, height), scaled to fit.

    Tk's PhotoImage reads PPM natively, so no PNG/JPEG encode is needed.
    """
    height, width = frame.shape[:2]
    scale = min(max_width / width, max_height / height)
    new_width, new_height = max(1, int(width * scale)), max(1, int(height * scale))

    if (new_width, new_height) != (width, height):
        frame = cv2.resize(
            frame, (new_width, new_height),
            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
        )

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    header = f"P6 {new_width} {new_height} 255\n".encode()

    return header + rgb.tobytes(), new_width, new_height
