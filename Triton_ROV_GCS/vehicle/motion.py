"""Motion commands (surge, sway, heave, yaw) and MAVLink scaling."""

from dataclasses import dataclass


def clamp(value, low=-1.0, high=1.0):
    return max(low, min(high, value))


@dataclass(frozen=True)
class MotionCommand:
    """Normalised motion demand, every field in the range -1.0 .. 1.0.

    surge: +forward   sway: +right   heave: +up (ascend)   yaw: +clockwise
    """

    surge: float = 0.0
    sway: float = 0.0
    heave: float = 0.0
    yaw: float = 0.0

    def to_manual_control(self):
        """Return (x, y, z, r) for the MAVLink MANUAL_CONTROL message.

        ArduSub convention: x/y/r are -1000..1000 and z is 0..1000 with
        500 as neutral (0 = full descend, 1000 = full ascend).
        """
        return (
            round(clamp(self.surge) * 1000),
            round(clamp(self.sway) * 1000),
            round(500 + clamp(self.heave) * 500),
            round(clamp(self.yaw) * 1000),
        )


NEUTRAL = MotionCommand()
