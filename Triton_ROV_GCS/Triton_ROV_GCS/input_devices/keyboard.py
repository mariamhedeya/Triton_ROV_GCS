
import threading
from collections import deque

DEFAULT_KEYS = {
    "forward": "up",
    "backward": "down",
    "left": "left",
    "right": "right",
    "ascend": "w",
    "descend": "s",
    "yaw_left": "a",
    "yaw_right": "d",
}

# One-shot actions: key name -> action string understood by ActionMapper
DEFAULT_ACTIONS = {
    "f1": "arm",
    "f2": "disarm",
    "f3": "mode:MANUAL",
    "f4": "mode:STABILIZE",
    "f5": "mode:ALT_HOLD",
    # Payloads: "payload:<payload>:<command>[:<param>]"
    "z": "payload:gripper_a:open",
    "x": "payload:gripper_a:close",
    "c": "payload:gripper_b:open",
    "v": "payload:gripper_b:close",
    "r": "payload:pump_a:forward",
    "y": "payload:pump_a:reverse",
    "t": "payload:pump_a:stop",
    "f": "payload:pump_b:forward",
    "h": "payload:pump_b:reverse",
    "g": "payload:pump_b:stop",
}


class KeyboardManager:

    def __init__(self, config=None):
        self.keys = {name: False for name in DEFAULT_KEYS}
        self.held = set()
        self.pending_actions = deque()

        self.lock = threading.Lock()
        self.listener = None
        self.enabled = True
        self._capture = None

        self._configure(config)

    def _configure(self, config):
        config = config or {}

        # Hold-to-move keys: key name -> motion name. A null/empty entry
        # means "unbound".
        self.mapping = {}

        for name, default in DEFAULT_KEYS.items():
            key = config.get(name, default)

            if key not in (None, ""):
                self.mapping[str(key).lower()] = name

        # One-shot action keys
        if "actions" in config or "modes" in config or "payloads" in config:
            self.action_keys = {
                str(key).lower(): action
                for action, key in (config.get("actions") or {}).items()
            }
            self.action_keys.update({
                str(key).lower(): f"mode:{mode}"
                for key, mode in (config.get("modes") or {}).items()
            })
            self.action_keys.update({
                str(key).lower(): f"payload:{spec}"
                for key, spec in (config.get("payloads") or {}).items()
            })
        else:
            self.action_keys = dict(DEFAULT_ACTIONS)

    def update_config(self, config):
        """Apply a new key mapping while running (Bindings screen)."""
        with self.lock:
            self._configure(config)
            self._reset_locked()

    def set_enabled(self, enabled):
        """Disable while the operator types into a GUI text field, so typing
        'w' or 's' cannot move the vehicle (pynput listens globally)."""
        with self.lock:
            self.enabled = bool(enabled)

            if not self.enabled:
                self._reset_locked()

    def set_capture(self, callback):
        """Learn mode: while set, every physical key press is passed to
        callback(name) and nothing else happens (no motion, no actions)."""
        with self.lock:
            self._capture = callback
            self._reset_locked()

    @staticmethod
    def _key_name(key):
        char = getattr(key, "char", None)

        if char:
            return char.lower()

        name = getattr(key, "name", None)
        return name.lower() if name else None

    def start(self):
        if self.listener is not None:
            return

        # Imported here so the module (and its tests) load on machines
        # without a display.
        from pynput import keyboard

        self.listener = keyboard.Listener(
            on_press=self.on_press,
            on_release=self.on_release
        )

        self.listener.start()

    def on_press(self, key):
        name = self._key_name(key)

        if name is None:
            return

        captured = None

        with self.lock:
            if not self.enabled:
                return

            if self._capture is not None:
                if name not in self.held:
                    captured = self._capture

                self.held.add(name)
            else:
                motion = self.mapping.get(name)

                if motion:
                    self.keys[motion] = True

                # Fire an action once per physical press (ignore auto-repeat)
                action = self.action_keys.get(name)

                if action and name not in self.held:
                    self.pending_actions.append(action)

                self.held.add(name)

        if captured is not None:
            captured(name)                  # outside the lock

    def on_release(self, key):
        name = self._key_name(key)

        if name is None:
            return

        with self.lock:
            motion = self.mapping.get(name)

            if motion:
                self.keys[motion] = False

            self.held.discard(name)

    def get_state(self):
        with self.lock:
            return self.keys.copy()

    def pop_actions(self):
        with self.lock:
            actions = list(self.pending_actions)
            self.pending_actions.clear()
            return actions

    def _reset_locked(self):
        for key in self.keys:
            self.keys[key] = False

        self.held.clear()
        self.pending_actions.clear()

    def reset(self):
        with self.lock:
            self._reset_locked()

    def stop(self):
        self.reset()

        if self.listener and self.listener.is_alive():
            self.listener.stop()
            self.listener.join(timeout=2)

        self.listener = None
