import os
import subprocess
import sys
import time

import pytest

from stand.common import process
from stand.common.process import Background


def test_stops_program_on_exit():
    with Background(["sleep", "60"]) as program:
        pid = program._process.pid
        program.check()  # running, so it says nothing
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_kills_program_that_ignores_stop(monkeypatch):
    monkeypatch.setattr(process, "STOP_S", 0.1)
    code = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1); input()"
    command = [sys.executable, "-u", "-c", code]
    with Background(command, stdin=subprocess.PIPE) as program:
        deadline = time.monotonic() + 10
        while not os.fstat(program._output.fileno()).st_size and time.monotonic() < deadline:
            time.sleep(0.01)
    assert program._process.returncode == -9


def test_shows_output_of_failed_program():
    with Background(["sh", "-c", "echo the port is busy; exit 3"]) as program:
        program._process.wait()
        with pytest.raises(RuntimeError, match=r"code 3\n  the port is busy"):
            program.check()


def test_keeps_output_after_stop():
    with Background(["echo", "done"]) as program:
        program._process.wait()
    assert program.log == "done\n"


def test_says_which_program_is_missing():
    with pytest.raises(RuntimeError, match="no-such-program"), Background(["no-such-program"]):
        pass
