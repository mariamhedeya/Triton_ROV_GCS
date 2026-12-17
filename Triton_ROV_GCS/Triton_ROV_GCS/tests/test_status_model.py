from core.event_bus import EventBus
from gui.status_model import CRITICAL, DOWN, OK, UNKNOWN, WARN, WARNING, StatusModel


def rows(model):
    return {r.name: r for r in model.links()}


def feed(model, event, data):
    bus = EventBus()
    model.subscribe(bus)
    bus.publish(event, data)
    bus.process_events()


def test_everything_unknown_before_any_event():
    model = StatusModel()
    assert {r.state for r in model.links()} == {UNKNOWN}
    assert model.alerts() == [] and model.vehicle()["armed"] == "-"


def test_link_rows_and_alerts_for_failures():
    model = StatusModel()
    bus = EventBus()
    model.subscribe(bus)
    bus.publish("link_status", {"connected": False, "heartbeat_age": None, "system_id": None})
    bus.publish("payload_link", {"state": "disconnected", "detail": "connect failed"})
    bus.publish("admin_link", {"state": "offline", "detail": "timeout"})
    bus.publish("camera_status", {"camera_id": 0, "online": True})
    bus.publish("camera_status", {"camera_id": 1, "online": False})
    bus.process_events()
    r = rows(model)
    assert r["MAVLink"].state == DOWN and r["MNFLTY payloads"].state == DOWN
    assert r["Cameras"].state == WARN and r["Cameras"].detail == "1/2 online"
    assert r["Topside <-> Bottomside"].state == DOWN
    ids = {a.id: a.level for a in model.alerts()}
    assert ids["link_mavlink"] == CRITICAL and ids["camera_1"] == WARNING
    assert ids["link_admin"] == WARNING and "camera_0" not in ids
    assert model.alerts()[0].level == CRITICAL            # critical sorted first


def test_healthy_system_has_no_alerts():
    model = StatusModel()
    bus = EventBus()
    model.subscribe(bus)
    bus.publish("link_status", {"connected": True, "heartbeat_age": 0.4, "system_id": 1})
    bus.publish("payload_link", {"state": "online", "detail": ""})
    bus.publish("admin_link", {"state": "online", "detail": ""})
    bus.publish("camera_status", {"camera_id": 0, "online": True})
    bus.process_events()
    assert all(r.state == OK for r in model.links()) and model.alerts() == []


def test_failsafe_alerts_come_and_go():
    model = StatusModel()
    feed(model, "alert", {"id": "input_lost", "active": True, "level": "critical", "message": "m"})
    assert [a.id for a in model.alerts()] == ["input_lost"]
    feed(model, "alert", {"id": "input_lost", "active": False, "level": "critical", "message": "m"})
    assert model.failsafes == {}


def test_vehicle_text_and_battery_alerts():
    model = StatusModel(battery_warn_pct=30, battery_critical_pct=15)
    feed(model, "telemetry", {"armed": True, "mode": "ALT_HOLD", "depth_m": 3.456,
                              "roll_deg": 1.2, "pitch_deg": -4.0, "heading_deg": 90,
                              "battery_v": 14.8, "battery_pct": 25.0, "battery_a": None})
    v = model.vehicle()
    assert v["armed"] == "ARMED" and v["depth"] == "3.46 m" and v["mode"] == "ALT_HOLD"
    assert "heading 90" in v["attitude"] and v["battery"] == "14.8 V  25 %"
    assert [(a.id, a.level) for a in model.alerts()] == [("battery", WARNING)]
    feed(model, "telemetry", {"armed": False, "mode": "MANUAL", "battery_pct": 10.0})
    assert model.alerts()[0].level == CRITICAL
    feed(model, "payload_status", {"active": {}, "watchdog_tripped": True})
    assert "payload_watchdog" in {a.id for a in model.alerts()}
