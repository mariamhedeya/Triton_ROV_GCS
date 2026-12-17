"""Builds the real window against a real RovSystem. Skipped without a display."""

import time

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("pymavlink")


def make_root():
    try:
        return tk.Tk()
    except tk.TclError:
        pytest.skip("no display available (try: xvfb-run pytest)")


def test_window_builds_pumps_events_and_closes_cleanly():
    import socket
    from core.config_manager import ConfigManager
    from core.system import RovSystem
    from gui.app import MainWindow
    from pathlib import Path
    from utils.log_queue import QueueLogHandler

    root = make_root()
    manager = ConfigManager(Path(__file__).resolve().parents[1] / "config")
    settings, mappings = manager.load("settings.yaml"), manager.load("mappings.yaml")
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); port = probe.getsockname()[1]; probe.close()
    settings["vehicle"]["connection"] = f"udpin:127.0.0.1:{port}"
    settings["payloads"]["host"] = settings["admin"]["host"] = "127.0.0.1"
    settings["payloads"]["port"] = settings["admin"]["port"] = 1
    settings["video"].update(bind="127.0.0.1", port=0)

    system = RovSystem(settings, mappings, enable_input=False)
    window = MainWindow(root, system, settings, manager, QueueLogHandler())
    system.start()
    try:
        end = time.time() + 1.0
        while time.time() < end:
            root.update()
            time.sleep(0.01)
        # binding screen shows every catalogue action and no conflicts
        assert window.bindings.model.conflicts() == []
        assert "arm" in window.bindings.tree.get_children("group:Vehicle")
        # no frames received: every camera cell shows the offline placeholder
        assert all("Camera Offline" in c["label"].cget("text") for c in window.cameras._cells.values())
    finally:
        window.close()
    assert window.closed and system.leaked_threads() == []
