import os
import sys

sys.path.insert(0, os.path.abspath(".."))

project = "Triton ROV GCS"
author = "Triton ROV team"

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
    "myst_parser",
]
source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
exclude_patterns = ["_build", "requirements.txt"]
html_theme = "sphinx_rtd_theme"

# Hardware / GUI libraries are not needed to build the docs.
autodoc_mock_imports = [
    "pygame", "pynput", "pymavlink", "serial", "cv2", "tkinter", "numpy",
]
autodoc_member_order = "bysource"
