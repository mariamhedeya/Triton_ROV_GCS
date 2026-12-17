"""Status panel (R12): link health, vehicle state and visible alerts."""

import tkinter as tk
from tkinter import ttk

from gui.status_model import CRITICAL
from gui.widgets import STATE_COLORS


class StatusPanel(ttk.LabelFrame):

    VEHICLE_FIELDS = (
        ("armed", "Armed"), ("mode", "Mode"), ("depth", "Depth"),
        ("attitude", "Attitude"), ("battery", "Battery"),
    )

    def __init__(self, parent, model):
        super().__init__(parent, text="Status")
        self.model = model
        self._link_widgets = {}

        links = ttk.Frame(self)
        links.grid(row=0, column=0, sticky="nw", padx=8, pady=2)
        vehicle = ttk.Frame(self)
        vehicle.grid(row=0, column=1, sticky="nw", padx=24, pady=2)

        for i, (key, title) in enumerate(self.VEHICLE_FIELDS):
            ttk.Label(vehicle, text=f"{title}:").grid(row=i, column=0, sticky="w")
            value = ttk.Label(vehicle, text="-", width=38)
            value.grid(row=i, column=1, sticky="w", padx=6)
            setattr(self, f"_v_{key}", value)

        self._links_frame = links
        self.alert_label = tk.Label(self, anchor="w", justify="left",
                                    font=("Segoe UI", 10, "bold"), padx=8, pady=3)
        self.alert_label.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.columnconfigure(1, weight=1)
        self.refresh()

    def refresh(self):
        for i, row in enumerate(self.model.links()):
            widgets = self._link_widgets.get(row.name)

            if widgets is None:
                dot = tk.Label(self._links_frame, text="\u25cf", font=("Segoe UI", 12))
                name = ttk.Label(self._links_frame, text=row.name, width=22)
                detail = ttk.Label(self._links_frame, width=44)
                dot.grid(row=i, column=0)
                name.grid(row=i, column=1, sticky="w")
                detail.grid(row=i, column=2, sticky="w")
                widgets = self._link_widgets[row.name] = (dot, detail)

            widgets[0].configure(fg=STATE_COLORS[row.state])
            widgets[1].configure(text=row.detail)

        vehicle = self.model.vehicle()

        for key, _ in self.VEHICLE_FIELDS:
            getattr(self, f"_v_{key}").configure(text=vehicle[key])

        alerts = self.model.alerts()

        if not alerts:
            self.alert_label.configure(text="No alerts", bg="#1e8449", fg="white")
            return

        critical = any(a.level == CRITICAL for a in alerts)
        self.alert_label.configure(
            text="\n".join(f"\u26a0 {a.level.upper()}: {a.message}" for a in alerts),
            bg="#c0392b" if critical else "#d68910",
            fg="white",
        )
