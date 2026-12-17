from core.action_mapper import ActionMapper
from core.binding_model import AXIS, BUTTON, KEY, BindingModel
from core.event_bus import EventBus
from core.learn import Detected, LearnDetector, LearnSession


def pad(buttons=(), axes=()):
    return {"controllers": {7: {"buttons": list(buttons), "axes": list(axes),
                                "mapped_axes": {}}}}


def test_first_update_is_only_a_baseline_and_held_buttons_are_ignored():
    d = LearnDetector()
    assert d.feed(pad([True, False], [0.0, 0.0])) is None       # button 0 held at start
    assert d.feed(pad([True, False], [0.0, 0.0])) is None
    assert d.feed(pad([True, True], [0.0, 0.0])) == Detected(BUTTON, 0, 1)


def test_held_button_counts_after_release_and_axis_needs_real_movement():
    d = LearnDetector()
    d.feed(pad([True], [0.0, 0.0, -1.0]))
    assert d.feed(pad([False], [0.1, 0.0, -1.0])) is None        # noise below threshold
    assert d.feed(pad([True], [0.0, 0.0, -1.0])) == Detected(BUTTON, 0, 0)
    d = LearnDetector()
    d.feed(pad([], [0.0, 0.0, -1.0]))
    assert d.feed(pad([], [0.2, 0.9, -1.0])) == Detected(AXIS, 0, 1)   # biggest mover wins


def test_kinds_filter_and_controller_index_follows_sorted_ids():
    d = LearnDetector(kinds=(AXIS,))
    d.feed({"controllers": {9: {"buttons": [False], "axes": [0.0]},
                            3: {"buttons": [False], "axes": [0.0]}}})
    out = d.feed({"controllers": {9: {"buttons": [True], "axes": [1.0]},
                                  3: {"buttons": [True], "axes": [0.0]}}})
    assert out == Detected(AXIS, 1, 0)           # id 9 is the SECOND controller (index 1)


def test_session_key_timeout_and_cancel():
    done, now = [], [0.0]
    s = LearnSession((KEY,), done.append, timeout=5, clock=lambda: now[0])
    s.handle_input(pad([False], [0.0])); s.handle_input(pad([True], [1.0]))
    assert done == []                            # a key-only session ignores the pad
    s.handle_key("F5"); s.handle_key("x")
    assert done == [Detected(KEY, None, "f5")] and s.outcome == "detected"

    done.clear(); now[0] = 0.0
    s = LearnSession((KEY, BUTTON), done.append, timeout=5, clock=lambda: now[0])
    now[0] = 4.9; s.check_timeout(); assert done == []
    now[0] = 5.0; s.check_timeout(); s.cancel()
    assert done == [None] and s.outcome == "timeout"


def test_learned_axis_becomes_a_named_binding_and_mapper_is_muted_while_learning():
    model = BindingModel(axis_names={"horizontal": 0, "vertical": 1})
    b = model.binding_from_detected("surge", Detected(AXIS, 0, 1))
    assert (b.control, b.invert) == ("vertical", True)
    assert model.binding_from_detected("yaw", Detected(AXIS, 1, 5)).control == 5

    bus, motion, actions = EventBus(), [], []
    bus.subscribe("motion_command", motion.append)
    bus.subscribe("vehicle_action", actions.append)
    mapper = ActionMapper(bus, button_mapping={"arm": {"controller": 0, "button": 0}})
    stick = {"controllers": {0: {"mapped_axes": {"vertical": -1.0}, "axes": [],
                                 "buttons": [True]}},
             "keyboard": {"forward": True}, "actions": ["disarm"]}
    mapper.set_suppressed(True)
    mapper.handle_input(stick)
    bus.process_events()
    assert motion[-1]["surge"] == 0.0 and actions == []          # nothing escapes
    mapper.set_suppressed(False)
    mapper.handle_input(stick)                    # held button must not fire on resume
    bus.process_events()
    assert motion[-1]["surge"] == 1.0 and actions == [{"action": "disarm"}]
