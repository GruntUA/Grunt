"""Log files several processes write at once (web server + task worker):
a process that finds the midnight rotation already done follows it - it
reopens the base file instead of writing on into the renamed one."""

import logging
import os
import time

from grunt.logging_config import SharedTimedRotatingFileHandler


def _record(msg: str) -> logging.LogRecord:
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)


def _handler(path) -> SharedTimedRotatingFileHandler:
    h = SharedTimedRotatingFileHandler(str(path), when="midnight", backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(message)s"))
    return h


def test_second_process_follows_the_rotation(tmp_path):
    path = tmp_path / "grunt.log"
    web, worker = _handler(path), _handler(path)  # two processes, one file
    try:
        web.emit(_record("web-day1"))
        worker.emit(_record("worker-day1"))

        # Midnight passes for both; the web server rotates first.
        past = int(time.time()) - 10
        web.rolloverAt = worker.rolloverAt = past
        web.emit(_record("web-day2"))
        worker.emit(_record("worker-day2"))
        web.flush()
        worker.flush()

        rotated = [
            p for p in os.listdir(tmp_path) if p.startswith("grunt.log.") and p[-1].isdigit()
        ]
        assert len(rotated) == 1
        old = (tmp_path / rotated[0]).read_text()
        new = path.read_text()
        assert "web-day1" in old and "worker-day1" in old
        assert "web-day2" in new and "worker-day2" in new  # the worker followed
        assert "day2" not in old
    finally:
        web.close()
        worker.close()
