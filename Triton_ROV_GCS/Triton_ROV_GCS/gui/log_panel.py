"""Log panel (R12): severity colours + filter. Reads QueueLogHandler only."""

import collections
import time
import tkinter as tk
from tkinter import ttk

from utils.log_queue import LEVELS, passes

TAG_COLORS = {
    "DEBUG": "#7f8c8d",
    "INFO": "#000000",
    "WARNING": "#b9770e",
    "ERROR": "#c0392b",
    "CRITICAL": "#c0392b",
}


class LogPanel(ttk.LabelFrame):

    def __init__(self, parent, handler, max_lines=2000):
        super().__init__(parent, text="Log")
        self.handler = handler
        self.max_lines = max_lines
        self.records = collections.deque(maxlen=max_lines * 2)

        bar = ttk.Frame(self)
        bar.pack(fill="x")

        ttk.Label(bar, text="Show level:").pack(side="left", padx=4)
        self.level = tk.StringVar(value="INFO")
        box = ttk.Combobox(bar, textvariable=self.level, values=list(LEVELS),
                           state="readonly", width=9)
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _e: self._rerender())

        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Auto-scroll",
                        variable=self.autoscroll).pack(side="left", padx=8)
        ttk.Button(bar, text="Clear", command=self.clear).pack(side="left")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, height=9, wrap="none", state="disabled",
                            font=("Consolas", 9))
        scroll = ttk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        for name, color in TAG_COLORS.items():
            self.text.tag_configure(name, foreground=color)

    def poll(self):
        """Called by the GUI timer: move queued records into the widget."""
        entries = self.handler.drain()

        if not entries:
            return

        self.records.extend(entries)
        self._append([e for e in entries if passes(e, self.level.get())])

    def clear(self):
        self.records.clear()
        self._rerender()

    def _rerender(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._append([e for e in self.records if passes(e, self.level.get())])

    def _append(self, entries):
        if not entries:
            return

        self.text.configure(state="normal")

        for e in entries:
            stamp = time.strftime("%H:%M:%S", time.localtime(e.created))
            self.text.insert(
                "end", f"{stamp} {e.levelname:<8} {e.name}: {e.message}\n",
                e.levelname,
            )

        lines = int(self.text.index("end-1c").split(".")[0])

        if lines > self.max_lines:
            self.text.delete("1.0", f"{lines - self.max_lines}.0")

        self.text.configure(state="disabled")

        if self.autoscroll.get():
            self.text.see("end")
