"""Bindings screen (R6, R7, R9): edit, learn, check and save input bindings.

All logic lives in core.binding_model / core.learn; this file only draws it.
"""

import tkinter as tk
from tkinter import messagebox, ttk

from core.binding_model import (
    AXIS, BUTTON, CATALOG, CATALOG_BY_ID, KEY, BindingModel, validate_action,
)
from core.learn import LearnSession
from gui.widgets import guard_text_entry


class BindingsPanel(ttk.Frame):

    def __init__(self, parent, system, config_manager,
                 filename="mappings.yaml", learn_timeout=10.0):
        super().__init__(parent)
        self.system = system
        self.config_manager, self.filename = config_manager, filename
        self.learn_timeout = learn_timeout
        self.model = BindingModel.from_mappings(system.mappings)
        self._session = None
        self._learn_action = None
        self._custom = set()

        self.banner = tk.Label(self, anchor="w", justify="left", padx=8, pady=3,
                               font=("Segoe UI", 10, "bold"))
        self.banner.pack(fill="x")

        columns = ("label", "key", "pad", "warning")
        self.tree = ttk.Treeview(self, columns=columns, show="tree headings",
                                 selectmode="browse", height=16)
        self.tree.heading("#0", text="Action")
        self.tree.heading("label", text="Description")
        self.tree.heading("key", text="Keyboard")
        self.tree.heading("pad", text="Controller")
        self.tree.heading("warning", text="Warning")
        self.tree.column("#0", width=230)
        self.tree.column("label", width=190)
        self.tree.column("key", width=110)
        self.tree.column("pad", width=190)
        self.tree.column("warning", width=260)
        self.tree.tag_configure("conflict", background="#f5b7b1")
        self.tree.pack(fill="both", expand=True, padx=6, pady=4)

        row = ttk.Frame(self)
        row.pack(fill="x", padx=6)
        ttk.Button(row, text="Bind selected (learn)...",
                   command=self.start_learn).pack(side="left", padx=2)
        ttk.Button(row, text="Cancel learn",
                   command=self.cancel_learn).pack(side="left", padx=2)
        ttk.Button(row, text="Clear key",
                   command=lambda: self._clear(KEY)).pack(side="left", padx=2)
        ttk.Button(row, text="Clear controller",
                   command=self._clear_pad).pack(side="left", padx=2)
        ttk.Button(row, text="Invert axis",
                   command=self._invert).pack(side="left", padx=2)

        custom = ttk.Frame(self)
        custom.pack(fill="x", padx=6, pady=4)
        ttk.Label(custom, text="Custom action:").pack(side="left")
        self.custom_text = tk.StringVar(value="payload:pump_a:forward:60")
        entry = ttk.Entry(custom, textvariable=self.custom_text, width=34)
        entry.pack(side="left", padx=4)
        guard_text_entry(entry, system)
        ttk.Button(custom, text="Add", command=self._add_custom).pack(side="left")

        row2 = ttk.Frame(self)
        row2.pack(fill="x", padx=6, pady=4)
        ttk.Button(row2, text="Apply (live)",
                   command=lambda: self.apply(False)).pack(side="left", padx=2)
        ttk.Button(row2, text="Save to file + apply",
                   command=lambda: self.apply(True)).pack(side="left", padx=2)
        ttk.Button(row2, text="Reload from file",
                   command=self.reload).pack(side="left", padx=2)

        self.status = tk.StringVar(value="Select an action, then press 'Bind selected'.")
        ttk.Label(self, textvariable=self.status, anchor="w"
                  ).pack(fill="x", padx=8, pady=2)

        bus = system.event_bus
        bus.subscribe("input_update", self._on_input)
        bus.subscribe("learn_key", self._on_key)

        self.refresh()

    # -- table ----------------------------------------------------------------

    def _actions(self):
        known = [spec.id for spec in CATALOG]
        extras = sorted((set(self.model.all_actions()) | self._custom) - set(known))
        return known + extras

    def refresh(self):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        conflicting = self.model.conflicting_actions()
        groups = {}

        for action in self._actions():
            spec = CATALOG_BY_ID.get(action)
            group = spec.group if spec else "Custom"

            if group not in groups:
                groups[group] = self.tree.insert("", "end", iid=f"group:{group}",
                                                 text=group, open=True)

            key = self.model.get(action, KEY)
            pad = self.model.get(action, BUTTON) or self.model.get(action, AXIS)
            warning = ""

            if action in conflicting:
                others = {a for c in self.model.conflicts_for(action)
                          for a in c.actions if a != action}
                warning = "\u26a0 conflicts with " + ", ".join(sorted(others))

            self.tree.insert(
                groups[group], "end", iid=action, text=action,
                values=(spec.label if spec else "custom action",
                        key.control if key else "",
                        pad.describe() if pad else "", warning),
                tags=("conflict",) if action in conflicting else (),
            )

        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])

        self._update_banner()

    def _update_banner(self):
        conflicts = self.model.conflicts()
        lines = [f"\u26a0 CONFLICT: {c.message()}" for c in conflicts]
        lines += [f"Note: {w}" for w in self.model.warnings]

        if conflicts:
            self.banner.configure(
                text="\n".join(lines) + "\nResolve conflicts before applying or saving.",
                bg="#c0392b", fg="white")
        elif lines:
            self.banner.configure(text="\n".join(lines), bg="#d68910", fg="white")
        else:
            self.banner.configure(text="No conflicting bindings", bg="#1e8449",
                                  fg="white")

    def _selected_action(self):
        selection = self.tree.selection()

        if selection and not selection[0].startswith("group:"):
            return selection[0]

        self.status.set("Select an action row first.")
        return None

    # -- editing --------------------------------------------------------------

    def _clear(self, kind):
        action = self._selected_action()

        if action:
            self.model.unbind(action, kind)
            self.refresh()

    def _clear_pad(self):
        action = self._selected_action()

        if action:
            self.model.unbind(action, BUTTON)
            self.model.unbind(action, AXIS)
            self.refresh()

    def _invert(self):
        action = self._selected_action()

        if action and not self.model.toggle_invert(action):
            self.status.set("Only bound axes can be inverted.")
        else:
            self.refresh()

    def _add_custom(self):
        action = self.custom_text.get().strip()

        try:
            validate_action(action)
        except ValueError as error:
            self.status.set(f"Invalid action: {error}")
            return

        self._custom.add(action)
        self.refresh()
        self.tree.selection_set(action)
        self.status.set(f"Added {action}; now bind an input to it.")

    # -- learn mode (R7) -----------------------------------------------------

    def start_learn(self):
        action = self._selected_action()

        if action is None:
            return

        self.cancel_learn()
        spec = CATALOG_BY_ID.get(action)
        kinds = spec.kinds if spec else (KEY, BUTTON)
        self._learn_action = action
        self.system.set_learning(True)             # no motion / actions meanwhile
        self._session = LearnSession(kinds, self._learn_done,
                                     timeout=self.learn_timeout)

        wanted = {KEY: "a key", BUTTON: "a controller button",
                  AXIS: "a controller stick axis"}
        self.status.set(
            f"Press {' or '.join(wanted[k] for k in kinds)} for '{action}' "
            f"(vehicle controls are paused, {self.learn_timeout:.0f}s)...")

    def cancel_learn(self):
        if self._session is not None:
            self._session.cancel()

    def _on_input(self, data):
        if self._session is not None:
            self._session.handle_input(data)

    def _on_key(self, name):
        if self._session is not None:
            self._session.handle_key(name)

    def tick(self):
        if self._session is not None:
            self._session.check_timeout()

    def _learn_done(self, detected):
        self._session = None
        self.system.set_learning(False)
        action, self._learn_action = self._learn_action, None

        if detected is None:
            self.status.set("Learn mode ended without an input (cancelled or timed out).")
            return

        try:
            binding = self.model.binding_from_detected(action, detected)
            conflicts = self.model.bind(binding)
        except ValueError as error:
            self.status.set(f"Cannot bind: {error}")
            return

        self.refresh()

        if conflicts:
            self.status.set(f"Bound {binding.describe()} to {action} - CONFLICT, see warning.")
        else:
            self.status.set(f"Bound {binding.describe()} to {action}.")

    # -- apply / save / reload ----------------------------------------------

    def apply(self, save):
        conflicts = self.model.conflicts()

        if conflicts:
            messagebox.showwarning(
                "Conflicting bindings",
                "Fix these conflicts first:\n\n"
                + "\n".join(c.message() for c in conflicts))
            return

        try:
            if save:
                data = self.model.save(self.config_manager, self.filename)
            else:
                data = self.model.to_mappings()

            self.system.apply_mappings(data)
        except (OSError, ValueError) as error:
            messagebox.showerror("Bindings", f"Could not apply bindings:\n{error}")
            return

        self.status.set("Saved and applied." if save else "Applied (not saved to file).")

    def reload(self):
        try:
            mappings = self.config_manager.load(self.filename)
        except (OSError, ValueError) as error:
            messagebox.showerror("Bindings", f"Could not load {self.filename}:\n{error}")
            return

        self.model = BindingModel.from_mappings(mappings)
        self._custom.clear()
        self.system.apply_mappings(mappings)
        self.refresh()
        self.status.set(f"Reloaded {self.filename}.")
