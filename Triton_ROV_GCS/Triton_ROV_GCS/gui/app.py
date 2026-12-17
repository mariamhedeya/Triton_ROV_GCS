"""Main window and GUI entry point (R10-R13, R16).

Threading model (R13): only the Tk thread touches widgets. Every worker
thread (MAVLink, payloads, video, admin, input, logging) hands data over
through a thread-safe queue: the EventBus, or the log queue. A single
``after()`` timer drains both and updates the widgets.
"""

import logging
import time
import tkinter as tk
from tkinter import ttk

from core.config_manager import ConfigManager  # noqa: F401  (type hint for readers)
from gui.admin_panel import AdminPanel
from gui.bindings_panel import BindingsPanel
from gui.camera_grid import CameraGrid
from gui.log_panel import LogPanel
from gui.operate_panel import OperatePanel
from gui.status_model import StatusModel
from gui.status_panel import StatusPanel

logger = logging.getLogger(__name__)

SLOW_PERIOD = 0.25          # seconds between widget refreshes


class MainWindow:

    def __init__(self, root, system, settings, config_manager, log_handler):
        self.root, self.system = root, system
        gui = settings.get("gui") or {}
        self.refresh_ms = int(gui.get("refresh_ms", 20))
        self.closing = False
        self.closed = False
        self._last_slow = 0.0

        root.title("Triton ROV Ground Control")
        root.geometry("1280x900")

        try:
            ttk.Style().theme_use("clam")
        except tk.TclError:
            pass

        self.model = StatusModel(
            gui.get("battery_warn_pct", 30), gui.get("battery_critical_pct", 15)
        )
        self.model.subscribe(system.event_bus)

        self.status = StatusPanel(root, self.model)
        self.status.pack(fill="x", padx=6, pady=(6, 2))

        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=6, pady=2)

        rows, cols = gui.get("camera_grid", [2, 2])
        self.operate = OperatePanel(self.tabs, system, self.model, gui)
        self.cameras = CameraGrid(
            self.tabs, system.event_bus, rows, cols,
            settings["video"]["max_cameras"],
            gui.get("camera_stale_timeout", 1.0),
        )
        self.bindings = BindingsPanel(
            self.tabs, system, config_manager,
            learn_timeout=gui.get("learn_timeout", 10.0),
        )
        self.admin = AdminPanel(self.tabs, system)

        self.tabs.add(self.operate, text="Operate")
        self.tabs.add(self.cameras, text="Cameras")
        self.tabs.add(self.bindings, text="Bindings")
        self.tabs.add(self.admin, text="Admin")

        self.log = LogPanel(root, log_handler, gui.get("log_lines", 2000))
        self.log.pack(fill="x", padx=6, pady=(2, 6))

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(self.refresh_ms, self._pump)

    def _pump(self):
        """Runs on the Tk thread: drain the bus, then refresh widgets."""
        if self.closing:
            return

        try:
            self.system.process_events(300)

            now = time.monotonic()

            if now - self._last_slow >= SLOW_PERIOD:
                self._last_slow = now
                self.status.refresh()
                self.operate.refresh()
                self.cameras.tick()
                self.bindings.tick()
                self.log.poll()
        except Exception:
            logger.exception("GUI update failed")

        self.root.after(self.refresh_ms, self._pump)

    def close(self):
        """Clean shutdown (R16): stop every module, then destroy the window."""
        if self.closing:
            return

        self.closing = True
        self.root.withdraw()

        try:
            self.bindings.cancel_learn()
        except Exception:
            pass

        leaked = self.system.stop()

        if leaked:
            logger.error("Leaked threads: %s", [t.name for t in leaked])

        self.log.poll()
        self.root.destroy()
        self.closed = True


def run_gui(system, settings, config_manager, log_handler):
    root = tk.Tk()
    window = MainWindow(root, system, settings, config_manager, log_handler)
    system.start()             # after the window subscribed to the bus

    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        if not window.closed:
            window.close()
