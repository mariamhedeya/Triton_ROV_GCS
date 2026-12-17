"""Camera grid (R11): default 2x2, 'Camera Offline' for missing/stale feeds."""

import tkinter as tk
from tkinter import ttk

from gui.camera_state import FeedTracker, frame_to_ppm

OFFLINE_BG, OFFLINE_FG = "#202020", "#ff6b6b"


class CameraGrid(ttk.Frame):

    def __init__(self, parent, bus, rows=2, cols=2, max_cameras=4,
                 stale_timeout=1.0):
        super().__init__(parent)
        count = min(rows * cols, max_cameras)
        self.tracker = FeedTracker(range(count), stale_timeout)
        self._cells = {}

        for i in range(count):
            row, col = divmod(i, cols)

            # Fixed-size container: the image must not resize the grid.
            frame = tk.Frame(self, width=1, height=1, bg=OFFLINE_BG)
            frame.grid(row=row, column=col, sticky="nsew", padx=2, pady=2)
            frame.grid_propagate(False)
            frame.pack_propagate(False)

            label = tk.Label(frame, bg=OFFLINE_BG, fg=OFFLINE_FG,
                             font=("Segoe UI", 16, "bold"))
            label.pack(fill="both", expand=True)

            self._cells[i] = {"frame": frame, "label": label,
                              "photo": None, "live": None}
            self._show_offline(i)

        for r in range(rows):
            self.rowconfigure(r, weight=1, uniform="cam")

        for c in range(cols):
            self.columnconfigure(c, weight=1, uniform="cam")

        bus.subscribe("camera_frame", self._on_frame)
        bus.subscribe("camera_status", self._on_status)

    def _show_offline(self, camera_id):
        cell = self._cells[camera_id]

        if cell["live"] is False:
            return

        cell["live"] = False
        cell["photo"] = None
        cell["label"].configure(image="", text=f"CAM {camera_id}\nCamera Offline")

    def _on_frame(self, data):
        camera_id = data["camera_id"]
        cell = self._cells.get(camera_id)

        if cell is None:
            return

        self.tracker.on_frame(camera_id)
        width = cell["frame"].winfo_width()
        height = cell["frame"].winfo_height()

        if width < 50 or height < 50:           # not laid out yet
            width, height = 320, 240

        ppm, _, _ = frame_to_ppm(data["frame"], width, height)

        try:
            photo = tk.PhotoImage(data=ppm, format="PPM")
        except tk.TclError:
            return

        cell["photo"] = photo                   # keep a reference
        cell["live"] = True
        cell["label"].configure(image=photo, text="")

    def _on_status(self, data):
        self.tracker.on_status(data["camera_id"], data["online"])

        if not data["online"] and data["camera_id"] in self._cells:
            self._show_offline(data["camera_id"])

    def tick(self):
        """Replace stale (frozen) feeds with the placeholder."""
        for camera_id in self._cells:
            if not self.tracker.is_live(camera_id):
                self._show_offline(camera_id)
