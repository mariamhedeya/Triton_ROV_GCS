Testing
=======

.. code-block:: bash

   pip install -r requirements.txt
   pytest                              # whole suite
   xvfb-run pytest tests/test_gui_smoke.py   # GUI smoke test on a headless box

``test_gui_smoke`` is skipped without tkinter and a display;
``test_shutdown`` is skipped without pymavlink (and pygame/pynput for the
input part).
