import time

from core.event_bus import EventBus
from vehicle.admin_monitor import AdminMonitor


class FakeClient:
    host, port, timeout = "h", 9100, 1.0

    def __init__(self):
        self.calls, self.up = [], True

    def send(self, command, **args):
        self.calls.append((command, args))
        if not self.up:
            return {"ok": False, "error": "connection failed"}
        return {"ok": True, "result": {"uptime_s": 5} if command == "status" else "done"}


def wait(bus, cond, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        bus.process_events()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_polls_status_reports_offline_and_runs_requests_off_thread():
    bus, client = EventBus(), FakeClient()
    links, results = [], []
    bus.subscribe("admin_link", links.append)
    bus.subscribe("admin_result", results.append)
    monitor = AdminMonitor(bus, client, poll_interval=0.05)
    monitor.start()
    try:
        assert wait(bus, lambda: links and links[-1]["state"] == "online")
        assert links[-1]["status"] == {"uptime_s": 5}
        monitor.request("restart_service", service="bridge")
        assert wait(bus, lambda: results)
        assert results[0] == {**results[0], "command": "restart_service", "ok": True}
        assert ("restart_service", {"service": "bridge"}) in client.calls
        client.up = False
        assert wait(bus, lambda: links[-1]["state"] == "offline")
        assert links[-1]["detail"] == "connection failed"
        assert all(r["command"] != "status" for r in results)       # polling is quiet
    finally:
        monitor.stop()
    assert monitor._thread is None
