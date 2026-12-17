import numpy as np

from gui.camera_state import FeedTracker, frame_to_ppm


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_missing_stale_and_offline_feeds_show_the_placeholder():       # R11
    clock = Clock()
    tracker = FeedTracker(range(4), stale_timeout=1.0, clock=clock)
    assert not any(tracker.is_live(i) for i in range(4))                # never seen
    tracker.on_frame(0); tracker.on_frame(1)
    assert tracker.is_live(0) and tracker.is_live(1) and not tracker.is_live(2)
    clock.t = 0.9
    assert tracker.is_live(0)
    clock.t = 1.1
    assert not tracker.is_live(0)                                       # frozen -> offline
    tracker.on_frame(0)
    assert tracker.is_live(0)                                           # recovers by itself
    tracker.on_status(0, False)
    assert not tracker.is_live(0)                                       # viewer says offline
    tracker.on_frame(7); tracker.on_status(7, True)                     # unknown ids ignored
    assert not tracker.is_live(7)


def test_frame_to_ppm_scales_to_fit_and_swaps_to_rgb():
    frame = np.zeros((480, 640, 3), np.uint8)
    frame[:, :] = (255, 0, 0)                                           # BGR blue
    data, w, h = frame_to_ppm(frame, 320, 320)
    assert (w, h) == (320, 240)
    header = f"P6 {w} {h} 255\n".encode()
    assert data.startswith(header) and len(data) == len(header) + w * h * 3
    assert tuple(data[len(header):len(header) + 3]) == (0, 0, 255)      # RGB blue
    _, w2, h2 = frame_to_ppm(frame, 1280, 480)
    assert (w2, h2) == (640, 480)
