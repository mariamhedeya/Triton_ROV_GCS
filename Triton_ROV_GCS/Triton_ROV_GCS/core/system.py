"""RovSystem: wires every Phase 1-3 module together (Phase 4 integration).

main.py (console mode) and the GUI both build one RovSystem, so there is a
single place that knows how input, vehicle link, payloads, video and the
admin channel connect to each other and in which order they start/stop.

R13/R16: all worker threads publish to the event bus; the owner calls
``process_events()`` from ITS thread (the Tk thread in GUI mode).
``stop()`` shuts everything down and returns any thread that is still
alive, which the shutdown test (and the GUI) treat as a bug.
"""

import logging
import os
import threading
import time

from core.action_mapper import ActionMapper
from core.event_bus import EventBus
from vehicle.admin_client import AdminClient
from vehicle.admin_monitor import AdminMonitor
from vehicle.mavlink_link import MavlinkLink
from vehicle.payload_client import PayloadClient
from vehicle.video_viewer import VideoViewer


class RovSystem:

    def __init__(
        self,
        settings,
        mappings,
        event_bus=None,
        enable_input=True,
        enable_video=None,
        enable_admin=True,
    ):
        self.settings = settings
        self.mappings = mappings
        self.event_bus = event_bus or EventBus()
        self.logger = logging.getLogger(__name__)
        self._baseline_threads = set(threading.enumerate())
        self._stopped = False

        bus = self.event_bus
        joystick = mappings.get("joystick") or {}
        gui = settings.get("gui") or {}

        # Phase 1: input -> actions
        self.action_mapper = ActionMapper(
            bus,
            motion_mapping=mappings.get("motion"),
            button_mapping=joystick.get("buttons"),
        )
        bus.subscribe("input_update", self.action_mapper.handle_input)

        # Phase 2: actions -> flight controller
        vehicle = settings["vehicle"]
        self.link = MavlinkLink(
            event_bus=bus,
            connection_string=vehicle["connection"],
            source_system=vehicle["source_system"],
            manual_control_rate=vehicle["manual_control_rate"],
            heartbeat_timeout=vehicle["heartbeat_timeout"],
            input_timeout=vehicle["input_timeout"],
            command_timeout=vehicle["command_timeout"],
            command_retries=vehicle["command_retries"],
        )
        bus.subscribe("motion_command", self.link.set_motion)
        bus.subscribe("vehicle_action", self.link.handle_action)

        # Phase 3: payloads and cameras
        self.payload_client = PayloadClient(
            event_bus=bus, **settings["payloads"]
        )
        bus.subscribe("payload_action", self.payload_client.handle_action)

        self.video_viewer = None
        video = settings["video"]

        if video.get("enabled", True) if enable_video is None else enable_video:
            self.video_viewer = VideoViewer(
                bus,
                port=video["port"],
                bind=video["bind"],
                max_cameras=video["max_cameras"],
                offline_timeout=video["offline_timeout"],
                overlay=video["overlay"],
                max_in_flight=video["max_in_flight"],
            )

        # Admin channel (R33/R34), polled in the background for the GUI
        self.admin_client = self.admin_monitor = None
        admin = settings.get("admin")

        if enable_admin and admin:
            self.admin_client = AdminClient(
                admin["host"],
                admin["port"],
                os.environ.get("TRITON_ADMIN_TOKEN", admin["token"]),
                admin.get("timeout", 5.0),
            )
            self.admin_monitor = AdminMonitor(
                bus, self.admin_client,
                poll_interval=gui.get("admin_poll_interval", 5.0),
            )

        # Phase 1 input devices (imported lazily: pygame is only needed here)
        self.input_manager = None

        if enable_input:
            from core.input_manager import InputManager

            self.input_manager = InputManager(
                event_bus=bus,
                polling_rate=settings["input"]["polling_rate"],
                deadzone=settings["input"]["deadzone"],
                axis_mapping=joystick.get("axes"),
                keyboard_mapping=mappings.get("keyboard"),
            )

    # -- lifecycle ------------------------------------------------------

    def start(self):
        self.link.start()
        self.payload_client.start()

        if self.video_viewer:
            self.video_viewer.start()

        if self.admin_monitor:
            self.admin_monitor.start()

        if self.input_manager:
            self.input_manager.start()

        self.logger.info("Triton GCS running")

    def process_events(self, max_events=100):
        return self.event_bus.process_events(max_events)

    def stop(self, wait=3.0):
        """Stop everything. Returns the threads still alive afterwards."""
        if self._stopped:
            return self.leaked_threads()

        self._stopped = True

        # Input first so no new commands appear; MAVLink last so its final
        # neutral MANUAL_CONTROL burst goes out.
        steps = [
            ("input", self.input_manager and self.input_manager.stop),
            ("admin", self.admin_monitor and self.admin_monitor.stop),
            ("payloads", self.payload_client.stop),
            ("video", self.video_viewer and self.video_viewer.stop),
            ("mavlink", self.link.stop),
        ]

        for name, stop in steps:
            if stop is None:
                continue

            try:
                stop()
            except Exception:
                self.logger.exception("Error while stopping %s", name)

        deadline = time.monotonic() + wait

        while self.leaked_threads() and time.monotonic() < deadline:
            time.sleep(0.05)

        leaked = self.leaked_threads()

        if leaked:
            self.logger.error(
                "Threads still alive after shutdown: %s",
                [t.name for t in leaked],
            )
        else:
            self.logger.info("Triton GCS stopped cleanly")

        return leaked

    def leaked_threads(self):
        current = threading.current_thread()

        return [
            t for t in threading.enumerate()
            if t not in self._baseline_threads
            and t is not current
            and t.is_alive()
        ]

    # -- live reconfiguration (used by the GUI) --------------------------

    def apply_mappings(self, mappings):
        """Use a new mappings dict immediately (Bindings screen)."""
        joystick = mappings.get("joystick") or {}

        self.action_mapper.update_mappings(
            mappings.get("motion"), joystick.get("buttons")
        )

        if self.input_manager:
            self.input_manager.keyboard.update_config(mappings.get("keyboard"))

        self.mappings = mappings
        self.logger.info("Input bindings applied")

    def set_learning(self, active):
        """Learn mode: neutralise motion, silence actions, capture raw keys."""
        self.action_mapper.set_suppressed(active)

        if self.input_manager:
            self.input_manager.keyboard.set_capture(
                (lambda name: self.event_bus.publish("learn_key", name))
                if active else None
            )

    def set_keyboard_enabled(self, enabled):
        if self.input_manager:
            self.input_manager.keyboard.set_enabled(enabled)

    def set_bottomside_host(self, host):
        """Payload bridge and admin server live on the bottomside computer."""
        self.payload_client.set_target(host)

        if self.admin_monitor:
            self.admin_monitor.set_host(host)

    def set_vehicle_connection(self, connection_string):
        """Blocking; run from a worker thread."""
        self.link.reconnect(connection_string)
