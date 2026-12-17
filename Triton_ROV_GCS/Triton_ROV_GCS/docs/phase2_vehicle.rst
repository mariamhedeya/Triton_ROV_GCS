Phase 2: vehicle link
=====================

``MavlinkLink`` owns one pymavlink connection in its own thread: heartbeat
supervision, ``MANUAL_CONTROL`` at ``manual_control_rate`` Hz, arm / disarm /
mode with ACK or heartbeat confirmation and retries, and telemetry (depth,
heading, attitude, battery).

Failsafe (``vehicle.failsafe``): no heartbeat for ``heartbeat_timeout`` or no
input for ``input_timeout`` -> neutral ``MANUAL_CONTROL`` plus a critical
``alert``. On shutdown a burst of neutral commands is sent.

``reconnect()`` restarts the link on a new endpoint (GUI connection target).
