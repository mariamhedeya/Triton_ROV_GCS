"""Failsafe decision logic (R24). Pure functions, no I/O, easy to test."""

LINK_LOST = "link_lost"
INPUT_LOST = "input_lost"

FAILSAFE_MESSAGES = {
    LINK_LOST: "MAVLink heartbeat lost - sending neutral commands",
    INPUT_LOST: "Controller/keyboard input lost - sending neutral commands",
}


class Failsafe:

    def __init__(self, heartbeat_timeout=3.0, input_timeout=0.5):
        self.heartbeat_timeout = heartbeat_timeout
        self.input_timeout = input_timeout

    def evaluate(self, now, last_heartbeat, last_input):
        """Return the set of failsafe reasons that are active right now."""
        reasons = set()

        if (
            last_heartbeat is None
            or now - last_heartbeat > self.heartbeat_timeout
        ):
            reasons.add(LINK_LOST)

        if last_input is None or now - last_input > self.input_timeout:
            reasons.add(INPUT_LOST)

        return reasons
