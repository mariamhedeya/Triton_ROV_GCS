"""Small shared Tk helpers."""

STATE_COLORS = {
    "ok": "#2ecc71",
    "warn": "#f1c40f",
    "down": "#e74c3c",
    "unknown": "#95a5a6",
}


def guard_text_entry(widget, system):
    """Pause the global keyboard controls while a text field has focus.

    pynput listens system-wide, so typing 'w' or 's' into a GUI field would
    otherwise also ascend/descend the vehicle.
    """
    widget.bind("<FocusIn>", lambda _e: system.set_keyboard_enabled(False), add="+")
    widget.bind("<FocusOut>", lambda _e: system.set_keyboard_enabled(True), add="+")
