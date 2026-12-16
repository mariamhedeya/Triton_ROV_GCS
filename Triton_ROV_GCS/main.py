
import time
import logging
from pathlib import Path

from core.action_mapper import ActionMapper
from core.config_manager import ConfigManager
from core.event_bus import EventBus
from core.input_manager import InputManager
from utils.logger import setup_logger
from vehicle.mavlink_link import MavlinkLink
from vehicle.payload_client import PayloadClient
from vehicle.video_viewer import VideoViewer


def render_vehicle(vehicle):

    print("\nVEHICLE:")

    link = vehicle["link"]

    if link and link["connected"]:
        print(
            f"Link: CONNECTED (system {link['system_id']}, "
            f"heartbeat {link['heartbeat_age']:.1f}s ago)"
        )
    else:
        print("Link: NO HEARTBEAT")

    telemetry = vehicle["telemetry"]

    if telemetry:
        depth = telemetry["depth_m"]
        depth_text = "n/a" if depth is None else f"{depth:.2f} m"

        print(f"Armed: {telemetry['armed']}")
        print(f"Mode: {telemetry['mode']}")
        print(f"Depth: {depth_text}")

    result = vehicle["last_result"]

    if result:
        status = "OK" if result["success"] else "FAILED"
        print(f"Last command: {result['action']} -> {status} "
              f"({result['detail']})")

    for alert in vehicle["alerts"].values():
        print(f"*** ALERT [{alert['level'].upper()}]: {alert['message']} ***")


def render_payloads(payloads):

    print("\nPAYLOADS:")

    link = payloads["link"]

    if link:
        print(f"Link: {link['state'].upper()} ({link['detail']})")
    else:
        print("Link: starting")

    status = payloads["status"]

    if status:
        active = [n for n, on in status["active"].items() if on]
        print(f"Active: {', '.join(active) if active else 'none'}")

        if status["watchdog_tripped"]:
            print("*** ALERT: payload watchdog stopped the payloads ***")

    result = payloads["last_result"]

    if result:
        outcome = "OK" if result["success"] else "FAILED"
        print(f"Last command: {result['payload']} {result['action']} "
              f"-> {outcome} ({result['detail']})")


def render_cameras(cameras):

    print("\nCAMERAS:")

    if not cameras:
        print("No streams received")

    for camera_id in sorted(cameras):
        status = cameras[camera_id]

        if status["online"]:
            print(f"Camera {camera_id}: ONLINE {status['fps']:.0f} FPS "
                  f"~{status['latency_ms']:.0f} ms")
        else:
            print(f"Camera {camera_id}: OFFLINE")


def main():

    project_directory = Path(__file__).resolve().parent

    config_manager = ConfigManager(
        project_directory / "config"
    )

    settings = config_manager.load("settings.yaml")
    mappings = config_manager.load("mappings.yaml")

    logging_config = settings["logging"]

    setup_logger(
        level=logging_config["level"],
        log_file=project_directory / logging_config["file"],
        max_bytes=logging_config["max_bytes"],
        backup_count=logging_config["backup_count"]
    )

    logger = logging.getLogger("ROV-GCS")

    logger.info("Starting Triton ROV GCS")

    event_bus = EventBus()

    latest_data = {
        "value": None
    }

    vehicle = {
        "link": None,
        "telemetry": None,
        "last_result": None,
        "alerts": {}
    }

    payloads = {"link": None, "status": None, "last_result": None}
    cameras = {}

    def handle_input(data):
        latest_data["value"] = data

    def handle_alert(alert):
        if alert["active"]:
            vehicle["alerts"][alert["id"]] = alert
        else:
            vehicle["alerts"].pop(alert["id"], None)

    event_bus.subscribe("input_update", handle_input)
    event_bus.subscribe("link_status", lambda d: vehicle.update(link=d))
    event_bus.subscribe("telemetry", lambda d: vehicle.update(telemetry=d))
    event_bus.subscribe(
        "command_result", lambda d: vehicle.update(last_result=d)
    )
    event_bus.subscribe("alert", handle_alert)
    event_bus.subscribe("payload_link", lambda d: payloads.update(link=d))
    event_bus.subscribe("payload_status", lambda d: payloads.update(status=d))
    event_bus.subscribe(
        "payload_result", lambda d: payloads.update(last_result=d)
    )
    event_bus.subscribe(
        "camera_status", lambda d: cameras.__setitem__(d["camera_id"], d)
    )

    input_config = settings["input"]
    vehicle_config = settings["vehicle"]

    axis_mapping = mappings["joystick"]["axes"]

    # Phase 1 input -> actions (motion_command / vehicle_action events)
    action_mapper = ActionMapper(
        event_bus,
        motion_mapping=mappings.get("motion"),
        button_mapping=mappings["joystick"].get("buttons")
    )
    event_bus.subscribe("input_update", action_mapper.handle_input)

    # Phase 2: actions -> flight controller
    link = MavlinkLink(
        event_bus=event_bus,
        connection_string=vehicle_config["connection"],
        source_system=vehicle_config["source_system"],
        manual_control_rate=vehicle_config["manual_control_rate"],
        heartbeat_timeout=vehicle_config["heartbeat_timeout"],
        input_timeout=vehicle_config["input_timeout"],
        command_timeout=vehicle_config["command_timeout"],
        command_retries=vehicle_config["command_retries"]
    )
    event_bus.subscribe("motion_command", link.set_motion)
    event_bus.subscribe("vehicle_action", link.handle_action)

    # Phase 3: payloads (MNFLTY bridge) and cameras
    payload_config = settings["payloads"]
    payload_client = PayloadClient(event_bus=event_bus, **payload_config)
    event_bus.subscribe("payload_action", payload_client.handle_action)

    video_config = settings["video"]
    video_viewer = None

    if video_config.get("enabled", True):
        video_viewer = VideoViewer(
            event_bus,
            port=video_config["port"],
            bind=video_config["bind"],
            max_cameras=video_config["max_cameras"],
            offline_timeout=video_config["offline_timeout"],
            overlay=video_config["overlay"],
            max_in_flight=video_config["max_in_flight"]
        )

    input_manager = InputManager(
        event_bus=event_bus,
        polling_rate=input_config["polling_rate"],
        deadzone=input_config["deadzone"],
        axis_mapping=axis_mapping,
        keyboard_mapping=mappings.get("keyboard")
    )

    link.start()
    payload_client.start()

    if video_viewer:
        video_viewer.start()

    input_manager.start()

    logger.info("Input system and vehicle link running")

    last_display = 0

    try:

        while True:

            event_bus.process_events()

            current_time = time.monotonic()

            if current_time - last_display >= 0.5:

                print("\n" + "=" * 45)
                print("       TRITON ROV GROUND CONTROL")
                print("=" * 45)

                render_vehicle(vehicle)
                render_payloads(payloads)
                render_cameras(cameras)

                data = latest_data["value"]

                if data is not None:

                    print("\nKEYBOARD:")

                    for key, value in data["keyboard"].items():
                        print(f"{key}: {value}")

                    print("\nCONNECTED JOY-CONS:")

                    controllers = data["controllers"]

                    if not controllers:
                        print("No controllers detected")

                    for device_id, state in controllers.items():

                        print(f"\nDevice ID: {device_id}")
                        print(f"Name: {state['name']}")
                        print(f"GUID: {state['guid']}")
                        print(f"Axes: {state['axes']}")
                        print(f"Mapped axes: {state['mapped_axes']}")
                        print(f"Buttons: {state['buttons']}")
                        print(f"D-Pad: {state['hats']}")

                last_display = current_time

            time.sleep(0.005)

    except KeyboardInterrupt:

        logger.info("Shutdown requested")

    finally:

        input_manager.stop()
        payload_client.stop()

        if video_viewer:
            video_viewer.stop()

        link.stop()

        logger.info("Triton ROV GCS stopped")


if __name__ == "__main__":
    main()
