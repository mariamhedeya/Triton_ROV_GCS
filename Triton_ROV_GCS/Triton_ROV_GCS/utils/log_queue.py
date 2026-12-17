"""Thread-safe bridge from the logging module to the GUI log panel (R12, R13).

Any thread may log. The handler only puts a small tuple on a queue; the GUI
thread drains it on a timer and is the only code that touches widgets.
"""

import logging
import queue
from collections import namedtuple

LogEntry = namedtuple("LogEntry", "created levelno levelname name message")

LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


class QueueLogHandler(logging.Handler):

    def __init__(self, maxsize=10000):
        super().__init__(logging.DEBUG)
        self.queue = queue.Queue(maxsize)
        self.dropped = 0

    def emit(self, record):
        try:
            message = record.getMessage()

            if record.exc_info:
                message += "\n" + logging.Formatter().formatException(
                    record.exc_info
                )

            self.queue.put_nowait(LogEntry(
                record.created, record.levelno, record.levelname,
                record.name, message,
            ))
        except queue.Full:
            self.dropped += 1          # never block or raise from logging
        except Exception:
            self.handleError(record)

    def drain(self, limit=500):
        entries = []

        while len(entries) < limit:
            try:
                entries.append(self.queue.get_nowait())
            except queue.Empty:
                break

        return entries


def passes(entry, minimum_level):
    """True if the entry is at least `minimum_level` ('INFO', 'ERROR', ...)."""
    return entry.levelno >= LEVELS.get(minimum_level, logging.DEBUG)
