"""Logging setup shared by every module (R12).

By default the ROOT logger is configured, so records from all modules
(``vehicle.*``, ``core.*``, ``bottomside.*`` ...) reach the log file, the
console and the GUI log panel. The logger itself passes DEBUG; each handler
applies its own level, so the GUI panel can show DEBUG while the file and
console stay at the configured level.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
_MARK = "_triton_handler"


def setup_logger(
    name=None,
    log_file="logs/rov.log",
    level=logging.INFO,
    max_bytes=1_048_576,
    backup_count=3,
):
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)

    if isinstance(level, str):
        level = level.upper()

    # Avoid adding duplicate handlers
    if any(getattr(h, _MARK, False) for h in logger.handlers):
        return logger

    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(LOG_FORMAT)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    console_handler = logging.StreamHandler()

    for handler in (file_handler, console_handler):
        handler.setLevel(level)
        handler.setFormatter(formatter)
        setattr(handler, _MARK, True)
        logger.addHandler(handler)

    return logger
