"""Programs that run in the background during a check: the video server, ``ffmpeg``."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Sequence
from types import TracebackType
from typing import IO

STOP_S = 5  # how long a program may take to exit by itself, then it is killed


class Background:
    """Starts a program and stops it on leaving ``with``.

    The output goes to a temporary file; once the program has stopped, ``log`` holds all of it.
    """

    def __init__(self, command: Sequence[str], stdin: int = subprocess.DEVNULL) -> None:
        self.command = list(command)
        self.log = ""
        self._stdin = stdin
        self._output: IO[bytes] | None = None
        self._process: subprocess.Popen[bytes] | None = None

    @property
    def stdin(self) -> IO[bytes]:
        assert self._process is not None and self._process.stdin is not None
        return self._process.stdin

    def _read_output(self) -> str:
        """Only after the program has exited: we share the position in the file with it."""
        assert self._output is not None
        self._output.seek(0)
        return self._output.read().decode(errors="replace")

    def check(self) -> None:
        """RuntimeError with the last lines of the output if the program has already exited."""
        assert self._process is not None
        if self._process.poll() is None:
            return
        lines = self._read_output().strip().splitlines()
        message = f"{self.command[0]} exited with code {self._process.returncode}"
        raise RuntimeError("\n  ".join([message, *lines[-5:]]))

    def __enter__(self) -> Background:
        self._output = tempfile.TemporaryFile()
        try:
            # Its own session: only the stand gets Ctrl+C, and it stops the programs in order.
            self._process = subprocess.Popen(
                self.command,
                stdin=self._stdin,
                stdout=self._output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as e:
            self._output.close()
            raise RuntimeError(f"cannot start {self.command[0]}: {e.strerror}") from e
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        assert self._process is not None and self._output is not None
        self._process.terminate()
        try:
            self._process.wait(STOP_S)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self.log = self._read_output()
        self._output.close()
