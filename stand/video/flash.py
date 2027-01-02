"""Builds the camera firmware and puts it on the camera, the first step of ``make hil``.

The tests must check the code that is in the firmware project now, not what was uploaded last time.
A folder without the source code is the copy of Jenkins: there the camera keeps its firmware.
"""

from __future__ import annotations

import argparse
import pwd
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.video.boards import guard_off, only_run
from stand.video.camera import Camera, update_password
from stand.video.run import find_camera

FILE = Path("build") / "p4-camera.bin"
# Places in the file: the description of the app is right after two headers, 24 and 8 bytes.
VERSION = slice(48, 80)
CONFIRM_S = 60  # usually 10 s after the camera has come back

JENKINS = Path("/var/lib/jenkins/p4-camera")


@dataclass(frozen=True)
class Build:
    firmware: bytes = field(repr=False)
    password: str = field(repr=False)  # must not get into the terminal and the report

    @property
    def version(self) -> str:
        return self.firmware[VERSION].split(b"\0")[0].decode()

    def is_on(self, fw: dict[str, Any]) -> bool:
        """The camera reports the build time to the minute, the file holds the same text."""
        built = datetime.strptime(fw["built"], "%d.%m.%Y %H:%M")
        texts = f"{built:%b} {built.day:2} {built.year}", f"{built:%H:%M}:"
        return self.version == fw["version"] and all(t.encode() in self.firmware for t in texts)


def compile_firmware(project: Path, idf: Path) -> None:
    if not (idf / "export.sh").exists():
        raise RuntimeError(f"no ESP-IDF in {idf}: give its folder, make hil IDF=<folder>")
    script = '. "$1/export.sh" > /dev/null && idf.py -C "$2" build'
    if subprocess.run(["bash", "-c", script, "bash", idf, project]).returncode:
        raise RuntimeError("the firmware was not built, the camera keeps the old one")


def put(camera: Camera, build: Build) -> None:
    """Uploads the firmware, unless the camera runs it already, and waits for the confirmation."""
    fw = camera.status()["fw"]
    if build.is_on(fw):
        print(f"the camera already runs this build: {fw['version']} of {fw['built']}")
    else:
        print(f"the camera runs {fw['version']} of {fw['built']}, uploading {build.version}")
        code, answer = camera.upload(build.firmware, build.password)
        if code != 200:
            raise RuntimeError(f"the camera refused the firmware: {code}, {answer}")
        camera.wait_boot(time.monotonic())
    deadline = time.monotonic() + CONFIRM_S
    while True:
        # No answer: the new firmware has crashed, and the camera is going back to the old one.
        with suppress(OSError, HTTPException, ValueError):
            fw = camera.status()["fw"]
            if not fw["trial"]:
                break
        if time.monotonic() > deadline:
            raise RuntimeError(f"the camera did not confirm the firmware in {CONFIRM_S} s")
        time.sleep(0.5)
    if not build.is_on(fw):
        raise RuntimeError(f"the camera went back to {fw['version']} of {fw['built']}")
    print(f"on the camera: {fw['version']} of {fw['built']}")


def copy_for_jenkins(project: Path) -> None:
    """Jenkins cannot read the home folder. With an old file it skips the tests of the update."""
    try:
        pwd.getpwnam("jenkins")
    except KeyError:
        return
    for file in (FILE, Path("main") / "secrets.h"):
        command = ["sudo", "-n", "install", "-D", "-o", "jenkins", "-g", "jenkins", "-m", "600"]
        command += [str(project / file), str(JENKINS / file)]
        if subprocess.run(command).returncode:
            # Not an error: the camera is ready for the tests.
            command.remove("-n")
            print(f"WARNING: Jenkins has an old copy, do it yourself: {' '.join(command)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--firmware", type=Path, required=True, help="the firmware project")
    parser.add_argument("--idf", type=Path, required=True, help="the folder of ESP-IDF")
    args = parser.parse_args(argv)
    project = args.firmware.resolve()
    if not (project / "CMakeLists.txt").exists():
        print(f"no source code in {project}: the camera keeps its firmware")
        return 0
    try:
        password = update_password(project)
        compile_firmware(project, args.idf)
        camera = Camera(find_camera(args.camera, project))
        with only_run(camera.url), guard_off(camera):
            put(camera, Build((project / FILE).read_bytes(), password))
        copy_for_jenkins(project)
    except (OSError, HTTPException, RuntimeError, AssertionError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
