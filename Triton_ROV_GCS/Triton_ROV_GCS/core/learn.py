"""Learn mode (R7): detect the next input the operator produces.

Uses the same data the Phase 1 input pipeline already publishes:

* controllers: the ``controllers`` dict of every ``input_update`` event
  (buttons + raw axes), indexed exactly like ActionMapper indexes them
  (sorted by device id) so a learned binding means the same device later;
* keyboard: raw key presses from ``KeyboardManager.set_capture`` (they
  arrive as ``learn_key`` events), because ``input_update`` only carries
  the keys that are already bound to motion.

Pure logic, no GUI and no threads, so it is fully unit-testable.
"""

import time
from dataclasses import dataclass

KEY, BUTTON, AXIS = "key", "button", "axis"


@dataclass(frozen=True)
class Detected:
    kind: str              # key | button | axis
    controller: object     # controller index, or None for keys
    control: object        # key name | button index | raw axis index


class LearnDetector:
    """Finds the first NEW controller button press or axis movement.

    The first update is only a baseline. A button already held when learning
    starts is ignored until it has been released; an axis must move by
    ``axis_threshold`` from its baseline value.
    """

    def __init__(self, kinds=(BUTTON, AXIS), axis_threshold=0.6):
        self.kinds = tuple(kinds)
        self.axis_threshold = axis_threshold
        self._axes = {}          # controller index -> baseline axis values
        self._released = {}      # controller index -> button indices seen up

    @staticmethod
    def _controllers(data):
        by_id = data.get("controllers") or {}
        return [by_id[key] for key in sorted(by_id)]

    def feed(self, data):
        for index, state in enumerate(self._controllers(data)):
            buttons = state.get("buttons") or []
            axes = [0.0 if a is None else a for a in (state.get("axes") or [])]

            if index not in self._axes:                 # first sight: baseline
                self._axes[index] = axes
                self._released[index] = {
                    i for i, pressed in enumerate(buttons) if not pressed
                }
                continue

            released = self._released[index]

            for i, pressed in enumerate(buttons):
                if not pressed:
                    released.add(i)
                elif i in released and BUTTON in self.kinds:
                    return Detected(BUTTON, index, i)

            if AXIS in self.kinds:
                baseline = self._axes[index]
                best, best_delta = None, self.axis_threshold

                for i, value in enumerate(axes):
                    start = baseline[i] if i < len(baseline) else 0.0
                    delta = abs(value - start)

                    if delta >= best_delta:
                        best, best_delta = i, delta

                if best is not None:
                    return Detected(AXIS, index, best)

        return None


class LearnSession:
    """One learn request: waits for an input, a cancel, or a timeout.

    ``on_done(result)`` is called exactly once; ``result`` is a Detected, or
    None when cancelled / timed out.
    """

    def __init__(self, kinds, on_done, timeout=10.0, axis_threshold=0.6,
                 clock=time.monotonic):
        self.kinds = tuple(kinds)
        self.on_done = on_done
        self.clock = clock
        self.deadline = clock() + timeout
        self.detector = LearnDetector(self.kinds, axis_threshold)
        self.finished = False
        self.outcome = None            # detected | cancelled | timeout

    def _finish(self, result, outcome):
        if self.finished:
            return

        self.finished = True
        self.outcome = outcome
        self.on_done(result)

    def handle_input(self, data):
        if self.finished:
            return

        result = self.detector.feed(data)

        if result is not None:
            self._finish(result, "detected")

    def handle_key(self, name):
        if not self.finished and KEY in self.kinds:
            self._finish(Detected(KEY, None, str(name).lower()), "detected")

    def check_timeout(self):
        if not self.finished and self.clock() >= self.deadline:
            self._finish(None, "timeout")

    def cancel(self):
        self._finish(None, "cancelled")

    @property
    def seconds_left(self):
        return max(0.0, self.deadline - self.clock())
