Phase 1: input and mapping
==========================

``InputManager`` polls pygame joysticks (with dead-zone) and a global pynput
keyboard listener at ``input.polling_rate`` Hz and publishes ``input_update``.
``ActionMapper`` converts it to ``motion_command`` (surge, sway, heave, yaw in
-1..1) and one-shot ``vehicle_action`` / ``payload_action`` events using
``config/mappings.yaml``.

Design choices
--------------

* Controllers are indexed by sorted device id, so "controller 0" is stable
  while devices stay connected.
* Keyboard actions fire once per physical press (auto-repeat is ignored).
* Mapping is data, not code: the Bindings screen edits the same YAML.
