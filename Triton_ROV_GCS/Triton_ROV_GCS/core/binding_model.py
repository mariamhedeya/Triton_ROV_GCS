"""Binding model behind the Bindings screen (R6, R9). No GUI code here.

A *binding* links one physical input to one *action*:

  action id                         input kinds
  --------------------------------  -----------------------------------------
  surge sway heave yaw              controller axis        (analog)
  forward backward left right ...   keyboard key           (hold to move)
  arm, disarm                       key or controller button
  mode:MANUAL, mode:ALT_HOLD ...    key or controller button
  payload:<payload>:<command>[:n]   key or controller button
                                    (gripper_a/b: open close stop;
                                     pump_a/b: forward reverse stop toggle)

The model loads from / saves to the same ``mappings.yaml`` structure the
Phase 1 mapping engine (ActionMapper, KeyboardManager) already reads, so a
saved file works unchanged after a restart and ``to_mappings()`` can be
applied live.

Conflicts (R9): two actions bound to the same input. They are reported by
``conflicts()``; ``to_mappings()`` refuses to export while any exist,
because the YAML key -> action tables cannot hold two actions per key.
"""

import copy
import logging
from dataclasses import dataclass

from core.action_mapper import DEFAULT_MOTION, parse_payload_action
from input_devices.keyboard import DEFAULT_ACTIONS, DEFAULT_KEYS
from shared.mnflty_protocol import PUMPS, resolve_payload, validate_command

logger = logging.getLogger(__name__)

KEY, BUTTON, AXIS = "key", "button", "axis"

MOTION_AXES = ("surge", "sway", "heave", "yaw")
MOTION_KEYS = tuple(DEFAULT_KEYS)
MODES = ("MANUAL", "STABILIZE", "ALT_HOLD", "POSHOLD", "SURFACE")
GRIPPERS = ("gripper_a", "gripper_b")
PUMP_NAMES = ("pump_a", "pump_b")

SAVE_HEADER = (
    "Written by the Triton GCS Bindings screen.\n"
    "The previous file was kept next to this one as mappings.yaml.bak."
)


class ConflictError(ValueError):
    """Raised when exporting bindings that contain conflicts."""


# ----------------------------------------------------------------------
# Action catalogue
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class ActionSpec:
    id: str
    label: str
    group: str
    kinds: tuple


def _build_catalog():
    specs = []

    for name in MOTION_AXES:
        specs.append(ActionSpec(
            name, f"{name.capitalize()} (stick axis)", "Motion", (AXIS,)))

    labels = {
        "forward": "Forward", "backward": "Backward", "left": "Sway left",
        "right": "Sway right", "ascend": "Ascend", "descend": "Descend",
        "yaw_left": "Yaw left", "yaw_right": "Yaw right",
    }

    for name in MOTION_KEYS:
        specs.append(ActionSpec(
            name, f"{labels[name]} (key)", "Motion keys", (KEY,)))

    both = (KEY, BUTTON)
    specs.append(ActionSpec("arm", "Arm vehicle", "Vehicle", both))
    specs.append(ActionSpec("disarm", "Disarm vehicle", "Vehicle", both))

    for mode in MODES:
        specs.append(ActionSpec(
            f"mode:{mode}", f"Flight mode {mode}", "Flight mode", both))

    for payload in GRIPPERS + PUMP_NAMES:
        commands = (
            ("open", "close", "stop") if payload in GRIPPERS
            else ("forward", "reverse", "stop", "toggle")
        )
        title = payload.replace("_", " ").title()

        for command in commands:
            specs.append(ActionSpec(
                f"payload:{payload}:{command}",
                f"{title} {command}",
                "Payloads",
                both,
            ))

    return specs


CATALOG = _build_catalog()
CATALOG_BY_ID = {spec.id: spec for spec in CATALOG}


def validate_action(action):
    """Raise ValueError unless the GCS understands this action id."""
    if action in MOTION_AXES or action in MOTION_KEYS:
        return

    if action in ("arm", "disarm"):
        return

    if action.startswith("mode:"):
        if not action[5:].strip():
            raise ValueError("mode name is missing")
        return

    if action.startswith("payload:"):
        try:
            data = parse_payload_action(action)
        except (IndexError, ValueError) as error:
            raise ValueError(f"malformed payload action: {action!r}") from error

        command = data["command"].lower()
        param = data["param"]

        if command == "toggle":
            if resolve_payload(data["payload"]) not in PUMPS:
                raise ValueError("toggle is only supported by pumps")

            if param is not None and not 0 <= param <= 100:
                raise ValueError("pump speed must be 0..100")
            return

        validate_command(data["payload"], command, param)
        return

    raise ValueError(f"unknown action: {action!r}")


# ----------------------------------------------------------------------
# Bindings
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Binding:
    action: str
    kind: str                  # KEY | BUTTON | AXIS
    control: object            # key name | button index | axis name or index
    controller: int = 0        # BUTTON / AXIS only
    invert: bool = False       # AXIS only

    def describe(self):
        if self.kind == KEY:
            return f"Key {self.control}"

        what = "button" if self.kind == BUTTON else "axis"
        text = f"Pad {self.controller} {what} {self.control}"

        if self.kind == AXIS and self.invert:
            text += " (inverted)"

        return text


@dataclass(frozen=True)
class Conflict:
    source: str
    actions: tuple

    def message(self):
        return f"{self.source} is bound to {' and '.join(self.actions)}"


class BindingModel:

    def __init__(self, axis_names=None, base=None):
        self.axis_names = dict(axis_names or {})
        self.base = copy.deepcopy(base) if base else {}
        self.warnings = []
        self._bindings = {}                 # (action, kind) -> Binding

    # -- queries ------------------------------------------------------------

    @property
    def bindings(self):
        return list(self._bindings.values())

    def get(self, action, kind):
        return self._bindings.get((action, kind))

    def all_actions(self):
        """Catalogue actions first, then any custom ones present."""
        ids = [spec.id for spec in CATALOG]
        extras = sorted({
            b.action for b in self._bindings.values()
            if b.action not in CATALOG_BY_ID
        })
        return ids + extras

    def _source(self, binding):
        """Normalised physical input, so axis 1 and 'vertical' match."""
        if binding.kind == KEY:
            return (KEY, str(binding.control).lower())

        control = binding.control

        if binding.kind == AXIS and not isinstance(control, int):
            control = self.axis_names.get(control, control)

        return (binding.kind, binding.controller, control)

    @staticmethod
    def source_text(binding):
        if binding.kind == KEY:
            return f"Key {binding.control}"

        what = "button" if binding.kind == BUTTON else "axis"
        return f"Pad {binding.controller} {what} {binding.control}"

    def conflicts(self):
        groups = {}

        for binding in self._bindings.values():
            groups.setdefault(self._source(binding), []).append(binding)

        return [
            Conflict(self.source_text(items[0]),
                     tuple(sorted(b.action for b in items)))
            for items in groups.values() if len(items) > 1
        ]

    def conflicting_actions(self):
        return {a for c in self.conflicts() for a in c.actions}

    def conflicts_for(self, action):
        return [c for c in self.conflicts() if action in c.actions]

    # -- editing ------------------------------------------------------------

    def bind(self, binding):
        """Bind an input to an action (replacing that action's previous
        binding of the same kind). Returns the conflicts it caused."""
        validate_action(binding.action)

        spec = CATALOG_BY_ID.get(binding.action)
        allowed = spec.kinds if spec else (KEY, BUTTON)

        if binding.kind not in allowed:
            raise ValueError(
                f"{binding.action} cannot be bound to a {binding.kind}"
            )

        if binding.kind == KEY:
            binding = Binding(binding.action, KEY, str(binding.control).lower())

        self._bindings[(binding.action, binding.kind)] = binding
        return self.conflicts_for(binding.action)

    def unbind(self, action, kind):
        return self._bindings.pop((action, kind), None) is not None

    def toggle_invert(self, action):
        binding = self.get(action, AXIS)

        if binding is None:
            return False

        self._bindings[(action, AXIS)] = Binding(
            action, AXIS, binding.control, binding.controller,
            not binding.invert,
        )
        return True

    def binding_from_detected(self, action, detected, invert=None):
        """Turn a learn-mode result (core.learn.Detected) into a Binding."""
        if detected.kind == KEY:
            return Binding(action, KEY, detected.control)

        if detected.kind == BUTTON:
            return Binding(action, BUTTON, int(detected.control),
                           detected.controller)

        control = detected.control

        for name, index in self.axis_names.items():
            if index == control:
                control = name
                break

        if invert is None:
            invert = action in ("surge", "heave")   # stick forward = negative

        return Binding(action, AXIS, control, detected.controller, invert)

    # -- loading ------------------------------------------------------------

    def _load(self, make):
        try:
            binding = make()
            validate_action(binding.action)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            self.warnings.append(f"ignored invalid binding ({error})")
            return

        slot = (binding.action, binding.kind)

        if slot in self._bindings:
            self.warnings.append(
                f"{binding.action} has several {binding.kind} inputs; "
                f"keeping {self._bindings[slot].control!r}, "
                f"dropping {binding.control!r}"
            )
            return

        self._bindings[slot] = binding

    @classmethod
    def from_mappings(cls, mappings):
        mappings = mappings or {}
        joystick = mappings.get("joystick") or {}
        model = cls(joystick.get("axes"), mappings)

        motion = mappings.get("motion")

        if motion is None:
            motion = DEFAULT_MOTION

        for name, spec in motion.items():
            model._load(lambda n=name, s=spec: Binding(
                n, AXIS, s["axis"], int(s.get("controller", 0)),
                bool(s.get("invert", False))))

        keyboard = mappings.get("keyboard") or {}

        for name in MOTION_KEYS:
            key = keyboard.get(name, DEFAULT_KEYS[name])

            if key not in (None, ""):
                model._load(lambda n=name, k=key: Binding(
                    n, KEY, str(k).lower()))

        if any(s in keyboard for s in ("actions", "modes", "payloads")):
            for action, key in (keyboard.get("actions") or {}).items():
                model._load(lambda a=action, k=key: Binding(
                    str(a), KEY, str(k).lower()))

            for key, mode in (keyboard.get("modes") or {}).items():
                model._load(lambda k=key, m=mode: Binding(
                    f"mode:{m}", KEY, str(k).lower()))

            for key, spec in (keyboard.get("payloads") or {}).items():
                model._load(lambda k=key, s=spec: Binding(
                    f"payload:{s}", KEY, str(k).lower()))
        else:
            for key, action in DEFAULT_ACTIONS.items():
                model._load(lambda k=key, a=action: Binding(a, KEY, k))

        for action, spec in (joystick.get("buttons") or {}).items():
            model._load(lambda a=action, s=spec: Binding(
                str(a), BUTTON, int(s["button"]), int(s.get("controller", 0))))

        for warning in model.warnings:
            logger.warning("Bindings: %s", warning)

        return model

    @classmethod
    def load(cls, config_manager, filename="mappings.yaml"):
        return cls.from_mappings(config_manager.load(filename))

    # -- exporting ----------------------------------------------------------

    def to_mappings(self):
        """Return a full mappings dict (everything not edited here is kept)."""
        conflicts = self.conflicts()

        if conflicts:
            raise ConflictError(
                "; ".join(conflict.message() for conflict in conflicts)
            )

        order = {action: i for i, action in enumerate(self.all_actions())}
        ordered = sorted(self._bindings.values(), key=lambda b: order[b.action])

        result = copy.deepcopy(self.base)
        joystick = result.setdefault("joystick", {})
        keyboard = result.setdefault("keyboard", {})

        buttons, motion = {}, {}
        actions, modes, payloads = {}, {}, {}
        motion_keys = {name: "" for name in MOTION_KEYS}

        for b in ordered:
            if b.kind == BUTTON:
                buttons[b.action] = {"controller": b.controller,
                                     "button": b.control}

            elif b.kind == AXIS:
                spec = {"controller": b.controller, "axis": b.control}

                if b.invert:
                    spec["invert"] = True

                motion[b.action] = spec

            elif b.action in MOTION_KEYS:
                motion_keys[b.action] = b.control

            elif b.action.startswith("mode:"):
                modes[b.control] = b.action[len("mode:"):]

            elif b.action.startswith("payload:"):
                payloads[b.control] = b.action[len("payload:"):]

            else:
                actions[b.action] = b.control

        joystick["buttons"] = buttons
        result["motion"] = motion
        keyboard.update(motion_keys)
        keyboard["actions"] = actions
        keyboard["modes"] = modes
        keyboard["payloads"] = payloads

        return result

    def save(self, config_manager, filename="mappings.yaml"):
        """Write the bindings to disk (keeping a .bak) and return the data."""
        data = self.to_mappings()
        config_manager.backup(filename)
        config_manager.save(filename, data, header=SAVE_HEADER)
        self.base = copy.deepcopy(data)
        return data
