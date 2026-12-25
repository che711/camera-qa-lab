"""Зритель в браузере: открывает плеер MediaMTX и записывает всё, что тот получил по WebRTC.

Браузер — установленный Google Chrome: во встроенном Chromium из Playwright может не быть H.264.
Запись внутри страницы ведёт ``webrtc.js``.
"""

from __future__ import annotations

import base64
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import Error, sync_playwright

SCRIPT = Path(__file__).with_suffix(".js")
FIRST_FRAME_S = 20


@dataclass(frozen=True)
class BrowserFrame:
    # Когда раскодированный кадр получил плеер, по часам компьютера, Unix. Время, которое кадр
    # ждал в буфере браузера (jitter buffer), сюда уже входит.
    arrived_us: int
    jpeg: bytes


@dataclass(frozen=True)
class Recording:
    frames: list[BrowserFrame]
    # Последний getStats() каждого соединения: приём видео (inbound-rtp) и ``codec``. Больше одной
    # записи — видео обрывалось, и плеер подключался заново.
    stats: list[dict[str, Any]]
    browser: str  # версия Chrome


@contextmanager
def _own_temp_dir() -> Iterator[None]:
    """Временные файлы Playwright и Chrome — в папке, которую удаляем мы.

    Сами они убирают за собой, только если их не прервали: Ctrl+C во время запуска Chrome
    оставлял в /tmp его профиль.
    """
    before = os.environ.get("TMPDIR")
    with tempfile.TemporaryDirectory(prefix="viewer-") as path:
        os.environ["TMPDIR"] = path
        try:
            yield
        finally:
            if before is None:
                del os.environ["TMPDIR"]
            else:
                os.environ["TMPDIR"] = before


def record(player_url: str, seconds: float) -> Recording:
    """Записывает ``seconds`` секунд, считая от первого кадра. Не открылось — RuntimeError."""
    try:
        with _own_temp_dir(), sync_playwright() as playwright:
            # Ctrl+C обрабатывает стенд: иначе браузер закрылся бы раньше, чем мы его закроем.
            browser = playwright.chromium.launch(channel="chrome", handle_sigint=False)
            try:
                page = browser.new_page()
                page.add_init_script(path=SCRIPT)
                page.goto(player_url)
                page.wait_for_function("recorder.started()", timeout=FIRST_FRAME_S * 1000)
                time.sleep(seconds)
                saved = page.evaluate("recorder.stop()")
                version = browser.version
            finally:
                browser.close()
    except Error as e:
        raise RuntimeError(f"зритель не получил видео: {e.message.splitlines()[0]}") from e
    frames = [
        BrowserFrame(arrived_us=round(arrived_ms * 1000), jpeg=base64.b64decode(jpeg))
        for arrived_ms, jpeg in saved["frames"]
    ]
    return Recording(frames, saved["stats"], version)
