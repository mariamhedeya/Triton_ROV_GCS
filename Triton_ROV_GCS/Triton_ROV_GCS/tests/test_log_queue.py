import logging
import threading

from utils.log_queue import QueueLogHandler, passes


def make_logger(name):
    handler = QueueLogHandler(maxsize=50)
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    return logger, handler


def test_levels_and_filtering():
    logger, handler = make_logger("t.levels")
    logger.debug("d"); logger.info("i"); logger.warning("w"); logger.error("e")
    entries = handler.drain()
    assert [e.levelname for e in entries] == ["DEBUG", "INFO", "WARNING", "ERROR"]
    assert [e.message for e in entries if passes(e, "WARNING")] == ["w", "e"]
    assert handler.drain() == []


def test_logging_from_many_threads_never_blocks_or_loses_order_per_thread():
    logger, handler = make_logger("t.threads")
    handler.queue.maxsize = 0          # unbounded for this test

    def work(n):
        for i in range(20):
            logger.info("t%d-%d", n, i)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    [t.start() for t in threads]; [t.join() for t in threads]
    entries = handler.drain(limit=1000)
    assert len(entries) == 80
    for n in range(4):
        mine = [e.message for e in entries if e.message.startswith(f"t{n}-")]
        assert mine == [f"t{n}-{i}" for i in range(20)]


def test_full_queue_drops_instead_of_blocking_and_exceptions_are_included():
    logger, handler = make_logger("t.full")
    for i in range(60):
        logger.info("x%d", i)
    assert handler.dropped == 10 and len(handler.drain(limit=100)) == 50
    try:
        1 / 0
    except ZeroDivisionError:
        logger.exception("boom")
    [entry] = handler.drain()
    assert "ZeroDivisionError" in entry.message and entry.levelname == "ERROR"
