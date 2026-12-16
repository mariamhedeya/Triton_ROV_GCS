"""Overlay drawing for camera frames (R32)."""

import cv2
import numpy as np


def _text(frame, text, origin, color):
    cv2.putText(frame, text, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(frame, text, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                color, 1, cv2.LINE_AA)


def draw_overlay(frame, camera_id, fps, latency_ms):
    """Burn 'CAM n  fps  latency' into the top-left corner (in place)."""
    _text(frame, f"CAM {camera_id}  {fps:4.1f} FPS  ~{latency_ms:3.0f} ms",
          (10, 25), (255, 255, 255))
    return frame


def make_offline_frame(camera_id, width=640, height=480):
    """Placeholder the GUI can show while a camera is offline."""
    frame = np.zeros((height, width, 3), np.uint8)
    _text(frame, f"CAM {camera_id}  OFFLINE - NO SIGNAL",
          (width // 2 - 140, height // 2), (0, 0, 255))
    return frame
