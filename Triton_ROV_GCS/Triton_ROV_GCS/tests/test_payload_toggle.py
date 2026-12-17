from core.event_bus import EventBus
from vehicle.payload_client import PayloadClient


def make():
    bus = EventBus()
    results = []
    bus.subscribe("payload_result", results.append)
    return PayloadClient(bus, "127.0.0.1", 1), bus, results


def test_pump_toggle_follows_reported_state():
    client, bus, _ = make()
    assert client.resolve_toggle("pump_a", 60) == ("forward", 60)
    client._active = {"PUMP_A": True}
    assert client.resolve_toggle("pump_a", 60) == ("stop", None)
    assert client.resolve_toggle("pump_b") == ("forward", None)


def test_toggle_rejected_for_grippers_and_unknown_payloads():
    client, bus, results = make()
    assert client.resolve_toggle("gripper_a") is None
    assert client.resolve_toggle("laser") is None
    bus.process_events()
    assert [r["success"] for r in results] == [False, False]
    assert "only supported by pumps" in results[0]["detail"]


def test_toggle_action_without_link_reports_not_connected():
    client, bus, results = make()
    client.handle_action({"payload": "pump_b", "command": "toggle", "param": None})
    bus.process_events()
    assert results[0]["detail"] == "not connected to bridge"


def test_set_target_requests_reconnect():
    client, _, _ = make()
    client.set_target("10.0.0.5")
    assert client.host == "10.0.0.5" and client._reconnect.is_set()
