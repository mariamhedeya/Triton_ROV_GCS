import pytest

from core.action_mapper import ActionMapper
from core.binding_model import (
    AXIS, BUTTON, CATALOG, KEY, Binding, BindingModel, ConflictError,
    validate_action,
)
from core.config_manager import ConfigManager
from core.event_bus import EventBus
from input_devices.keyboard import KeyboardManager
from shared.mnflty_protocol import Payload

MAPPINGS = {
    "joystick": {
        "axes": {"horizontal": 0, "vertical": 1},
        "buttons": {"arm": {"controller": 0, "button": 9},
                    "payload:pump_a:forward:60": {"controller": 1, "button": 5}},
    },
    "motion": {
        "surge": {"controller": 0, "axis": "vertical", "invert": True},
        "sway": {"controller": 0, "axis": "horizontal"},
        "heave": {"controller": 1, "axis": "vertical", "invert": True},
        "yaw": {"controller": 1, "axis": "horizontal"},
    },
    "keyboard": {
        "forward": "up", "backward": "down", "left": "left", "right": "right",
        "ascend": "w", "descend": "s", "yaw_left": "a", "yaw_right": "d",
        "actions": {"arm": "f1", "disarm": "f2"},
        "modes": {"f3": "MANUAL"},
        "payloads": {"z": "gripper_a:open", "x": "gripper_a:close"},
    },
}


def test_roundtrip_preserves_every_binding():
    model = BindingModel.from_mappings(MAPPINGS)
    assert model.warnings == [] and model.conflicts() == []
    again = BindingModel.from_mappings(model.to_mappings())
    assert {(b.action, b.kind, b.control, b.controller, b.invert) for b in again.bindings} == \
           {(b.action, b.kind, b.control, b.controller, b.invert) for b in model.bindings}
    assert model.get("surge", AXIS).invert is True
    assert model.get("payload:pump_a:forward:60", BUTTON).controller == 1


def test_save_and_load_file_keeps_backup(tmp_path):
    manager = ConfigManager(tmp_path)
    manager.save("mappings.yaml", MAPPINGS)
    model = BindingModel.load(manager)
    model.bind(Binding("disarm", KEY, "F9"))             # key names are lower-cased
    model.save(manager)
    assert (tmp_path / "mappings.yaml.bak").exists()
    reloaded = BindingModel.load(manager)
    assert reloaded.get("disarm", KEY).control == "f9"
    assert manager.load("mappings.yaml")["keyboard"]["actions"]["disarm"] == "f9"


def test_conflicts_detected_warned_and_block_export():
    model = BindingModel.from_mappings(MAPPINGS)
    assert model.bind(Binding("arm", KEY, "f2"))          # f2 is already 'disarm'
    [conflict] = model.conflicts()
    assert conflict.actions == ("arm", "disarm") and "f2" in conflict.source
    assert model.conflicting_actions() == {"arm", "disarm"}
    with pytest.raises(ConflictError):
        model.to_mappings()
    model.bind(Binding("arm", KEY, "f1"))                 # fix it
    assert model.conflicts() == [] and model.to_mappings()


def test_axis_name_and_raw_index_are_the_same_physical_input():
    model = BindingModel.from_mappings(MAPPINGS)
    model.bind(Binding("sway", AXIS, 1, 0))               # axis 1 == 'vertical' == surge
    assert model.conflicting_actions() == {"surge", "sway"}


def test_bind_replaces_same_kind_and_unbind():
    model = BindingModel.from_mappings(MAPPINGS)
    model.bind(Binding("arm", KEY, "q"))
    assert model.get("arm", KEY).control == "q"
    assert model.get("arm", BUTTON).control == 9          # other kind untouched
    assert model.unbind("arm", KEY) and not model.unbind("arm", KEY)
    with pytest.raises(ValueError):
        model.bind(Binding("arm", AXIS, 0))               # arm is not analog
    with pytest.raises(ValueError):
        model.bind(Binding("surge", KEY, "q"))            # surge needs a stick


def test_all_four_payloads_are_bindable_and_valid():          # R28
    payload_actions = [s.id for s in CATALOG if s.id.startswith("payload:")]
    assert {a.split(":")[1] for a in payload_actions} == {"gripper_a", "gripper_b", "pump_a", "pump_b"}
    for action in payload_actions:
        validate_action(action)
    validate_action("payload:pump_b:toggle:40")
    for bad in ("payload:gripper_a:forward", "payload:gripper_a:toggle",
                "payload:pump_a:forward:101", "payload:laser:open", "payload:x", "fly", "mode:"):
        with pytest.raises(ValueError):
            validate_action(bad)
    assert Payload.PUMP_B == 4


def test_exported_mapping_drives_the_phase1_engine():
    model = BindingModel.from_mappings(MAPPINGS)
    model.bind(Binding("arm", KEY, "f6"))
    model.bind(Binding("payload:pump_b:toggle", KEY, "p"))
    model.unbind("forward", KEY)
    data = model.to_mappings()

    keyboard = KeyboardManager(data["keyboard"])
    assert keyboard.action_keys["f6"] == "arm"
    assert keyboard.action_keys["p"] == "payload:pump_b:toggle"
    assert "up" not in keyboard.mapping                    # unbound key really is gone

    bus, fired = EventBus(), []
    bus.subscribe("vehicle_action", fired.append)
    mapper = ActionMapper(bus, data["motion"], data["joystick"]["buttons"])
    pad = {"mapped_axes": {}, "axes": [], "buttons": [False] * 10}
    pad["buttons"][9] = True
    mapper.handle_input({"controllers": {0: pad}, "keyboard": {}, "actions": []})
    bus.process_events()
    assert fired == [{"action": "arm"}]


def test_unbinding_everything_does_not_fall_back_to_defaults():
    model = BindingModel.from_mappings(MAPPINGS)
    for action in ("surge", "sway", "heave", "yaw"):
        model.unbind(action, AXIS)
    data = model.to_mappings()
    assert data["motion"] == {}
    bus, motion = EventBus(), []
    bus.subscribe("motion_command", motion.append)
    mapper = ActionMapper(bus, data["motion"], {})
    pad = {"mapped_axes": {"vertical": -1.0}, "axes": [], "buttons": []}
    mapper.handle_input({"controllers": {0: pad}, "keyboard": {}})
    bus.process_events()
    assert motion[0]["surge"] == 0.0


def test_bad_entries_become_warnings_not_crashes():
    broken = {"joystick": {"buttons": {"fly_away": {"controller": 0, "button": 1},
                                       "arm": {"controller": 0}}},
              "keyboard": {"payloads": {"z": "gripper_a:open", "q": "gripper_a:open"}}}
    model = BindingModel.from_mappings(broken)
    assert len(model.warnings) == 3
    assert model.get("payload:gripper_a:open", KEY).control == "z"
