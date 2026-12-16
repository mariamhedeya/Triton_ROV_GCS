from vehicle.failsafe import INPUT_LOST, LINK_LOST, Failsafe
from vehicle.motion import NEUTRAL, MotionCommand


def test_neutral_is_centred():
    assert NEUTRAL.to_manual_control() == (0, 0, 500, 0)


def test_scaling_and_clamping():
    cmd = MotionCommand(surge=1.0, sway=-0.5, heave=1.0, yaw=3.0)
    assert cmd.to_manual_control() == (1000, -500, 1000, 1000)
    assert MotionCommand(heave=-1.0).to_manual_control()[2] == 0


def test_failsafe_reasons():
    fs = Failsafe(heartbeat_timeout=3.0, input_timeout=0.5)
    assert fs.evaluate(10.0, 9.5, 9.9) == set()
    assert fs.evaluate(10.0, None, 9.9) == {LINK_LOST}
    assert fs.evaluate(10.0, 5.0, 9.9) == {LINK_LOST}
    assert fs.evaluate(10.0, 9.5, 9.0) == {INPUT_LOST}
    assert fs.evaluate(10.0, 9.5, None) == {INPUT_LOST}
