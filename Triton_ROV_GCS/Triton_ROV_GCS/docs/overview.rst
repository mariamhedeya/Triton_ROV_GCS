Overview
========

Everything communicates through one thread-safe ``EventBus``. Worker threads
only ``publish``; the owner thread (the Tk thread in GUI mode) calls
``process_events()`` and runs the subscribers. ``core.system.RovSystem``
wires all modules together.

====================  =========  ======  ====================
Channel               Transport  Port    Direction
====================  =========  ======  ====================
MAVLink (MAVProxy)    UDP        14550   vehicle <-> GCS
Admin                 TCP        9100    GCS -> bottomside
MNFLTY payloads       TCP        9200    GCS -> bridge
Camera video          UDP        5600    bottomside -> GCS
====================  =========  ======  ====================

Event reference
---------------

========================  =====================================================
Event                     Published by
========================  =====================================================
``input_update``          InputManager (controllers, keyboard, one-shot actions)
``motion_command``        ActionMapper
``vehicle_action``        ActionMapper, GUI (arm, disarm, set_mode)
``payload_action``        ActionMapper, GUI
``link_status`` /         MavlinkLink
``telemetry`` /
``command_result`` /
``alert``
``payload_link`` /        PayloadClient
``payload_status`` /
``payload_result``
``camera_frame`` /        VideoViewer
``camera_status``
``admin_link`` /          AdminMonitor
``admin_result``
``learn_key``             KeyboardManager capture (learn mode)
========================  =====================================================
