"""Bad network profiles and control of ``tc netem``.

The profiles live in ``scenarios/network/profiles.yaml``. This module loads them and builds
the ``tc`` commands that turn them on.

netem only works on the outgoing traffic of an interface. For the computer the camera stream is
incoming, so with ``ingress=True`` the incoming traffic is redirected to a virtual IFB interface,
and netem sits on its output. With ``src`` only the traffic from that IP is affected: the rest of
the computer's network works as usual.

See the commands without root::

    python -m stand.common.netem list
    python -m stand.common.netem show tunnel --dev enx0 --ingress --src 192.168.1.129
"""

from __future__ import annotations

import argparse
import contextlib
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

import yaml

DEFAULT_PROFILES = Path(__file__).resolve().parents[2] / "scenarios" / "network" / "profiles.yaml"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

Command = list[str]
Runner = Callable[[Command], None]


def _num(x: float) -> str:
    """20.0 -> '20', 0.1 -> '0.1'."""
    return f"{x:g}"


def _is_number(x: object) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


@dataclass(frozen=True)
class Impairment:
    """The netem rules for one stretch of time. Zeros mean no impairment."""

    delay_ms: float = 0
    jitter_ms: float = 0
    loss_pct: float = 0
    rate_kbit: int | None = None

    def __post_init__(self) -> None:
        for name in ("delay_ms", "jitter_ms", "loss_pct"):
            value = getattr(self, name)
            if not _is_number(value) or value < 0:
                raise ValueError(f"{name}: expected a number >= 0, got {value!r}")
        if self.jitter_ms > self.delay_ms:
            raise ValueError(
                f"jitter_ms ({self.jitter_ms}) is greater than delay_ms ({self.delay_ms}): "
                "the delay would go below zero"
            )
        if self.loss_pct > 100:
            raise ValueError(f"loss_pct: expected 0–100, got {self.loss_pct!r}")
        if self.rate_kbit is not None and (
            not isinstance(self.rate_kbit, int)
            or isinstance(self.rate_kbit, bool)
            or self.rate_kbit <= 0
        ):
            raise ValueError(f"rate_kbit: expected an integer > 0, got {self.rate_kbit!r}")

    def netem_args(self) -> list[str]:
        args: list[str] = []
        if self.delay_ms:
            args += ["delay", f"{_num(self.delay_ms)}ms"]
            if self.jitter_ms:
                args.append(f"{_num(self.jitter_ms)}ms")
        if self.loss_pct:
            args += ["loss", f"{_num(self.loss_pct)}%"]
        if self.rate_kbit is not None:
            args += ["rate", f"{self.rate_kbit}kbit"]
        return args

    def describe(self) -> str:
        parts = []
        if self.delay_ms:
            jitter = f" ± {_num(self.jitter_ms)}" if self.jitter_ms else ""
            parts.append(f"{_num(self.delay_ms)}{jitter} ms")
        if self.loss_pct:
            parts.append(f"loss {_num(self.loss_pct)}%")
        if self.rate_kbit is not None:
            parts.append(f"{self.rate_kbit} kbit/s")
        return ", ".join(parts) or "no impairment"


@dataclass(frozen=True)
class Step:
    duration_s: float | None  # None: until the end of the test
    impairment: Impairment


@dataclass(frozen=True)
class Profile:
    name: str
    title: str
    steps: tuple[Step, ...]

    @property
    def is_static(self) -> bool:
        return len(self.steps) == 1 and self.steps[0].duration_s is None

    @property
    def duration_s(self) -> float | None:
        """Length of a profile made of steps; None for a constant profile."""
        if self.is_static:
            return None
        return sum(s.duration_s or 0 for s in self.steps)


_IMPAIRMENT_KEYS = frozenset(Impairment.__dataclass_fields__)


def _impairment(params: dict[str, Any], where: str) -> Impairment:
    unknown = sorted(set(params) - _IMPAIRMENT_KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown fields {unknown}")
    try:
        return Impairment(**params)
    except ValueError as e:
        raise ValueError(f"{where}: {e}") from e


def load_profiles(path: Path | str = DEFAULT_PROFILES) -> dict[str, Profile]:
    """Loads the profiles from YAML. A typo in a field name is an error, not a silent zero."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), dict):
        raise ValueError(f"{path}: expected a profiles key with a mapping of profiles")

    profiles: dict[str, Profile] = {}
    stepped: dict[str, tuple[str, list[Any]]] = {}

    for name, body in raw["profiles"].items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ValueError(f"profile {name!r}: the name must be snake_case in Latin letters")
        if not isinstance(body, dict):
            raise ValueError(f"profile {name}: expected a mapping")
        body = dict(body)
        title = str(body.pop("title", name))
        if "steps" in body:
            steps = body.pop("steps")
            if body:
                raise ValueError(f"profile {name}: extra fields next to steps: {sorted(body)}")
            if not isinstance(steps, list) or not steps:
                raise ValueError(f"profile {name}: steps must be a non-empty list")
            stepped[name] = (title, steps)
        else:
            imp = _impairment(body, f"profile {name}")
            profiles[name] = Profile(name, title, (Step(None, imp),))

    # Steps refer only to constant profiles, so the order in the file does not matter.
    for name, (title, raw_steps) in stepped.items():
        steps = []
        for i, raw_step in enumerate(raw_steps, start=1):
            where = f"profile {name}, step {i}"
            if not isinstance(raw_step, dict):
                raise ValueError(f"{where}: expected a mapping")
            params = dict(raw_step)
            duration = params.pop("duration_s", None)
            if not _is_number(duration) or duration <= 0:
                raise ValueError(f"{where}: duration_s must be a number > 0, got {duration!r}")
            base: dict[str, Any] = {}
            if "use" in params:
                ref = params.pop("use")
                if ref not in profiles or not profiles[ref].is_static:
                    raise ValueError(f"{where}: use: {ref!r}: no such profile without steps")
                base = asdict(profiles[ref].steps[0].impairment)
            steps.append(Step(float(duration), _impairment({**base, **params}, where)))
        profiles[name] = Profile(name, title, tuple(steps))

    return profiles


# --- tc commands -------------------------------------------------------------


def setup_commands(
    dev: str, *, ingress: bool = False, ifb: str = "ifb0", src: str | None = None
) -> list[Command]:
    """Prepares the interface. Outgoing traffic needs no preparation."""
    if not ingress:
        return []
    match = ["protocol", "ip", "flower", "src_ip", src] if src else ["matchall"]
    return [
        # GRO merges incoming packets into one big packet, and netem would drop them in batches.
        ["ethtool", "-K", dev, "gro", "off"],
        ["ip", "link", "add", ifb, "type", "ifb"],
        ["ip", "link", "set", ifb, "up"],
        ["tc", "qdisc", "add", "dev", dev, "handle", "ffff:", "ingress"],
        ["tc", "filter", "add", "dev", dev, "parent", "ffff:", *match,
         "action", "mirred", "egress", "redirect", "dev", ifb],
    ]  # fmt: skip


def apply_commands(
    dev: str, imp: Impairment, *, ingress: bool = False, ifb: str = "ifb0"
) -> list[Command]:
    """Turns the rules on. ``replace`` changes them on the fly, without breaking the traffic."""
    target = ifb if ingress else dev
    args = imp.netem_args()
    if imp.rate_kbit is None:
        # Unlike delay and loss, the old rate would stay in force without an explicit zero.
        args += ["rate", "0kbit"]
    return [["tc", "qdisc", "replace", "dev", target, "root", "netem", *args]]


def teardown_commands(dev: str, *, ingress: bool = False, ifb: str = "ifb0") -> list[Command]:
    """Puts the interface back into its original state."""
    if not ingress:
        return [["tc", "qdisc", "del", "dev", dev, "root"]]
    return [
        ["ethtool", "-K", dev, "gro", "on"],  # the Linux default
        ["tc", "qdisc", "del", "dev", dev, "ingress"],
        ["ip", "link", "del", ifb],
    ]


def run_command(cmd: Command) -> None:
    subprocess.run(cmd, check=True, capture_output=True, text=True)


class Netem:
    """Turns profiles on for an interface; cleans up after itself on leaving ``with``.

    ::

        with Netem("enx0", ingress=True) as net:
            net.play(profiles["tunnel"])
    """

    def __init__(
        self,
        dev: str,
        *,
        ingress: bool = False,
        ifb: str = "ifb0",
        src: str | None = None,
        sudo: bool = False,
        run: Runner = run_command,
    ) -> None:
        if src and not ingress:
            raise ValueError("src: filtering by IP works only for incoming traffic (ingress=True)")
        self.dev = dev
        self.ingress = ingress
        self.ifb = ifb
        self.src = src
        self._prefix = ["sudo", "-n"] if sudo else []
        self._run = run

    def _exec(self, cmds: list[Command]) -> None:
        for cmd in cmds:
            self._run(self._prefix + cmd)

    def setup(self) -> None:
        # The previous run may have crashed and left its rules behind.
        self.teardown()
        self._exec(setup_commands(self.dev, ingress=self.ingress, ifb=self.ifb, src=self.src))

    def apply(self, imp: Impairment) -> None:
        self._exec(apply_commands(self.dev, imp, ingress=self.ingress, ifb=self.ifb))

    def teardown(self) -> None:
        """Removes the rules. Skips what is not there: a command may fail, that is fine."""
        for cmd in teardown_commands(self.dev, ingress=self.ingress, ifb=self.ifb):
            with contextlib.suppress(subprocess.CalledProcessError):
                self._run(self._prefix + cmd)

    def play(
        self,
        profile: Profile,
        *,
        sleep: Callable[[float], None] = time.sleep,
        on_step: Callable[[int, Step], None] | None = None,
    ) -> None:
        """Turns on the steps of a profile one by one. A constant profile is simply turned on."""
        for i, step in enumerate(profile.steps):
            self.apply(step.impairment)
            if on_step:
                on_step(i, step)
            if step.duration_s is not None:
                sleep(step.duration_s)

    def __enter__(self) -> Netem:
        self.setup()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.teardown()


# --- CLI ---------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.common.netem")
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list the profiles")
    show = sub.add_parser("show", help="tc commands for a profile, without running them")
    show.add_argument("name")
    show.add_argument("--dev", required=True, help="interface, for example enx0 or eth1")
    show.add_argument("--ingress", action="store_true", help="impair incoming traffic (via IFB)")
    show.add_argument("--ifb", default="ifb0")
    show.add_argument("--src", help="only traffic from this IP (together with --ingress)")
    args = parser.parse_args(argv)

    profiles = load_profiles(args.profiles)

    if args.cmd == "list":
        for p in profiles.values():
            if p.is_static:
                summary = p.steps[0].impairment.describe()
            else:
                summary = f"steps: {len(p.steps)}, {_num(p.duration_s or 0)} s in total"
            print(f"{p.name:<12} {p.title}: {summary}")
        return 0

    if args.name not in profiles:
        print(f"no profile {args.name!r}; available: {', '.join(profiles)}", file=sys.stderr)
        return 2
    profile = profiles[args.name]
    opts = {"ingress": args.ingress, "ifb": args.ifb}

    def show_cmds(cmds: list[Command]) -> None:
        for cmd in cmds:
            print(" ".join(cmd))

    print("# setup")
    show_cmds(setup_commands(args.dev, src=args.src, **opts))
    for i, step in enumerate(profile.steps, start=1):
        length = "until the test ends" if step.duration_s is None else f"{_num(step.duration_s)} s"
        print(f"# step {i}: {step.impairment.describe()}, {length}")
        show_cmds(apply_commands(args.dev, step.impairment, **opts))
    print("# cleanup")
    show_cmds(teardown_commands(args.dev, **opts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
