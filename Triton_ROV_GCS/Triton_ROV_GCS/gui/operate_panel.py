"""Operate tab (R10, R28): flight mode, connection target, payload panel.

Every button publishes the SAME events the keyboard/controller mappings do
("vehicle_action", "payload_action"), so GUI and bindings share one path.
"""

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from core.binding_model import GRIPPERS, MODES, PUMP_NAMES
from gui.widgets import STATE_COLORS, guard_text_entry


class PayloadCard(ttk.LabelFrame):

    def __init__(self, parent, bus, payload):
        super().__init__(parent, text=payload.replace("_", " ").title())
        self.bus, self.payload = bus, payload
        self.key = payload.upper()
        self.is_pump = payload in PUMP_NAMES

        self.state = tk.Label(self, text="unknown", width=10,
                              fg="white", bg=STATE_COLORS["unknown"])
        self.state.grid(row=0, column=0, columnspan=4, sticky="ew", padx=4, pady=3)

        if self.is_pump:
            self.speed = tk.DoubleVar(value=100)
            ttk.Scale(self, from_=0, to=100, variable=self.speed,
                      orient="horizontal").grid(row=1, column=0, columnspan=3,
                                                sticky="ew", padx=4)
            self.speed_text = ttk.Label(self, text="100 %", width=6)
            self.speed_text.grid(row=1, column=3)
            self.speed.trace_add("write", lambda *_: self.speed_text.configure(
                text=f"{int(round(self.speed.get()))} %"))
            commands = ("forward", "reverse", "stop", "toggle")
        else:
            commands = ("open", "close", "stop")

        for i, command in enumerate(commands):
            ttk.Button(self, text=command.capitalize(), width=8,
                       command=lambda c=command: self.send(c)
                       ).grid(row=2, column=i, padx=2, pady=4)

    def send(self, command):
        param = None

        if self.is_pump and command in ("forward", "reverse", "toggle"):
            param = int(round(self.speed.get()))

        self.bus.publish("payload_action", {
            "payload": self.payload, "command": command, "param": param,
        })

    def set_active(self, active):
        if active is None:
            self.state.configure(text="unknown", bg=STATE_COLORS["unknown"])
        elif active:
            self.state.configure(text="ACTIVE", bg=STATE_COLORS["warn"], fg="black")
        else:
            self.state.configure(text="idle", bg=STATE_COLORS["ok"], fg="white")


class OperatePanel(ttk.Frame):

    def __init__(self, parent, system, model, gui_settings):
        super().__init__(parent)
        self.system, self.model, self.bus = system, model, system.event_bus
        self._gui = gui_settings

        # -- flight ------------------------------------------------------
        flight = ttk.LabelFrame(self, text="Vehicle")
        flight.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)

        ttk.Button(flight, text="ARM", width=12, command=self._arm
                   ).grid(row=0, column=0, padx=4, pady=4)
        ttk.Button(flight, text="DISARM", width=12, command=lambda: self._action("disarm")
                   ).grid(row=0, column=1, padx=4, pady=4)

        ttk.Label(flight, text="Flight mode:").grid(row=1, column=0, sticky="e")
        self.mode = tk.StringVar(value=MODES[0])
        ttk.Combobox(flight, textvariable=self.mode, values=list(MODES),
                     state="readonly", width=14).grid(row=1, column=1, pady=4)
        ttk.Button(flight, text="Set mode", command=self._set_mode
                   ).grid(row=1, column=2, padx=4)

        self.flight_text = ttk.Label(flight, text="", wraplength=360)
        self.flight_text.grid(row=2, column=0, columnspan=3, sticky="w", padx=4)

        # -- connection target --------------------------------------------
        target = ttk.LabelFrame(self, text="Connection target")
        target.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)

        self._hosts = {
            f"{t['name']} ({t['host']})": t["host"]
            for t in gui_settings.get("targets", [])
        }
        ttk.Label(target, text="Bottomside host:").grid(row=0, column=0, sticky="e")
        self.host = tk.StringVar(value=system.payload_client.host)
        host_box = ttk.Combobox(target, textvariable=self.host,
                                values=list(self._hosts), width=36)
        host_box.grid(row=0, column=1, padx=4, pady=3)

        ttk.Label(target, text="MAVLink connection:").grid(row=1, column=0, sticky="e")
        self.mavlink = tk.StringVar(value=system.link.connection_string)
        mav_box = ttk.Combobox(target, textvariable=self.mavlink,
                               values=gui_settings.get("mavlink_targets", []),
                               width=36)
        mav_box.grid(row=1, column=1, padx=4, pady=3)
        ttk.Button(target, text="Apply", command=self._apply_target
                   ).grid(row=2, column=1, sticky="e", padx=4, pady=3)

        for box in (host_box, mav_box):
            guard_text_entry(box, system)

        # -- payloads -----------------------------------------------------
        payloads = ttk.LabelFrame(self, text="Payloads")
        payloads.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=6, pady=6)
        self.cards = {}

        for i, name in enumerate(GRIPPERS + PUMP_NAMES):
            card = PayloadCard(payloads, self.bus, name)
            card.grid(row=i // 2, column=i % 2, sticky="nsew", padx=4, pady=4)
            self.cards[card.key] = card

        self.payload_text = ttk.Label(payloads, text="", wraplength=420)
        self.payload_text.grid(row=2, column=0, columnspan=2, sticky="w", padx=4)

        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

    # -- actions ------------------------------------------------------------

    def _action(self, name):
        self.bus.publish("vehicle_action", {"action": name})

    def _arm(self):
        if messagebox.askyesno("Arm vehicle", "Arm the vehicle's thrusters?"):
            self._action("arm")

    def _set_mode(self):
        self.bus.publish("vehicle_action",
                         {"action": "set_mode", "mode": self.mode.get()})

    def _apply_target(self):
        host = self._hosts.get(self.host.get(), self.host.get()).strip()
        connection = self.mavlink.get().strip()

        if host:
            self.system.set_bottomside_host(host)

        if connection and connection != self.system.link.connection_string:
            # reconnect() joins the link thread: keep it off the GUI thread.
            threading.Thread(
                target=self.system.set_vehicle_connection, args=(connection,),
                name="GUI-Reconnect", daemon=True,
            ).start()

    # -- periodic refresh ----------------------------------------------------

    def refresh(self):
        command = self.model.last_command

        if command:
            self.flight_text.configure(
                text=f"Last command: {command['action']} -> "
                     f"{'OK' if command['success'] else 'FAILED'} ({command['detail']})")

        status = self.model.payload

        for key, card in self.cards.items():
            card.set_active(None if status is None else status["active"].get(key))

        result = self.model.last_payload_result

        if result:
            self.payload_text.configure(
                text=f"Last payload command: {result['payload']} {result['action']} "
                     f"-> {'OK' if result['success'] else 'FAILED'} ({result['detail']})")
