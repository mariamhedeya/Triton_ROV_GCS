import socket
import threading

from bottomside.mnflty_bridge import Bridge, BridgeServer, SerialLink
from shared.mnflty_protocol import (
    Action, Error, FrameParser, MsgType, Payload, ack_frame, command_frame,
    heartbeat_frame, heartbeat_reply_frame, parse_nack,
)
from tests.payload_helpers import FakeMcu, FakeSerial, wait_for


class StubSerial:
    """Records writes; lets tests inject replies."""
    def __init__(self, connected=True):
        self.connected, self.written = connected, []

    def write(self, data):
        if not self.connected:
            return False
        self.written.append(FrameParser().feed(data)[0])
        return True


def make_bridge(serial=None):
    serial = serial or StubSerial()
    bridge = Bridge(serial)
    inbox = {}
    return bridge, serial, inbox


def add(bridge, inbox, name):
    inbox[name] = []
    bridge.add_client(name, lambda data, n=name: inbox[n].extend(FrameParser().feed(data)))


def test_two_clients_same_seq_replies_routed_correctly():
    bridge, serial, inbox = make_bridge()
    add(bridge, inbox, "A"); add(bridge, inbox, "B")
    bridge.from_client("A", command_frame(1, Payload.GRIPPER_A, Action.OPEN))
    bridge.from_client("B", command_frame(1, Payload.PUMP_A, Action.STOP))
    s1, s2 = (f.seq for f in serial.written)
    assert s1 != s2 and s1 != 0 and s2 != 0
    bridge.from_serial(ack_frame(s2, 3, 3))          # answer B first
    bridge.from_serial(ack_frame(s1, 1, 1))
    assert [(f.seq, f.data) for f in inbox["B"]] == [(1, bytes([3, 3]))]
    assert [(f.seq, f.data) for f in inbox["A"]] == [(1, bytes([1, 1]))]


def test_serial_down_gives_nack_and_unmatched_reply_dropped():
    bridge, serial, inbox = make_bridge(StubSerial(connected=False))
    add(bridge, inbox, "A")
    bridge.from_client("A", heartbeat_frame(9))
    [nack] = inbox["A"]
    assert nack.type == MsgType.NACK and nack.seq == 9
    assert parse_nack(nack)[0] == Error.SERIAL_DOWN
    bridge.from_serial(heartbeat_reply_frame(77, 0))  # nobody asked
    assert len(inbox["A"]) == 1


def test_unsolicited_and_seq0_broadcast_and_disconnect_cleanup():
    bridge, serial, inbox = make_bridge()
    add(bridge, inbox, "A"); add(bridge, inbox, "B")
    bridge.from_serial(ack_frame(0, 0, 0))
    assert len(inbox["A"]) == len(inbox["B"]) == 1
    bridge.from_client("A", heartbeat_frame(1))
    seq = serial.written[0].seq
    bridge.remove_client("A")
    bridge.from_serial(heartbeat_reply_frame(seq, 0))   # A gone: dropped quietly
    assert inbox["B"][1:] == [] and bridge.client_count == 1


def test_serial_link_reconnects_and_logs_traffic(caplog):
    mcu, attempts, ports = FakeMcu(), [], []

    def factory(port, baud):
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("no such device")
        ports.append(FakeSerial(mcu))
        return ports[-1]

    got = []
    link = SerialLink("COMX", 115200, got.append, serial_factory=factory,
                      settle_time=0, backoff_initial=0.01, backoff_max=0.02)
    link.start()
    assert wait_for(lambda: link.connected) and len(attempts) == 3
    link.write(heartbeat_frame(5).encode())
    assert wait_for(lambda: got) and got[0].seq == 5

    ports[0].closed = True                     # cable pulled
    assert wait_for(lambda: len(ports) == 2 and link.connected)
    link.write(heartbeat_frame(6).encode())
    assert wait_for(lambda: len(got) == 2)
    link.stop()


def test_end_to_end_two_tcp_clients_with_real_server(caplog):
    caplog.set_level("INFO", logger="mnflty-bridge")
    mcu = FakeMcu()
    holder = {}
    link = SerialLink("COMX", 115200, lambda f: holder["b"].from_serial(f),
                      serial_factory=lambda p, b: FakeSerial(mcu), settle_time=0)
    bridge = holder["b"] = Bridge(link)
    link.start()
    server = BridgeServer(("127.0.0.1", 0), bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        assert wait_for(lambda: link.connected)
        results = []
        for n in range(2):
            s = socket.create_connection(("127.0.0.1", port), timeout=2)
            s.sendall(command_frame(1, Payload.GRIPPER_A + n, Action.CLOSE).encode())
            parser, frames = FrameParser(), []
            while not frames:
                frames = parser.feed(s.recv(100))
            results.append(frames[0])
            s.close()
        assert all(r.type == MsgType.ACK and r.seq == 1 for r in results)
        assert [c[0] for c in mcu.commands] == [Payload.GRIPPER_A, Payload.GRIPPER_B]
        text = caplog.text
        assert "RX serial <- ACK" in text and "TX serial -> COMMAND" in text
    finally:
        server.shutdown(); server.server_close(); link.stop()
