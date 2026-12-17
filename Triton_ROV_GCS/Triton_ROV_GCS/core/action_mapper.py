"""Turns raw input_update events into actions (Phase 2 bridge).

Subscribes to "input_update" and publishes:
  motion_command  {surge, sway, heave, yaw, timestamp}   every update
  vehicle_action  {action: arm|disarm|set_mode, mode?}   on button edges
  payload_action  {payload, command, param}  for "payload:<name>:<cmd>[:<n>]"

Phase 4 additions: the mapping can be replaced while running
(update_mappings, used by the Bindings screen) and the mapper can be
suppressed (set_suppressed) so that "learn" mode never moves the vehicle
or fires an action.
"""

DEFAULT_MOTION = {
    "surge": {"controller": 0, "axis": "vertical", "invert": True},
    "sway": {"controller": 0, "axis": "horizontal"},
    "heave": {"controller": 1, "axis": "vertical", "invert": True},
    "yaw": {"controller": 1, "axis": "horizontal"},
}

# (positive key, negative key) for each motion axis
KEYBOARD_AXES = {
    "surge": ("forward", "backward"),
    "sway": ("right", "left"),
    "heave": ("ascend", "descend"),
    "yaw": ("yaw_right", "yaw_left"),
}


def clamp(value, low=-1.0, high=1.0):
    return max(low, min(high, value))


def parse_payload_action(name):
    """'payload:pump_a:forward:60' -> payload_action event data."""
    parts = name.split(":")
    param = int(parts[3]) if len(parts) > 3 else None
    return {"payload": parts[1], "command": parts[2], "param": param}


def parse_action(name):
    """'arm' -> {'action': 'arm'}, 'mode:MANUAL' -> set_mode event."""
    if name.startswith("mode:"):
        return {"action": "set_mode", "mode": name.split(":", 1)[1]}

    return {"action": name}


class ActionMapper:

    def __init__(self, event_bus, motion_mapping=None, button_mapping=None):
        self.event_bus = event_bus
        self._set_mappings(motion_mapping, button_mapping)
        self._previous = {}
        self._resync = False
        self.suppressed = False

    # -- live reconfiguration (Phase 4) ---------------------------------

    def _set_mappings(self, motion_mapping, button_mapping):
        # An explicit empty dict means "nothing bound", not "use defaults".
        self.motion_mapping = (
            DEFAULT_MOTION if motion_mapping is None else motion_mapping
        )
        self.button_mapping = button_mapping or {}

    def update_mappings(self, motion_mapping=None, button_mapping=None):
        """Replace the mapping while running.

        A button that is already held when the mapping changes does not
        fire; it must be released and pressed again.
        """
        self._set_mappings(motion_mapping, button_mapping)
        self._resync = True

    def set_suppressed(self, suppressed):
        """While suppressed: neutral motion, no vehicle/payload actions."""
        self.suppressed = bool(suppressed)

    # -- input handling -----------------------------------------------------

    def handle_input(self, data):
        controllers_by_id = data.get("controllers") or {}
        controllers = [controllers_by_id[k] for k in sorted(controllers_by_id)]
        keyboard = data.get("keyboard") or {}

        if self.suppressed:
            motion = {name: 0.0 for name in KEYBOARD_AXES}
        else:
            motion = {
                name: clamp(
                    self._axis(controllers, self.motion_mapping.get(name))
                    + self._keyboard(keyboard, name)
                )
                for name in KEYBOARD_AXES
            }

        motion["timestamp"] = data.get("timestamp")

        self.event_bus.publish("motion_command", motion)

        edges = self._button_edges(controllers)       # always keeps state fresh

        if self._resync:
            edges, self._resync = [], False

        if self.suppressed:
            return

        for action in edges + list(data.get("actions") or []):
            if action.startswith("payload:"):
                try:
                    self.event_bus.publish(
                        "payload_action", parse_payload_action(action)
                    )
                except (IndexError, ValueError):
                    pass                    # malformed mapping, ignore
            else:
                self.event_bus.publish("vehicle_action", parse_action(action))

    @staticmethod
    def _keyboard(keyboard, name):
        positive, negative = KEYBOARD_AXES[name]
        return float(bool(keyboard.get(positive))) - float(
            bool(keyboard.get(negative))
        )

    @staticmethod
    def _axis(controllers, spec):
        if not spec:
            return 0.0

        index = spec.get("controller", 0)

        if index >= len(controllers):
            return 0.0

        axis = spec["axis"]
        state = controllers[index]

        if isinstance(axis, int):
            axes = state.get("axes", [])
            value = axes[axis] if axis < len(axes) else None
        else:
            value = state.get("mapped_axes", {}).get(axis)

        if value is None:
            return 0.0

        return -value if spec.get("invert") else value

    def _button_edges(self, controllers):
        fired = []

        for action, spec in self.button_mapping.items():
            index = spec.get("controller", 0)
            button = spec["button"]
            pressed = False

            if index < len(controllers):
                buttons = controllers[index].get("buttons", [])
                pressed = button < len(buttons) and bool(buttons[button])

            if pressed and not self._previous.get(action, False):
                fired.append(action)

            self._previous[action] = pressed

        return fired
