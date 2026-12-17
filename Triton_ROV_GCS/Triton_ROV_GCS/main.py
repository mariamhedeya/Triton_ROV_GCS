"""Triton ROV ground control station.

  python main.py            operator GUI (default)
  python main.py --console  text dashboard, no GUI (headless machines)
"""

import argparse
import logging
import time
from pathlib import Path

from core.config_manager import ConfigManager
from core.system import RovSystem
from utils.log_queue import QueueLogHandler
from utils.logger import setup_logger


# ----------------------------------------------------------------------
# Console mode (the original text dashboard)
# ----------------------------------------------------------------------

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

        if telemetry.get("battery_pct") is not None:
            print(f"Battery: {telemetry['battery_pct']:.0f} %")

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


def run_console(system):

    bus = system.event_bus
    latest_data = {"value": None}
    vehicle = {"link": None, "telemetry": None, "last_result": None, "alerts": {}}
    payloads = {"link": None, "status": None, "last_result": None}
    cameras = {}

    def handle_alert(alert):
        if alert["active"]:
            vehicle["alerts"][alert["id"]] = alert
        else:
            vehicle["alerts"].pop(alert["id"], None)

    bus.subscribe("input_update", lambda d: latest_data.update(value=d))
    bus.subscribe("link_status", lambda d: vehicle.update(link=d))
    bus.subscribe("telemetry", lambda d: vehicle.update(telemetry=d))
    bus.subscribe("command_result", lambda d: vehicle.update(last_result=d))
    bus.subscribe("alert", handle_alert)
    bus.subscribe("payload_link", lambda d: payloads.update(link=d))
    bus.subscribe("payload_status", lambda d: payloads.update(status=d))
    bus.subscribe("payload_result", lambda d: payloads.update(last_result=d))
    bus.subscribe("camera_status", lambda d: cameras.__setitem__(d["camera_id"], d))

    system.start()
    last_display = 0

    try:
        while True:
            system.process_events()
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

                    print("\nCONNECTED CONTROLLERS:")

                    if not data["controllers"]:
                        print("No controllers detected")

                    for device_id, state in data["controllers"].items():
                        print(f"\nDevice ID: {device_id}")
                        print(f"Name: {state['name']}")
                        print(f"Axes: {state['axes']}")
                        print(f"Buttons: {state['buttons']}")

                last_display = current_time

            time.sleep(0.005)

    except KeyboardInterrupt:
        logging.getLogger("ROV-GCS").info("Shutdown requested")

    finally:
        system.stop()


# ----------------------------------------------------------------------

def main():

    parser = argparse.ArgumentParser(description="Triton ROV ground control")
    parser.add_argument("--console", action="store_true",
                        help="text dashboard instead of the GUI")
    args = parser.parse_args()

    project_directory = Path(__file__).resolve().parent
    config_manager = ConfigManager(project_directory / "config")

    settings = config_manager.load("settings.yaml")
    mappings = config_manager.load("mappings.yaml")
    logging_config = settings["logging"]

    # Root logger: the file, the console AND the GUI log panel all see every
    # module's records. The queue handler is attached first so nothing from
    # start-up is lost.
    log_handler = QueueLogHandler()
    logging.getLogger().addHandler(log_handler)

    setup_logger(
        level=logging_config["level"],
        log_file=project_directory / logging_config["file"],
        max_bytes=logging_config["max_bytes"],
        backup_count=logging_config["backup_count"]
    )

    logger = logging.getLogger("ROV-GCS")
    logger.info("Starting Triton ROV GCS")

    system = RovSystem(settings, mappings)

    if args.console:
        run_console(system)
    else:
        try:
            from gui.app import run_gui
        except ImportError as error:
            logger.error("GUI unavailable (%s). Install tkinter "
                         "(Linux: sudo apt install python3-tk) or use --console.",
                         error)
            return 1

        run_gui(system, settings, config_manager, log_handler)

    logger.info("Triton ROV GCS stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
