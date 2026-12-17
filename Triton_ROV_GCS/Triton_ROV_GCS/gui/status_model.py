"""Status model (R12): turns bus events into link rows, vehicle text and alerts.

Pure Python, no Tk. The GUI status panel only renders what this returns.
"""

from dataclasses import dataclass

OK, WARN, DOWN, UNKNOWN = "ok", "warn", "down", "unknown"
CRITICAL, WARNING = "critical", "warning"

LINK_BOTTOMSIDE = "Topside <-> Bottomside"
LINK_MAVLINK = "MAVLink"
LINK_MNFLTY = "MNFLTY payloads"
LINK_CAMERAS = "Cameras"
LINK_ADMIN = "Admin"


@dataclass(frozen=True)
class LinkRow:
    name: str
    state: str
    detail: str


@dataclass(frozen=True)
class Alert:
    id: str
    level: str
    message: str


class StatusModel:

    def __init__(self, battery_warn_pct=30.0, battery_critical_pct=15.0):
        self.battery_warn_pct = battery_warn_pct
        self.battery_critical_pct = battery_critical_pct

        self.mavlink = None
        self.telemetry = None
        self.payload_link = None
        self.payload = None
        self.admin = None
        self.cameras = {}               # camera id -> last camera_status
        self.failsafes = {}             # alert id -> Alert from the vehicle link
        self.last_command = None
        self.last_payload_result = None

    def subscribe(self, bus):
        bus.subscribe("link_status", self.on_link_status)
        bus.subscribe("telemetry", self.on_telemetry)
        bus.subscribe("payload_link", self.on_payload_link)
        bus.subscribe("payload_status", self.on_payload_status)
        bus.subscribe("camera_status", self.on_camera_status)
        bus.subscribe("admin_link", self.on_admin_link)
        bus.subscribe("alert", self.on_alert)
        bus.subscribe("command_result", self.on_command_result)
        bus.subscribe("payload_result", self.on_payload_result)

    # -- event handlers -----------------------------------------------------

    def on_link_status(self, data):
        self.mavlink = data

    def on_telemetry(self, data):
        self.telemetry = data

    def on_payload_link(self, data):
        self.payload_link = data

    def on_payload_status(self, data):
        self.payload = data

    def on_camera_status(self, data):
        self.cameras[data["camera_id"]] = data

    def on_admin_link(self, data):
        self.admin = data

    def on_command_result(self, data):
        self.last_command = data

    def on_payload_result(self, data):
        self.last_payload_result = data

    def on_alert(self, data):
        if data.get("active"):
            self.failsafes[data["id"]] = Alert(
                data["id"], data.get("level", CRITICAL), data["message"]
            )
        else:
            self.failsafes.pop(data["id"], None)

    # -- links --------------------------------------------------------------

    def links(self):
        return [
            self._bottomside_row(),
            self._mavlink_row(),
            self._mnflty_row(),
            self._camera_row(),
            self._admin_row(),
        ]

    def _bottomside_row(self):
        payload_state = (self.payload_link or {}).get("state")
        admin_state = (self.admin or {}).get("state")

        if payload_state in ("connected", "online") or admin_state == "online":
            return LinkRow(LINK_BOTTOMSIDE, OK, "bottomside reachable")

        if payload_state in (None, "connecting") and admin_state is None:
            return LinkRow(LINK_BOTTOMSIDE, UNKNOWN, "connecting...")

        return LinkRow(LINK_BOTTOMSIDE, DOWN, "bottomside not answering")

    def _mavlink_row(self):
        link = self.mavlink

        if link is None:
            return LinkRow(LINK_MAVLINK, UNKNOWN, "waiting for data")

        if link.get("connected"):
            age = link.get("heartbeat_age")
            age_text = "" if age is None else f", heartbeat {age:.1f}s ago"
            return LinkRow(LINK_MAVLINK, OK,
                           f"system {link.get('system_id')}{age_text}")

        return LinkRow(LINK_MAVLINK, DOWN, "no heartbeat")

    def _mnflty_row(self):
        link = self.payload_link or {}
        state = link.get("state")
        detail = link.get("detail") or state or "starting"

        if state == "online":
            return LinkRow(LINK_MNFLTY, OK, "microcontroller answering")

        if state == "connected":
            return LinkRow(LINK_MNFLTY, WARN, detail)

        if state == "disconnected":
            return LinkRow(LINK_MNFLTY, DOWN, detail)

        return LinkRow(LINK_MNFLTY, UNKNOWN, detail)

    def _camera_row(self):
        if not self.cameras:
            return LinkRow(LINK_CAMERAS, UNKNOWN, "no streams received")

        online = sorted(i for i, c in self.cameras.items() if c["online"])
        total = len(self.cameras)
        detail = f"{len(online)}/{total} online"

        if len(online) == total:
            return LinkRow(LINK_CAMERAS, OK, detail)

        if online:
            return LinkRow(LINK_CAMERAS, WARN, detail)

        return LinkRow(LINK_CAMERAS, DOWN, detail)

    def _admin_row(self):
        admin = self.admin

        if admin is None:
            return LinkRow(LINK_ADMIN, UNKNOWN, "not polled yet")

        if admin.get("state") == "online":
            return LinkRow(LINK_ADMIN, OK, "answering")

        return LinkRow(LINK_ADMIN, DOWN, admin.get("detail") or "offline")

    # -- vehicle ------------------------------------------------------------

    def vehicle(self):
        t = self.telemetry or {}

        def number(key, fmt):
            value = t.get(key)
            return None if value is None else fmt.format(value)

        armed = t.get("armed")
        armed_text = "-" if armed is None else ("ARMED" if armed else "disarmed")

        attitude = [
            part for part in (
                number("roll_deg", "roll {:+.0f}\u00b0"),
                number("pitch_deg", "pitch {:+.0f}\u00b0"),
                number("heading_deg", "heading {:.0f}\u00b0"),
            ) if part
        ]

        battery = [
            part for part in (
                number("battery_v", "{:.1f} V"),
                number("battery_pct", "{:.0f} %"),
                number("battery_a", "{:.1f} A"),
            ) if part
        ]

        return {
            "armed": armed_text,
            "armed_flag": armed,
            "mode": t.get("mode") or "-",
            "depth": number("depth_m", "{:.2f} m") or "n/a",
            "attitude": "  ".join(attitude) or "n/a",
            "battery": "  ".join(battery) or "n/a",
        }

    # -- alerts -------------------------------------------------------------

    def alerts(self):
        found = dict(self.failsafes)
        rows = {row.name: row for row in self.links()}

        def add(alert_id, level, message):
            found.setdefault(alert_id, Alert(alert_id, level, message))

        if rows[LINK_MAVLINK].state == DOWN:
            add("link_mavlink", CRITICAL, "MAVLink link down: no heartbeat")

        if rows[LINK_BOTTOMSIDE].state == DOWN:
            add("link_bottomside", CRITICAL,
                "Bottomside not answering (payload bridge and admin server)")

        if rows[LINK_MNFLTY].state == DOWN:
            add("link_mnflty", WARNING,
                f"Payload link down: {rows[LINK_MNFLTY].detail}")
        elif rows[LINK_MNFLTY].state == WARN:
            add("link_mnflty", WARNING,
                f"Payload microcontroller offline: {rows[LINK_MNFLTY].detail}")

        if rows[LINK_ADMIN].state == DOWN:
            add("link_admin", WARNING, "Admin server not answering")

        for camera_id, status in sorted(self.cameras.items()):
            if not status["online"]:
                add(f"camera_{camera_id}", WARNING,
                    f"Camera {camera_id} offline")

        if (self.payload or {}).get("watchdog_tripped"):
            add("payload_watchdog", CRITICAL,
                "Payload watchdog stopped the payloads")

        pct = (self.telemetry or {}).get("battery_pct")

        if pct is not None:
            if pct <= self.battery_critical_pct:
                add("battery", CRITICAL, f"Battery critical: {pct:.0f} %")
            elif pct <= self.battery_warn_pct:
                add("battery", WARNING, f"Battery low: {pct:.0f} %")

        rank = {CRITICAL: 0, WARNING: 1}
        return sorted(found.values(), key=lambda a: (rank.get(a.level, 2), a.id))
