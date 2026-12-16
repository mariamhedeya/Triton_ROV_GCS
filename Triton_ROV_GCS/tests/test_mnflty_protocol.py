import pytest

from shared.mnflty_protocol import (
    Action, Error, Frame, FrameParser, MsgType, Payload, command_frame, crc16,
    heartbeat_frame, nack_frame, parse_command, validate_command,
)


def test_crc_reference_vector():
    assert crc16(b"123456789") == 0x29B1          # CRC-16/CCITT-FALSE


def test_roundtrip_and_layout():
    raw = command_frame(7, Payload.PUMP_A, Action.FORWARD, 80).encode()
    assert raw[0] == 0xA5 and raw[1] == 5          # SOF, LEN = type+seq+3
    [frame] = FrameParser().feed(raw)
    assert parse_command(frame) == (3, 0x10, 80) and frame.seq == 7


def test_split_feed_and_garbage_resync():
    raw = heartbeat_frame(1).encode()
    p = FrameParser()
    assert p.feed(b"\x00\xff" + raw[:3]) == []
    assert [f.type for f in p.feed(raw[3:] + raw)] == [MsgType.HEARTBEAT] * 2
    assert p.bytes_discarded >= 2


def test_bad_crc_dropped_and_next_frame_recovered():
    bad = bytearray(heartbeat_frame(1).encode())
    bad[-1] ^= 0xFF
    good = nack_frame(2, Error.BAD_PARAM, 1, 2).encode()
    p = FrameParser()
    frames = p.feed(bytes(bad) + good)
    assert [f.seq for f in frames] == [2] and p.crc_errors == 1


def test_oversize_data_rejected():
    with pytest.raises(ValueError):
        Frame(1, 1, bytes(17)).encode()


def test_validation_rules():
    assert validate_command("pump_a", "forward", None) == (Payload.PUMP_A, Action.FORWARD, 100)
    assert validate_command(1, "close", None)[2] == 0
    for bad in [("gripper_a", "forward", None), ("pump_a", "open", None),
                ("pump_a", "forward", 101), ("laser", "open", None),
                ("pump_a", "explode", None)]:
        with pytest.raises(ValueError):
            validate_command(*bad)
