# Triton ROV Ground Control Station

Topside GCS (operator GUI, MAVLink, payloads, cameras, admin) plus bottomside
services for the Triton ROV. Design notes: `docs/` (Sphinx).

## Setup

```bash
git clone <repo-url> && cd Triton_ROV_GCS
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Linux GUI needs tkinter:  sudo apt install python3-tk
```

On the bottomside computer use `opencv-python-headless` instead of `opencv-python`.

## Run

Topside (operator laptop):

```bash
python main.py              # GUI
python main.py --console    # text dashboard, no GUI
```

Bottomside (vehicle computer):

```bash
mavproxy.py --master=<fcu> --out=udp:<GCS_IP>:14550
python3 -m bottomside.mnflty_bridge --serial /dev/ttyACM0 --port 9200 --log-file /var/log/mnflty_bridge.log
python3 -m bottomside.camera_streamer --dest <GCS_IP>:5600 --camera 0=0 --camera 1=/dev/video2
sudo python3 -m bottomside.admin_server --token SECRET --sudo
```

Set the same token on the GCS with `TRITON_ADMIN_TOKEN`. `admin_cli.py` is a
command-line front end for the admin channel.

Without hardware: `--camera 0=test` streams a test pattern, and the GUI
connection selector has a "This computer" target.

## Configuration

`config/settings.yaml` (links, video, logging, `gui:` section) and
`config/mappings.yaml` (bindings; edit in the GUI Bindings tab, or by hand).

## GUI tabs

Operate (arm, mode, connection target, payloads) - Cameras (2x2 grid, "Camera
Offline" placeholders) - Bindings (bind any input, learn mode, conflict
warnings, save/apply) - Admin. Status panel and log panel are always visible.

## Tests and docs

```bash
pytest
xvfb-run pytest tests/test_gui_smoke.py     # optional, headless Linux
pip install -r docs/requirements.txt
sphinx-build -b html docs docs/_build/html
```

## Troubleshooting

* "GUI unavailable": install tkinter or use `--console`.
* Logs: `logs/rov.log` (rotating); the GUI log panel can show DEBUG.
