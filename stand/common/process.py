"""Программы, которые работают в фоне, пока идёт проверка: сервер видео, ``ffmpeg``."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Sequence
from types import TracebackType
from typing import IO

STOP_S = 5  # столько программа завершается сама, потом её убивают


class Background:
    """Запускает программу и останавливает её при выходе из ``with``.

    Вывод собирается во временный файл, после остановки он весь в ``log``.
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
        """Только когда программа завершилась: место в файле у нас с ней общее."""
        assert self._output is not None
        self._output.seek(0)
        return self._output.read().decode(errors="replace")

    def check(self) -> None:
        """RuntimeError с последними строками вывода, если программа уже завершилась."""
        assert self._process is not None
        if self._process.poll() is None:
            return
        lines = self._read_output().strip().splitlines()
        message = f"{self.command[0]} завершился с кодом {self._process.returncode}"
        raise RuntimeError("\n  ".join([message, *lines[-5:]]))

    def __enter__(self) -> Background:
        self._output = tempfile.TemporaryFile()
        try:
            # Своя сессия: Ctrl+C получает только стенд и сам останавливает программы по порядку.
            self._process = subprocess.Popen(
                self.command,
                stdin=self._stdin,
                stdout=self._output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as e:
            self._output.close()
            raise RuntimeError(f"не запускается {self.command[0]}: {e.strerror}") from e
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
