"""Admin tab: status, restart a service, reboot, power off (R12, R33, R34).

Calls go through AdminMonitor (a worker thread); results come back as
"admin_result" / "admin_link" events, so the GUI never blocks on the network.
"""

import json
import tkinter as tk
from tkinter import messagebox, ttk


class AdminPanel(ttk.Frame):

    def __init__(self, parent, system):
        super().__init__(parent)
        self.monitor = system.admin_monitor

        if self.monitor is None:
            ttk.Label(self, text="Admin channel is not configured").pack(pady=20)
            return

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=6, pady=6)
        ttk.Button(bar, text="Refresh status",
                   command=lambda: self.monitor.request("status")).pack(side="left")

        ttk.Label(bar, text="  Service:").pack(side="left")
        self.service = tk.StringVar(value="bridge")
        ttk.Combobox(bar, textvariable=self.service, values=["bridge", "camera"],
                     width=10, state="readonly").pack(side="left", padx=4)
        ttk.Button(bar, text="Restart service",
                   command=self._restart).pack(side="left")

        ttk.Button(bar, text="Reboot vehicle PC",
                   command=lambda: self._power("reboot")).pack(side="right", padx=4)
        ttk.Button(bar, text="Power off vehicle PC",
                   command=lambda: self._power("power_off")).pack(side="right")

        self.output = tk.Text(self, height=14, state="disabled", font=("Consolas", 9))
        self.output.pack(fill="both", expand=True, padx=6, pady=6)

        system.event_bus.subscribe("admin_link", self._on_link)
        system.event_bus.subscribe("admin_result", self._on_result)

    def _restart(self):
        self.monitor.request("restart_service", service=self.service.get())

    def _power(self, command):
        if messagebox.askyesno(
            "Confirm", f"Really {command.replace('_', ' ')} the vehicle computer?",
            icon="warning", default="no",
        ):
            self.monitor.request(command)

    def _write(self, text):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("end", text)
        self.output.configure(state="disabled")

    def _on_link(self, data):
        if data["state"] == "online":
            self._write(json.dumps(data["status"], indent=2))
        else:
            self._write(f"Admin server offline: {data['detail']}")

    def _on_result(self, data):
        if data["command"] != "status":
            self._write(f"{data['command']}: "
                        f"{'OK' if data['ok'] else 'FAILED'} - {data['detail']}")
