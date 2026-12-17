"""R16: clean shutdown across all phases - no leaked threads, sockets closed."""

import socket
import threading
import time

import pytest

pytest.importorskip("pymavlink")


def free_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class FakeJoystick:
    def __init__(self, *a, **k): pass
    def initialize(self): pass
    def poll(self): return {}
    def shutdown(self): pass


def make_system(monkeypatch, **kw):
    from core.system import RovSystem
    from input_devices.keyboard import KeyboardManager
    from pathlib import Path
    from core.config_manager import ConfigManager

    if kw.get("enable_input", True):
        import core.input_manager as input_manager

        monkeypatch.setattr(input_manager, "JoystickManager", FakeJoystick)
        monkeypatch.setattr(KeyboardManager, "start", lambda self: None)   # no display needed

    manager = ConfigManager(Path(__file__).resolve().parents[1] / "config")
    settings, mappings = manager.load("settings.yaml"), manager.load("mappings.yaml")
    settings["vehicle"]["connection"] = f"udpin:127.0.0.1:{free_port()}"
    settings["payloads"].update(host="127.0.0.1", port=free_port(), backoff_initial=0.05)
    settings["admin"].update(host="127.0.0.1", port=free_port(), timeout=0.5)
    settings["video"].update(bind="127.0.0.1", port=0)
    return RovSystem(settings, mappings, **kw)


def test_every_module_stops_cleanly(monkeypatch):
    pytest.importorskip("pygame")
    pytest.importorskip("pynput")
    system = make_system(monkeypatch)
    before = threading.active_count()
    system.start()
    time.sleep(0.6)                                  # let every thread spin up and retry
    assert threading.active_count() > before
    leaked = system.stop()
    assert leaked == [], [t.name for t in leaked]
    assert system.video_viewer._sock.fileno() == -1  # UDP socket closed


def test_stop_is_idempotent_and_works_without_input(monkeypatch):
    system = make_system(monkeypatch, enable_input=False)
    system.start()
    assert system.stop() == [] and system.stop() == []
