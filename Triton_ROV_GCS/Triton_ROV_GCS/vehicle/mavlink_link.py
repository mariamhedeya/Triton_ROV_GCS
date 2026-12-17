"""MAVLink link to the flight controller through MAVProxy (R20-R24).

One background thread owns the pymavlink connection. It receives messages,
sends MANUAL_CONTROL at a fixed rate, runs arm/disarm/mode requests and
applies the failsafe. Everything else talks to it through the event bus,
so the rest of the GCS never touches the socket.

Events published:
  link_status     {connected, heartbeat_age, system_id}
  telemetry       {armed, mode, depth_m, altitude_m, heading_deg,
                   roll_deg, pitch_deg, battery_v, battery_pct, battery_a,
                   timestamp}
  command_result  {action, success, detail, timestamp}
  alert           {id, active, level, message}

Phase 4 additions: attitude and battery telemetry (R12) and reconnect(),
used by the GUI to change the connection target.
"""

import logging
import math
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

from pymavlink import mavutil

from vehicle.failsafe import FAILSAFE_MESSAGES, Failsafe
from vehicle.motion import NEUTRAL, MotionCommand

mavlink = mavutil.mavlink

ARMED_FLAG = mavlink.MAV_MODE_FLAG_SAFETY_ARMED
CUSTOM_MODE_FLAG = mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED


@dataclass
class PendingCommand:
    action: str
    command: int
    params: tuple
    is_done: Callable[[], bool]   # heartbeat-based confirmation
    retries_left: int
    deadline: float = 0.0


class MavlinkLink:

    STATUS_PERIOD = 0.2
    HEARTBEAT_PERIOD = 1.0
    NEUTRAL_BURST = 5

    def __init__(
        self,
        event_bus,
        connection_string="udpin:0.0.0.0:14550",
        source_system=255,
        manual_control_rate=20.0,
        heartbeat_timeout=3.0,
        input_timeout=0.5,
        command_timeout=3.0,
        command_retries=2,
        connection_factory=None,
        clock=time.monotonic,
    ):
        self.event_bus = event_bus
        self.connection_string = connection_string
        self.source_system = source_system
        self.command_timeout = command_timeout
        self.command_retries = command_retries
        self.heartbeat_timeout = heartbeat_timeout
        self.clock = clock
        self.logger = logging.getLogger(__name__)

        self._factory = connection_factory or (
            lambda url: mavutil.mavlink_connection(
                url, source_system=self.source_system
            )
        )
        self._motion_interval = 1.0 / manual_control_rate

        self.failsafe = Failsafe(heartbeat_timeout, input_timeout)
        self.active_failsafes = set()

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._requests = queue.Queue()
        self._pending = None
        self._motion = NEUTRAL
        self._last_input = None

        self._reset_vehicle_state()

        self._next_motion = 0.0
        self._next_status = 0.0
        self._next_gcs_heartbeat = 0.0

    def _reset_vehicle_state(self):
        self.master = None
        self.target_system = None
        self.target_component = None
        self.last_heartbeat = None
        self.armed = None
        self.mode = None
        self.depth_m = None
        self.altitude_m = None
        self.heading_deg = None
        self.roll_deg = None
        self.pitch_deg = None
        self.battery_v = None
        self.battery_pct = None
        self.battery_a = None

    # ------------------------------------------------------------------
    # Public API (called from the main thread)
    # ------------------------------------------------------------------

    def start(self):
        if self._thread is not None:
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="ROV-MAVLink-Thread", daemon=True
        )
        self._thread.start()
        self.logger.info("MAVLink link starting: %s", self.connection_string)

    def stop(self):
        self._stop.set()

        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

        self.logger.info("MAVLink link stopped")

    def reconnect(self, connection_string=None):
        """Restart the link, optionally on a new endpoint (GUI target
        selector). Blocks briefly while the old thread shuts down, so call
        it from a worker thread, not from GUI code."""
        self.stop()

        if connection_string:
            self.connection_string = connection_string

        self._reset_vehicle_state()
        self._pending = None
        self.active_failsafes = set()
        self._next_motion = self._next_status = self._next_gcs_heartbeat = 0.0

        while True:                                  # drop stale requests
            try:
                self._requests.get_nowait()
            except queue.Empty:
                break

        self.start()

    def set_motion(self, motion):
        """Store the latest input. Accepts a MotionCommand or a dict."""
        if isinstance(motion, dict):
            motion = MotionCommand(
                surge=motion.get("surge", 0.0),
                sway=motion.get("sway", 0.0),
                heave=motion.get("heave", 0.0),
                yaw=motion.get("yaw", 0.0),
            )

        with self._lock:
            self._motion = motion
            self._last_input = self.clock()

    def request_arm(self):
        self._requests.put({"kind": "arm"})

    def request_disarm(self):
        self._requests.put({"kind": "disarm"})

    def request_mode(self, mode_name):
        self._requests.put({"kind": "mode", "mode": mode_name})

    def handle_action(self, data):
        """Event-bus callback for "vehicle_action" events."""
        action = data.get("action")

        if action == "arm":
            self.request_arm()
        elif action == "disarm":
            self.request_disarm()
        elif action == "set_mode":
            self.request_mode(data["mode"])
        else:
            self.logger.warning("Unknown vehicle action: %s", action)

    # ------------------------------------------------------------------
    # Link thread
    # ------------------------------------------------------------------

    def _run(self):
        try:
            if not self._connect():
                return

            while not self._stop.is_set():
                try:
                    self._tick()
                except Exception:
                    self.logger.exception("MAVLink tick failed")

                self._stop.wait(0.002)

        except Exception:
            self.logger.exception("MAVLink thread failed")

        finally:
            self._send_neutral_burst()

            if self.master is not None:
                try:
                    self.master.close()
                except Exception:
                    pass

    def _connect(self):
        while not self._stop.is_set():
            try:
                self.master = self._factory(self.connection_string)
                self.logger.info("MAVLink endpoint open")
                return True

            except Exception as error:
                self.logger.error(
                    "MAVLink connect failed (%s), retrying", error
                )
                self._stop.wait(2.0)

        return False

    def _tick(self):
        now = self.clock()

        self._receive(now)
        self._process_requests(now)
        self._check_pending(now)
        self._update_failsafe(now)

        if now >= self._next_motion:
            self._send_motion(now)
            self._next_motion += self._motion_interval

            if self._next_motion < now:
                self._next_motion = now + self._motion_interval

        if now >= self._next_gcs_heartbeat:
            self._send_gcs_heartbeat()
            self._next_gcs_heartbeat = now + self.HEARTBEAT_PERIOD

        if now >= self._next_status:
            self._publish_status(now)
            self._next_status = now + self.STATUS_PERIOD

    # ------------------------------------------------------------------
    # Receiving (R20, R23)
    # ------------------------------------------------------------------

    def _receive(self, now):
        for _ in range(200):
            msg = self.master.recv_match(blocking=False)

            if msg is None:
                break

            self._handle_message(msg, now)

    def _handle_message(self, msg, now):
        msg_type = msg.get_type()

        if msg_type == "HEARTBEAT":
            self._handle_heartbeat(msg, now)

        elif msg_type == "COMMAND_ACK":
            self._handle_ack(msg, now)

        elif msg_type == "VFR_HUD":
            # ArduSub reports depth as negative altitude (metres).
            self.altitude_m = msg.alt
            self.depth_m = -msg.alt
            self.heading_deg = msg.heading

        elif msg_type == "ATTITUDE":
            self.roll_deg = math.degrees(msg.roll)
            self.pitch_deg = math.degrees(msg.pitch)

        elif msg_type == "SYS_STATUS":
            # Unknown values are reported as UINT16_MAX / -1.
            volts = msg.voltage_battery
            current = msg.current_battery
            remaining = msg.battery_remaining

            self.battery_v = None if volts in (0xFFFF, 0) else volts / 1000.0
            self.battery_a = None if current < 0 else current / 100.0
            self.battery_pct = None if remaining < 0 else float(remaining)

    def _handle_heartbeat(self, msg, now):
        # Ignore other ground stations and non-autopilot components.
        if (
            msg.type == mavlink.MAV_TYPE_GCS
            or msg.autopilot == mavlink.MAV_AUTOPILOT_INVALID
        ):
            return

        was_lost = (
            self.last_heartbeat is None
            or now - self.last_heartbeat > self.heartbeat_timeout
        )

        self.last_heartbeat = now
        self.target_system = msg.get_srcSystem()
        self.target_component = msg.get_srcComponent()
        self.armed = bool(msg.base_mode & ARMED_FLAG)

        try:
            self.mode = mavutil.mode_string_v10(msg)
        except Exception:
            self.mode = f"UNKNOWN({msg.custom_mode})"

        if was_lost:
            self.logger.info(
                "Heartbeat from system %s", self.target_system
            )
            self._request_streams()

    def _request_streams(self):
        """Ask for VFR_HUD (depth/heading) and ATTITUDE at 5 Hz and
        SYS_STATUS (battery) at 1 Hz."""
        wanted = (
            (mavlink.MAVLINK_MSG_ID_VFR_HUD, 200000),
            (mavlink.MAVLINK_MSG_ID_ATTITUDE, 200000),
            (mavlink.MAVLINK_MSG_ID_SYS_STATUS, 1000000),
        )

        for message_id, interval_us in wanted:
            try:
                self.master.mav.command_long_send(
                    self.target_system,
                    self.target_component,
                    mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
                    0,
                    message_id,
                    interval_us,
                    0, 0, 0, 0, 0,
                )
            except Exception:
                self.logger.exception("Could not request telemetry stream")

    # ------------------------------------------------------------------
    # Arm / disarm / mode with confirmation (R21)
    # ------------------------------------------------------------------

    def _process_requests(self, now):
        if self._pending is not None:
            return

        try:
            request = self._requests.get_nowait()
        except queue.Empty:
            return

        self._start_command(request, now)

    def _mode_mapping(self):
        mapping = None

        try:
            mapping = self.master.mode_mapping()
        except Exception:
            pass

        mapping = mapping or mavutil.mode_mapping_sub

        # mavutil's Sub table is number -> name; mode_mapping() is the
        # reverse. Accept either and always return name -> number.
        result = {}

        for key, value in mapping.items():
            name, number = (value, key) if isinstance(key, int) else (key, value)
            result[str(name).upper()] = number

        return result

    def _start_command(self, request, now):
        kind = request["kind"]

        if self.target_system is None:
            self._finish_unstarted(kind, "no heartbeat from vehicle")
            return

        retries = self.command_retries

        if kind == "arm":
            pending = PendingCommand(
                "arm", mavlink.MAV_CMD_COMPONENT_ARM_DISARM, (1,),
                lambda: self.armed is True, retries,
            )

        elif kind == "disarm":
            pending = PendingCommand(
                "disarm", mavlink.MAV_CMD_COMPONENT_ARM_DISARM, (0,),
                lambda: self.armed is False, retries,
            )

        elif kind == "mode":
            name = request["mode"].upper()
            mapping = self._mode_mapping()

            if name not in mapping:
                self._finish_unstarted(f"mode:{name}", "unknown mode")
                return

            pending = PendingCommand(
                f"mode:{name}", mavlink.MAV_CMD_DO_SET_MODE,
                (CUSTOM_MODE_FLAG, mapping[name]),
                lambda: self.mode is not None and self.mode.upper() == name,
                retries,
            )

        else:
            self._finish_unstarted(kind, "unsupported request")
            return

        self._pending = pending
        self._send_pending(now)

    def _send_pending(self, now):
        pending = self._pending
        params = list(pending.params) + [0] * (7 - len(pending.params))

        self.master.mav.command_long_send(
            self.target_system,
            self.target_component,
            pending.command,
            0,
            *params,
        )
        pending.deadline = now + self.command_timeout

    def _handle_ack(self, msg, now):
        pending = self._pending

        if pending is None or msg.command != pending.command:
            return

        if msg.result == mavlink.MAV_RESULT_ACCEPTED:
            self._finish(True, "COMMAND_ACK accepted")

        elif msg.result == mavlink.MAV_RESULT_IN_PROGRESS:
            pending.deadline = now + self.command_timeout

        else:
            entry = mavlink.enums["MAV_RESULT"].get(msg.result)
            name = entry.name if entry else str(msg.result)
            self._finish(False, f"rejected by vehicle: {name}")

    def _check_pending(self, now):
        pending = self._pending

        if pending is None:
            return

        if pending.is_done():
            self._finish(True, "confirmed by heartbeat")

        elif now >= pending.deadline:
            if pending.retries_left > 0:
                pending.retries_left -= 1
                self._send_pending(now)
            else:
                self._finish(False, "no response from vehicle (timeout)")

    def _finish(self, success, detail):
        action = self._pending.action
        self._pending = None
        self._finish_unstarted(action, detail, success)

    def _finish_unstarted(self, action, detail, success=False):
        log = self.logger.info if success else self.logger.warning
        log("Command %s: %s (%s)", action,
            "OK" if success else "FAILED", detail)

        self.event_bus.publish(
            "command_result",
            {
                "action": action,
                "success": success,
                "detail": detail,
                "timestamp": time.time(),
            },
        )

    # ------------------------------------------------------------------
    # Motion + failsafe (R22, R24)
    # ------------------------------------------------------------------

    def _update_failsafe(self, now):
        with self._lock:
            last_input = self._last_input

        reasons = self.failsafe.evaluate(
            now, self.last_heartbeat, last_input
        )

        for reason in sorted(reasons - self.active_failsafes):
            self.logger.error(FAILSAFE_MESSAGES[reason])
            self._publish_alert(reason, True)

        for reason in sorted(self.active_failsafes - reasons):
            self.logger.info("Failsafe cleared: %s", reason)
            self._publish_alert(reason, False)

        self.active_failsafes = reasons

    def _publish_alert(self, reason, active):
        self.event_bus.publish(
            "alert",
            {
                "id": reason,
                "active": active,
                "level": "critical",
                "message": FAILSAFE_MESSAGES[reason],
            },
        )

    def _send_motion(self, now):
        """Send MANUAL_CONTROL; neutral whenever a failsafe is active."""
        if self.target_system is None:
            return None

        with self._lock:
            motion = self._motion

        if self.active_failsafes:
            motion = NEUTRAL

        x, y, z, r = motion.to_manual_control()

        try:
            self.master.mav.manual_control_send(
                self.target_system, x, y, z, r, 0
            )
        except OSError:
            self.logger.exception("MANUAL_CONTROL send failed")

        return motion

    def _send_neutral_burst(self):
        if self.master is None or self.target_system is None:
            return

        x, y, z, r = NEUTRAL.to_manual_control()

        for _ in range(self.NEUTRAL_BURST):
            try:
                self.master.mav.manual_control_send(
                    self.target_system, x, y, z, r, 0
                )
            except Exception:
                break

    def _send_gcs_heartbeat(self):
        try:
            self.master.mav.heartbeat_send(
                mavlink.MAV_TYPE_GCS,
                mavlink.MAV_AUTOPILOT_INVALID,
                0, 0, 0,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Status / telemetry publishing (R20, R23)
    # ------------------------------------------------------------------

    def _publish_status(self, now):
        age = None if self.last_heartbeat is None else (
            now - self.last_heartbeat
        )
        connected = age is not None and age <= self.heartbeat_timeout

        self.event_bus.publish(
            "link_status",
            {
                "connected": connected,
                "heartbeat_age": age,
                "system_id": self.target_system,
            },
        )

        if self.last_heartbeat is not None:
            self.event_bus.publish(
                "telemetry",
                {
                    "armed": self.armed,
                    "mode": self.mode,
                    "depth_m": self.depth_m,
                    "altitude_m": self.altitude_m,
                    "heading_deg": self.heading_deg,
                    "roll_deg": self.roll_deg,
                    "pitch_deg": self.pitch_deg,
                    "battery_v": self.battery_v,
                    "battery_pct": self.battery_pct,
                    "battery_a": self.battery_a,
                    "timestamp": time.time(),
                },
            )
