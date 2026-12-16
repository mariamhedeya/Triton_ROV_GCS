"""Shared test doubles: a Python microcontroller emulator + fake serial port."""

import threading
import time

from shared.mnflty_protocol import (
    ALLOWED_ACTIONS, Action, Error, FrameParser, MsgType, Payload, ack_frame,
    heartbeat_reply_frame, nack_frame,
)


class FakeMcu:
    """Same behaviour as the Arduino sketch, in Python."""

    def __init__(self):
        self.parser = FrameParser()
        self.active = set()
        self.commands = []

    def handle(self, data):
        out = []
        for f in self.parser.feed(data):
            if f.type == MsgType.HEARTBEAT:
                mask = sum(1 << (p - 1) for p in self.active)
                out.append(heartbeat_reply_frame(f.seq, mask).encode())
            elif f.type == MsgType.COMMAND:
                p, a, param = f.data
                try:
                    payload, action = Payload(p), Action(a)
                except ValueError:
                    out.append(nack_frame(f.seq, Error.UNKNOWN_PAYLOAD, p, a).encode())
                    continue
                if action not in ALLOWED_ACTIONS[payload]:
                    out.append(nack_frame(f.seq, Error.ACTION_NOT_SUPPORTED, p, a).encode())
                    continue
                self.commands.append((payload, action, param))
                (self.active.discard if action == Action.STOP else self.active.add)(payload)
                out.append(ack_frame(f.seq, p, a).encode())
        return b"".join(out)


class FakeSerial:
    def __init__(self, mcu):
        self.mcu, self.inbox, self.closed = mcu, b"", False
        self.lock = threading.Lock()

    def write(self, data):
        if self.closed:
            raise OSError("closed")
        reply = self.mcu.handle(data)
        with self.lock:
            self.inbox += reply

    def read(self, n):
        if self.closed:
            raise OSError("port gone")
        with self.lock:
            data, self.inbox = self.inbox[:n], self.inbox[n:]
        if not data:
            time.sleep(0.005)
        return data

    def close(self):
        self.closed = True


def wait_for(condition, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False
