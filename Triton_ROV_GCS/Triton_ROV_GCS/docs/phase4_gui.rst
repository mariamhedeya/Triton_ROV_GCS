Phase 4: GUI, integration and documentation
===========================================

Toolkit: Tkinter
----------------

Chosen because it ships with Python (no extra dependency on the operator
laptop or a Raspberry Pi), and the architecture already isolates all state in
the event bus, so the GUI is a thin view. Trade-off: plainer widgets than Qt.

Threading (R13)
---------------

Only the Tk thread touches widgets. Worker threads publish to the
``EventBus`` or log through ``utils.log_queue.QueueLogHandler``; one
``after()`` timer in ``gui.app.MainWindow`` drains both. Blocking work
(MAVLink reconnect, admin commands) runs in worker threads.

Screens
-------

* **Status panel (R12)** - ``gui.status_model.StatusModel`` derives a coloured
  row for topside<->bottomside, MAVLink, MNFLTY, cameras and admin, plus
  armed state, mode, depth, attitude, battery and an alert banner (link
  failures, failsafes, offline cameras, payload watchdog, low battery).
* **Log panel (R12)** - severity colours and a level filter. The root logger
  feeds the rotating file (``logs/rov.log``), the console and the panel.
* **Operate (R10, R28)** - arm/disarm, flight-mode list, connection-target
  selectors, and one card per payload (grippers: open/close/stop; pumps:
  speed slider, forward/reverse/stop/toggle) showing active/idle.
* **Cameras (R11)** - 2x2 grid (``gui.camera_grid``); a missing, offline or
  frozen feed (``camera_stale_timeout``) shows "Camera Offline".
* **Bindings (R6, R7, R9)** - see below.
* **Admin** - status, restart service, reboot, power off (with confirmation).

Bindings, learn mode and conflicts
----------------------------------

``core.binding_model.BindingModel`` loads and saves ``mappings.yaml`` and can
be applied live (``RovSystem.apply_mappings``). Any key, controller button or
stick axis can be bound to surge/sway/heave/yaw, arm/disarm, flight modes and
every gripper/pump command, including custom ones such as
``payload:pump_a:forward:60`` and ``payload:pump_b:toggle``.

Learn mode (``core.learn``) uses the Phase 1 data: controller state from
``input_update`` and raw key presses from ``KeyboardManager.set_capture``.
While learning, motion is neutral and no action fires, so pressing the input
cannot move the vehicle. A button held when learning starts is ignored until
released.

Conflicts: two actions on one physical input (axis name and index are treated
as the same input) are flagged in red in the table and in a banner. Apply and
Save are blocked until resolved because the YAML key tables hold one action
per key. Saving keeps the previous file as ``mappings.yaml.bak``.

Clean shutdown (R16)
--------------------

``RovSystem.stop()`` stops input, admin, payloads, video, then MAVLink (final
neutral burst), joins every thread and returns any thread still alive.
``tests/test_shutdown.py`` asserts the list is empty and the UDP socket is
closed; the GUI logs an error if anything leaks.

Safety: while a GUI text field has focus the global keyboard controls are
paused, so typing cannot move the vehicle.
