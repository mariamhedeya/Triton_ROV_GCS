from core.action_mapper import ActionMapper, parse_action
from core.event_bus import EventBus


def make_data(c0=None, c1=None, keyboard=None, actions=None):
    controllers = {}
    for i, c in enumerate([c0, c1]):
        if c is not None:
            controllers[i + 10] = {
                "mapped_axes": c.get("axes", {}),
                "axes": [],
                "buttons": c.get("buttons", []),
            }
    return {"controllers": controllers, "keyboard": keyboard or {},
            "actions": actions or [], "timestamp": 1.0}


def collect(bus, event):
    out = []
    bus.subscribe(event, out.append)
    return out


def test_stick_mapping_inverts_vertical():
    bus = EventBus()
    motion = collect(bus, "motion_command")
    mapper = ActionMapper(bus)
    mapper.handle_input(make_data(
        c0={"axes": {"vertical": -1.0, "horizontal": 0.5}},
        c1={"axes": {"vertical": 0.5, "horizontal": -0.25}},
    ))
    bus.process_events()
    m = motion[0]
    assert (m["surge"], m["sway"], m["heave"], m["yaw"]) == (1.0, 0.5, -0.5, -0.25)


def test_keyboard_adds_and_clamps():
    bus = EventBus()
    motion = collect(bus, "motion_command")
    mapper = ActionMapper(bus)
    mapper.handle_input(make_data(
        c0={"axes": {"vertical": -1.0}},
        keyboard={"forward": True, "ascend": True, "yaw_left": True},
    ))
    bus.process_events()
    m = motion[0]
    assert m["surge"] == 1.0 and m["heave"] == 1.0 and m["yaw"] == -1.0


def test_missing_controller_and_none_axis_are_neutral():
    bus = EventBus()
    motion = collect(bus, "motion_command")
    mapper = ActionMapper(bus)
    mapper.handle_input(make_data(c0={"axes": {"vertical": None}}))
    mapper.handle_input(make_data())
    bus.process_events()
    assert all(m[k] == 0.0 for m in motion for k in ("surge", "sway", "heave", "yaw"))


def test_button_fires_once_per_press_and_keyboard_actions_pass_through():
    bus = EventBus()
    actions = collect(bus, "vehicle_action")
    mapper = ActionMapper(bus, button_mapping={"arm": {"controller": 0, "button": 1}})
    pressed = make_data(c0={"buttons": [False, True]})
    mapper.handle_input(pressed)
    mapper.handle_input(pressed)
    mapper.handle_input(make_data(c0={"buttons": [False, False]}))
    mapper.handle_input(make_data(actions=["mode:MANUAL"]))
    bus.process_events()
    assert actions == [{"action": "arm"}, {"action": "set_mode", "mode": "MANUAL"}]


def test_parse_action():
    assert parse_action("disarm") == {"action": "disarm"}
    assert parse_action("mode:ALT_HOLD") == {"action": "set_mode", "mode": "ALT_HOLD"}


def test_payload_actions_go_to_payload_event():
    from core.action_mapper import parse_payload_action
    bus = EventBus()
    payload, vehicle = collect(bus, "payload_action"), collect(bus, "vehicle_action")
    mapper = ActionMapper(bus, button_mapping={
        "payload:pump_a:forward:60": {"controller": 0, "button": 0}})
    mapper.handle_input(make_data(c0={"buttons": [True]}, actions=["payload:gripper_b:close", "arm"]))
    bus.process_events()
    assert payload == [
        {"payload": "pump_a", "command": "forward", "param": 60},
        {"payload": "gripper_b", "command": "close", "param": None}]
    assert vehicle == [{"action": "arm"}]
    assert parse_payload_action("payload:pump_b:stop")["param"] is None
