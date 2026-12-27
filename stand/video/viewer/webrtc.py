"""A viewer in the browser: opens the MediaMTX player and records all it received over WebRTC.

The browser is the installed Google Chrome: the Chromium bundled with Playwright may lack H.264.
The recording inside the page is done by ``webrtc.js``.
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
    # When the player got the decoded frame, by the computer clock, Unix. The time the frame waited
    # in the browser's buffer (jitter buffer) is already included.
    arrived_us: int
    jpeg: bytes


@dataclass(frozen=True)
class Recording:
    frames: list[BrowserFrame]
    # The last getStats() of every connection: video reception (inbound-rtp) and ``codec``. More
    # than one entry means that the video broke off and the player connected again.
    stats: list[dict[str, Any]]
    browser: str  # Chrome version


@contextmanager
def _own_temp_dir() -> Iterator[None]:
    """Temporary files of Playwright and Chrome go to a folder that we delete.

    They clean up after themselves only if not interrupted: Ctrl+C while Chrome was starting used to
    leave its profile in /tmp.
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
    """Records ``seconds`` seconds from the first frame on. RuntimeError if it did not open."""
    try:
        with _own_temp_dir(), sync_playwright() as playwright:
            # The stand handles Ctrl+C: otherwise the browser would close before we close it.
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
        raise RuntimeError(f"the viewer got no video: {e.message.splitlines()[0]}") from e
    frames = [
        BrowserFrame(arrived_us=round(arrived_ms * 1000), jpeg=base64.b64decode(jpeg))
        for arrived_ms, jpeg in saved["frames"]
    ]
    return Recording(frames, saved["stats"], version)
