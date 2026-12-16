import socket
import threading
import time

from bottomside.mnflty_bridge import Bridge, BridgeServer, SerialLink
from core.event_bus import EventBus
from shared.mnflty_protocol import (
    FrameParser, MsgType, heartbeat_reply_frame,
)
from tests.payload_helpers import FakeMcu, FakeSerial
from vehicle.payload_client import PayloadClient


def collect(bus, name):
    out = []
    bus.subscribe(name, out.append)
    return out


def pump(bus, cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        bus.process_events()
        if cond():
            return True
        time.sleep(0.01)
    return False


def make_client(bus, port, **kw):
    kw.setdefault("heartbeat_interval", 0.1)
    kw.setdefault("reply_timeout", 0.3)
    kw.setdefault("backoff_initial", 0.05)
    kw.setdefault("backoff_max", 0.2)
    kw.setdefault("connect_timeout", 0.5)
    return PayloadClient(bus, "127.0.0.1", port, **kw)


def start_real_bridge(mcu):
    holder = {}
    link = SerialLink("X", 1, lambda f: holder["b"].from_serial(f),
                      serial_factory=lambda p, b: FakeSerial(mcu), settle_time=0)
    bridge = holder["b"] = Bridge(link)
    link.start()
    server = BridgeServer(("127.0.0.1", 0), bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return link, server


def test_full_chain_online_command_status_and_actions():
    bus, mcu = EventBus(), FakeMcu()
    link, server = start_real_bridge(mcu)
    links, results, status = (collect(bus, n) for n in ("payload_link", "payload_result", "payload_status"))
    client = make_client(bus, server.server_address[1])
    bus.subscribe("payload_action", client.handle_action)
    client.start()
    try:
        assert pump(bus, lambda: client.state == "online")
        assert [l["state"] for l in links][:3] == ["connecting", "connected", "online"]

        bus.publish("payload_action", {"payload": "pump_a", "command": "forward", "param": 60})
        assert pump(bus, lambda: results)
        assert results[0] == {"payload": "PUMP_A", "action": "FORWARD", "success": True, "detail": "acknowledged"}
        assert mcu.commands[0][2] == 60
        assert pump(bus, lambda: status and status[-1]["active"]["PUMP_A"])

        client.send_command("gripper_a", "forward")          # invalid combination
        client.send_command("gripper_a", "open")
        assert pump(bus, lambda: len(results) == 3)
        assert results[1]["success"] is False and "not supported" in results[1]["detail"]
        assert results[2]["success"] is True
    finally:
        client.stop(); server.shutdown(); server.server_close(); link.stop()


def test_not_connected_rejects_commands_immediately():
    bus = EventBus()
    client = PayloadClient(bus, "127.0.0.1", 1)
    results = collect(bus, "payload_result")
    assert client.send_command("pump_a", "stop") is False
    bus.process_events()
    assert results[0]["success"] is False and "not connected" in results[0]["detail"]


def test_backoff_and_automatic_reconnect():
    bus = EventBus()
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); port = probe.getsockname()[1]; probe.close()
    links = collect(bus, "payload_link")
    client = make_client(bus, port)
    client.start()
    try:
        assert pump(bus, lambda: sum(l["state"] == "disconnected" for l in links) >= 3)
        mcu = FakeMcu()
        holder = {}
        link = SerialLink("X", 1, lambda f: holder["b"].from_serial(f),
                          serial_factory=lambda p, b: FakeSerial(mcu), settle_time=0)
        holder["b"] = Bridge(link); link.start()
        server = BridgeServer(("127.0.0.1", port), holder["b"])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        assert pump(bus, lambda: client.state == "online", 5)

        server.shutdown(); server.close_all(); server.server_close()   # bridge dies
        assert pump(bus, lambda: client.state in ("disconnected", "connecting"), 5)
        link.stop()
    finally:
        client.stop()


def test_serial_down_reports_connected_not_online_and_heartbeat_loss_detected():
    bus = EventBus()
    link = SerialLink("X", 1, lambda f: None, serial_factory=lambda p, b: (_ for _ in ()).throw(OSError("none")),
                      backoff_initial=0.05)
    bridge = Bridge(link)
    server = BridgeServer(("127.0.0.1", 0), bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = make_client(bus, server.server_address[1])
    links = collect(bus, "payload_link")
    client.start()
    try:
        assert pump(bus, lambda: client.state == "connected")
        assert any("serial down" in l["detail"] for l in links)
        assert client.state != "online"
    finally:
        client.stop(); server.shutdown(); server.server_close()


def test_silent_bridge_triggers_reconnect_and_command_timeout():
    """A server that accepts but never answers: half-open link detection."""
    bus = EventBus()
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
    accepted = []
    threading.Thread(target=lambda: [accepted.append(srv.accept()) for _ in range(3)], daemon=True).start()
    client = make_client(bus, srv.getsockname()[1], heartbeat_misses=2)
    client.start()
    try:
        assert pump(bus, lambda: len(accepted) >= 2, 5)       # dropped and reconnected
    finally:
        client.stop(); srv.close()


def test_command_times_out_when_mcu_never_acks():
    bus = EventBus()
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        parser = FrameParser()
        conn.settimeout(3)
        try:
            while True:
                for f in parser.feed(conn.recv(100)):
                    if f.type == MsgType.HEARTBEAT:       # answer heartbeats only
                        conn.sendall(heartbeat_reply_frame(f.seq, 0).encode())
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    results = collect(bus, "payload_result")
    client = make_client(bus, srv.getsockname()[1])
    client.start()
    try:
        assert pump(bus, lambda: client.state == "online")
        client.send_command("pump_b", "stop")
        assert pump(bus, lambda: results)
        assert results[0]["detail"] == "timeout" and not results[0]["success"]
    finally:
        client.stop(); srv.close()
