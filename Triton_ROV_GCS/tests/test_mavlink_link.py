"""Link logic against a fake flight controller (no hardware, no threads)."""

from types import SimpleNamespace

from pymavlink import mavutil

from core.event_bus import EventBus
from vehicle.motion import MotionCommand
from vehicle.mavlink_link import MavlinkLink

mav = mavutil.mavlink
ALT_HOLD = {n: v for v, n in mavutil.mode_mapping_sub.items()}["ALT_HOLD"]


class Msg:
    def __init__(self, kind, **fields):
        self._kind = kind
        self.__dict__.update(fields)

    def get_type(self):
        return self._kind

    def get_srcSystem(self):
        return 1

    def get_srcComponent(self):
        return 1


def heartbeat(armed=False, custom_mode=19, type_=mav.MAV_TYPE_SUBMARINE):
    base = mav.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (
        mav.MAV_MODE_FLAG_SAFETY_ARMED if armed else 0)
    return Msg("HEARTBEAT", type=type_, autopilot=mav.MAV_AUTOPILOT_ARDUPILOTMEGA,
               base_mode=base, custom_mode=custom_mode)


class FakeMav:
    def __init__(self):
        self.commands, self.manual, self.heartbeats = [], [], 0

    def command_long_send(self, *args):
        self.commands.append(args)

    def manual_control_send(self, *args):
        self.manual.append(args)

    def heartbeat_send(self, *args):
        self.heartbeats += 1


class FakeMaster:
    def __init__(self):
        self.mav = FakeMav()
        self.inbox = []

    def recv_match(self, blocking=False):
        return self.inbox.pop(0) if self.inbox else None

    def mode_mapping(self):
        return {name: num for num, name in mavutil.mode_mapping_sub.items()}


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def make_link(**kw):
    bus, clock, master = EventBus(), Clock(), FakeMaster()
    link = MavlinkLink(bus, clock=clock, connection_factory=lambda url: master, **kw)
    link.master = master
    return link, bus, clock, master


def events(bus, name):
    out = []
    bus.subscribe(name, out.append)
    return out


def feed(link, clock, *msgs):
    for m in msgs:
        link._handle_message(m, clock())


def test_heartbeat_detection_and_telemetry():
    link, bus, clock, master = make_link()
    status, telem = events(bus, "link_status"), events(bus, "telemetry")
    feed(link, clock, heartbeat(armed=True, custom_mode=19),
         Msg("VFR_HUD", alt=-2.5, heading=90))
    link._publish_status(clock())
    bus.process_events()
    assert status[-1]["connected"] is True and status[-1]["system_id"] == 1
    assert telem[-1]["armed"] is True
    assert telem[-1]["mode"] == "MANUAL"
    assert telem[-1]["depth_m"] == 2.5
    # requested the VFR_HUD stream once on first heartbeat
    assert master.mav.commands[0][2] == mav.MAV_CMD_SET_MESSAGE_INTERVAL


def test_other_gcs_heartbeat_ignored():
    link, bus, clock, _ = make_link()
    feed(link, clock, heartbeat(type_=mav.MAV_TYPE_GCS))
    assert link.last_heartbeat is None


def test_arm_confirmed_by_ack():
    link, bus, clock, master = make_link()
    results = events(bus, "command_result")
    feed(link, clock, heartbeat())
    master.mav.commands.clear()
    link.request_arm()
    link._process_requests(clock())
    sent = master.mav.commands[0]
    assert sent[2] == mav.MAV_CMD_COMPONENT_ARM_DISARM and sent[4] == 1
    feed(link, clock, Msg("COMMAND_ACK", command=mav.MAV_CMD_COMPONENT_ARM_DISARM,
                          result=mav.MAV_RESULT_ACCEPTED))
    bus.process_events()
    assert results[0]["success"] and results[0]["action"] == "arm"
    assert link._pending is None


def test_rejected_command_reports_failure():
    link, bus, clock, master = make_link()
    results = events(bus, "command_result")
    feed(link, clock, heartbeat())
    link.request_arm()
    link._process_requests(clock())
    feed(link, clock, Msg("COMMAND_ACK", command=mav.MAV_CMD_COMPONENT_ARM_DISARM,
                          result=mav.MAV_RESULT_DENIED))
    bus.process_events()
    assert not results[0]["success"] and "DENIED" in results[0]["detail"]


def test_mode_change_confirmed_by_heartbeat():
    link, bus, clock, master = make_link()
    results = events(bus, "command_result")
    feed(link, clock, heartbeat(custom_mode=19))          # MANUAL
    link.request_mode("alt_hold")
    link._process_requests(clock())
    sent = master.mav.commands[-1]
    assert sent[2] == mav.MAV_CMD_DO_SET_MODE
    assert sent[5] == ALT_HOLD
    link._check_pending(clock())
    assert link._pending is not None                       # not yet confirmed
    feed(link, clock, heartbeat(custom_mode=ALT_HOLD))
    link._check_pending(clock())
    bus.process_events()
    assert results[0]["success"] and "heartbeat" in results[0]["detail"]


def test_command_retries_then_times_out():
    link, bus, clock, master = make_link(command_timeout=1.0, command_retries=1)
    results = events(bus, "command_result")
    feed(link, clock, heartbeat())
    master.mav.commands.clear()
    link.request_arm()
    link._process_requests(clock())
    clock.t += 1.1
    link._check_pending(clock())            # retry
    assert len(master.mav.commands) == 2
    clock.t += 1.1
    link._check_pending(clock())            # give up
    bus.process_events()
    assert not results[0]["success"] and "timeout" in results[0]["detail"]


def test_command_without_heartbeat_fails_fast_and_unknown_mode():
    link, bus, clock, _ = make_link()
    results = events(bus, "command_result")
    link.request_arm()
    link._process_requests(clock())
    feed(link, clock, heartbeat())
    link.request_mode("NOPE")
    link._process_requests(clock())
    bus.process_events()
    assert [r["success"] for r in results] == [False, False]
    assert "heartbeat" in results[0]["detail"] and "unknown" in results[1]["detail"]


def test_motion_sent_then_neutral_on_input_loss_and_alert():
    link, bus, clock, master = make_link(input_timeout=0.5)
    alerts = events(bus, "alert")
    feed(link, clock, heartbeat())
    link.set_motion({"surge": 1.0, "heave": 0.5})
    link._update_failsafe(clock())
    link._send_motion(clock())
    assert master.mav.manual[-1][1:5] == (1000, 0, 750, 0)

    clock.t += 1.0                                  # no new input
    feed(link, clock, heartbeat())
    link._update_failsafe(clock())
    link._send_motion(clock())
    assert master.mav.manual[-1][1:5] == (0, 0, 500, 0)
    bus.process_events()
    assert alerts[-1] == {"id": "input_lost", "active": True, "level": "critical",
                          "message": alerts[-1]["message"]}

    link.set_motion(MotionCommand(surge=0.2))       # input returns
    link._update_failsafe(clock())
    bus.process_events()
    assert alerts[-1]["active"] is False
    link._send_motion(clock())
    assert master.mav.manual[-1][1] == 200


def test_link_loss_sends_neutral_and_alerts():
    link, bus, clock, master = make_link(heartbeat_timeout=3.0)
    alerts = events(bus, "alert")
    feed(link, clock, heartbeat())
    link.set_motion({"surge": 1.0})
    clock.t += 4.0
    link.set_motion({"surge": 1.0})                 # input still fresh
    link._update_failsafe(clock())
    link._send_motion(clock())
    bus.process_events()
    assert master.mav.manual[-1][1:5] == (0, 0, 500, 0)
    assert any(a["id"] == "link_lost" and a["active"] for a in alerts)


def test_tick_end_to_end_and_neutral_burst_on_shutdown():
    link, bus, clock, master = make_link(manual_control_rate=20)
    master.inbox.append(heartbeat())
    link.set_motion({"surge": 0.5})
    link._tick()
    assert master.mav.manual and master.mav.heartbeats == 1
    link._send_neutral_burst()
    assert all(m[1:5] == (0, 0, 500, 0) for m in master.mav.manual[-5:])
