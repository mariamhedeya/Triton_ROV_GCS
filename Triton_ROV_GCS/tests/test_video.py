import socket
import time

import cv2
import numpy as np
import pytest

from bottomside.camera_streamer import (
    CameraWorker, SyntheticSource, UdpFrameSender, parse_camera_args,
)
from core.event_bus import EventBus
from shared.video_protocol import (
    FrameAssembler, fragment_frame, frame_is_newer, parse_packet,
)
from vehicle.video_overlay import make_offline_frame
from vehicle.video_viewer import VideoViewer


# ---------------- protocol ----------------

def test_fragment_and_reassemble_out_of_order():
    jpeg = bytes(range(256)) * 20
    packets = fragment_frame(1, 10, 123.5, jpeg, max_payload=1000)
    assert len(packets) == 6 and all(len(p) <= 1020 for p in packets)
    asm, done = FrameAssembler(), None
    for p in reversed(packets):
        done = asm.add(p) or done
    assert done.jpeg == jpeg and done.camera_id == 1 and done.capture_time == 123.5


def test_newer_frame_supersedes_incomplete_and_late_packets_dropped():
    asm = FrameAssembler()
    old = fragment_frame(0, 5, 0, b"a" * 3000, 1000)
    new = fragment_frame(0, 6, 0, b"b" * 3000, 1000)
    asm.add(old[0]); asm.add(old[1])
    assert asm.add(new[0]) is None                      # frame 5 abandoned
    assert asm.frames_incomplete == 1
    asm.add(old[2])                                     # late packet ignored
    assert asm.packets_stale == 1
    asm.add(new[1])
    assert asm.add(new[2]).frame_id == 6
    assert asm.add(old[0]) is None                      # already past it


def test_wraparound_and_garbage():
    assert frame_is_newer(1, 0xFFFFFFFF) and not frame_is_newer(0xFFFFFFFF, 1)
    asm = FrameAssembler()
    assert asm.add(b"junk") is None and asm.add(b"TV" + bytes(30)) is None
    assert asm.packets_bad == 2
    assert parse_packet(fragment_frame(2, 1, 0, b"x")[0])[0] == 2


def test_camera_arg_parsing():
    assert parse_camera_args(["0=0", "3=test"]) == {0: "0", 3: "test"}
    for bad in (["4=0"], ["0=a", "0=b"], [], ["x=1"], [f"{i}=t" for i in range(5)]):
        with pytest.raises(ValueError):
            parse_camera_args(bad)


# ---------------- viewer ----------------

def jpeg_of(color, size=(120, 160)):
    frame = np.full((*size, 3), color, np.uint8)
    return cv2.imencode(".jpg", frame)[1].tobytes()


def send(sock, port, cam, fid, jpeg, stamp=None):
    for p in fragment_frame(cam, fid, stamp or time.time(), jpeg, 400):
        sock.sendto(p, ("127.0.0.1", port))


def drain(bus, cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        bus.process_events()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def viewer_env():
    bus = EventBus()
    viewer = VideoViewer(bus, port=0, bind="127.0.0.1", offline_timeout=0.5)
    viewer.start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    yield bus, viewer, sock
    viewer.stop(); sock.close()


def test_viewer_decodes_publishes_and_reports_fps_latency(viewer_env):
    bus, viewer, sock = viewer_env
    frames, statuses = [], []
    bus.subscribe("camera_frame", frames.append)
    bus.subscribe("camera_status", statuses.append)
    for i in range(10):
        send(sock, viewer.port, 2, 100 + i, jpeg_of((0, 200, 0)))
        time.sleep(0.03)
        bus.process_events()                # a GUI consuming frames
    assert drain(bus, lambda: len(frames) >= 5)
    f = frames[-1]
    assert f["camera_id"] == 2 and f["frame"].shape == (120, 160, 3)
    assert f["fps"] > 0 and 0 <= f["latency_ms"] < 500
    assert any(s["camera_id"] == 2 and s["online"] for s in statuses)
    # overlay burned in (top-left no longer pure green)
    assert not (f["frame"][5:30, 5:100] == (0, 200, 0)).all()


def test_offline_detection_and_automatic_recovery_after_restart(viewer_env):
    bus, viewer, sock = viewer_env
    statuses = []
    bus.subscribe("camera_status", statuses.append)
    send(sock, viewer.port, 1, 5_000_000, jpeg_of((10, 10, 10)))
    assert drain(bus, lambda: any(s["online"] for s in statuses))
    assert drain(bus, lambda: any(not s["online"] and s["camera_id"] == 1 for s in statuses), 3)
    assert "no frames" in [s for s in statuses if not s["online"]][0]["reason"]
    # streamer restarted with a LOWER frame id: must still be accepted
    n = len(statuses)
    send(sock, viewer.port, 1, 3, jpeg_of((10, 10, 10)))
    assert drain(bus, lambda: any(s["online"] for s in statuses[n:]))


def test_stale_frames_dropped_not_queued(viewer_env):
    bus, viewer, sock = viewer_env
    # flood without draining the bus (a slow GUI): backlog must stay bounded
    for i in range(60):
        send(sock, viewer.port, 0, 1000 + i, jpeg_of((i, 0, 0)))
        time.sleep(0.005)
    time.sleep(0.5)
    queued = bus.queue.qsize()
    frames = sum(1 for _ in range(queued))
    assert viewer.cameras[0].in_flight <= viewer.max_in_flight
    assert viewer.frames_dropped_backlog + viewer.frames_dropped_stale > 0
    assert frames < 60 + 40            # frame events themselves capped at max_in_flight


def test_out_of_range_camera_ignored(viewer_env):
    bus, viewer, sock = viewer_env
    send(sock, viewer.port, 9, 1, jpeg_of((1, 1, 1)))
    time.sleep(0.3)
    bus.process_events()
    assert all(not c.online for c in viewer.cameras.values())


def test_offline_placeholder_frame():
    assert make_offline_frame(1).shape == (480, 640, 3)


# ---------------- streamer -> viewer end to end ----------------

def test_four_test_cameras_stream_to_viewer():
    bus = EventBus()
    viewer = VideoViewer(bus, port=0, bind="127.0.0.1")
    viewer.start()
    sender = UdpFrameSender(("127.0.0.1", viewer.port))
    workers = [CameraWorker(i, SyntheticSource(i), sender, fps=25, width=320, quality=60) for i in range(4)]
    seen = {}
    bus.subscribe("camera_frame", lambda d: seen.__setitem__(d["camera_id"], d))
    for w in workers:
        w.start()
    try:
        assert drain(bus, lambda: len(seen) == 4, 5)
        assert all(d["frame"].shape[1] == 320 for d in seen.values())
        assert drain(bus, lambda: all(w.frames_sent > 3 for w in workers), 3)
    finally:
        for w in workers:
            w.stop()
        for w in workers:
            w.join(2)
        viewer.stop(); sender.close()
