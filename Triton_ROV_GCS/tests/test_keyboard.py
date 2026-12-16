from types import SimpleNamespace

from input_devices.keyboard import KeyboardManager


def char(c):
    return SimpleNamespace(char=c)


def special(name):
    return SimpleNamespace(char=None, name=name)


def test_hold_keys_and_case_insensitive():
    kb = KeyboardManager()
    kb.on_press(special("up"))
    kb.on_press(char("W"))
    assert kb.get_state()["forward"] and kb.get_state()["ascend"]
    kb.on_release(special("up"))
    assert not kb.get_state()["forward"]


def test_actions_fire_once_despite_auto_repeat():
    kb = KeyboardManager()
    for _ in range(5):
        kb.on_press(special("f1"))
    kb.on_release(special("f1"))
    kb.on_press(special("f3"))
    assert kb.pop_actions() == ["arm", "mode:MANUAL"]
    assert kb.pop_actions() == []


def test_custom_config():
    kb = KeyboardManager({"forward": "i", "actions": {"arm": "f9"}, "modes": {"f8": "POSHOLD"}})
    kb.on_press(char("i"))
    kb.on_press(special("f9"))
    kb.on_press(special("f8"))
    assert kb.get_state()["forward"]
    assert kb.pop_actions() == ["arm", "mode:POSHOLD"]
