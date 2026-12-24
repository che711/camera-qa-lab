"""Профили плохой сети и управление ``tc netem``.

Профили лежат в ``scenarios/network/profiles.yaml``. Здесь — их загрузка и
команды ``tc``, которые эти профили включают.

netem работает только на исходящем трафике интерфейса. Поток камеры для
компьютера входящий, поэтому с ``ingress=True`` входящий трафик заворачивается
на виртуальный интерфейс IFB, и netem стоит на его выходе. С ``src`` — только
трафик с этого IP: остальная сеть компьютера работает как обычно.

Посмотреть команды без root::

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
    """Правила netem на один отрезок времени. Нули — без искажений."""

    delay_ms: float = 0
    jitter_ms: float = 0
    loss_pct: float = 0
    rate_kbit: int | None = None

    def __post_init__(self) -> None:
        for name in ("delay_ms", "jitter_ms", "loss_pct"):
            value = getattr(self, name)
            if not _is_number(value) or value < 0:
                raise ValueError(f"{name}: ожидается число >= 0, получено {value!r}")
        if self.jitter_ms > self.delay_ms:
            raise ValueError(
                f"jitter_ms ({self.jitter_ms}) больше delay_ms ({self.delay_ms}): "
                "задержка ушла бы в минус"
            )
        if self.loss_pct > 100:
            raise ValueError(f"loss_pct: ожидается 0–100, получено {self.loss_pct!r}")
        if self.rate_kbit is not None and (
            not isinstance(self.rate_kbit, int)
            or isinstance(self.rate_kbit, bool)
            or self.rate_kbit <= 0
        ):
            raise ValueError(f"rate_kbit: ожидается целое > 0, получено {self.rate_kbit!r}")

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
            parts.append(f"{_num(self.delay_ms)}{jitter} мс")
        if self.loss_pct:
            parts.append(f"потери {_num(self.loss_pct)}%")
        if self.rate_kbit is not None:
            parts.append(f"{self.rate_kbit} кбит/с")
        return ", ".join(parts) or "без искажений"


@dataclass(frozen=True)
class Step:
    duration_s: float | None  # None — до конца теста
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
        """Длительность профиля из шагов; у постоянного профиля — None."""
        if self.is_static:
            return None
        return sum(s.duration_s or 0 for s in self.steps)


_IMPAIRMENT_KEYS = frozenset(Impairment.__dataclass_fields__)


def _impairment(params: dict[str, Any], where: str) -> Impairment:
    unknown = sorted(set(params) - _IMPAIRMENT_KEYS)
    if unknown:
        raise ValueError(f"{where}: неизвестные поля {unknown}")
    try:
        return Impairment(**params)
    except ValueError as e:
        raise ValueError(f"{where}: {e}") from e


def load_profiles(path: Path | str = DEFAULT_PROFILES) -> dict[str, Profile]:
    """Загружает профили из YAML. Опечатка в имени поля — ошибка, а не тихий ноль."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), dict):
        raise ValueError(f"{path}: ожидается ключ profiles со словарём профилей")

    profiles: dict[str, Profile] = {}
    stepped: dict[str, tuple[str, list[Any]]] = {}

    for name, body in raw["profiles"].items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ValueError(f"профиль {name!r}: имя — snake_case латиницей")
        if not isinstance(body, dict):
            raise ValueError(f"профиль {name}: ожидается словарь")
        body = dict(body)
        title = str(body.pop("title", name))
        if "steps" in body:
            steps = body.pop("steps")
            if body:
                raise ValueError(f"профиль {name}: рядом со steps лишние поля {sorted(body)}")
            if not isinstance(steps, list) or not steps:
                raise ValueError(f"профиль {name}: steps — непустой список")
            stepped[name] = (title, steps)
        else:
            imp = _impairment(body, f"профиль {name}")
            profiles[name] = Profile(name, title, (Step(None, imp),))

    # Шаги ссылаются только на постоянные профили, поэтому порядок в файле не важен.
    for name, (title, raw_steps) in stepped.items():
        steps = []
        for i, raw_step in enumerate(raw_steps, start=1):
            where = f"профиль {name}, шаг {i}"
            if not isinstance(raw_step, dict):
                raise ValueError(f"{where}: ожидается словарь")
            params = dict(raw_step)
            duration = params.pop("duration_s", None)
            if not _is_number(duration) or duration <= 0:
                raise ValueError(f"{where}: duration_s — число > 0, получено {duration!r}")
            base: dict[str, Any] = {}
            if "use" in params:
                ref = params.pop("use")
                if ref not in profiles or not profiles[ref].is_static:
                    raise ValueError(f"{where}: use: {ref!r} — нет такого профиля без шагов")
                base = asdict(profiles[ref].steps[0].impairment)
            steps.append(Step(float(duration), _impairment({**base, **params}, where)))
        profiles[name] = Profile(name, title, tuple(steps))

    return profiles


# --- команды tc --------------------------------------------------------------


def setup_commands(
    dev: str, *, ingress: bool = False, ifb: str = "ifb0", src: str | None = None
) -> list[Command]:
    """Подготовка интерфейса. Для исходящего трафика ничего не нужно."""
    if not ingress:
        return []
    match = ["protocol", "ip", "flower", "src_ip", src] if src else ["matchall"]
    return [
        # GRO склеивает входящие пакеты в один большой, и netem терял бы их пачками.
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
    """Включить правила. ``replace`` меняет их на лету, без обрыва трафика."""
    target = ifb if ingress else dev
    args = imp.netem_args()
    if imp.rate_kbit is None:
        # Скорость, в отличие от задержки и потерь, без явного нуля осталась бы от прошлых правил.
        args += ["rate", "0kbit"]
    return [["tc", "qdisc", "replace", "dev", target, "root", "netem", *args]]


def teardown_commands(dev: str, *, ingress: bool = False, ifb: str = "ifb0") -> list[Command]:
    """Вернуть интерфейс в исходное состояние."""
    if not ingress:
        return [["tc", "qdisc", "del", "dev", dev, "root"]]
    return [
        ["ethtool", "-K", dev, "gro", "on"],  # как в Linux по умолчанию
        ["tc", "qdisc", "del", "dev", dev, "ingress"],
        ["ip", "link", "del", ifb],
    ]


def run_command(cmd: Command) -> None:
    subprocess.run(cmd, check=True, capture_output=True, text=True)


class Netem:
    """Включает профили на интерфейсе; при выходе из ``with`` убирает за собой.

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
            raise ValueError("src: отбор по IP есть только для входящего трафика (ingress=True)")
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
        # Прошлый прогон мог упасть и оставить свои правила.
        self.teardown()
        self._exec(setup_commands(self.dev, ingress=self.ingress, ifb=self.ifb, src=self.src))

    def apply(self, imp: Impairment) -> None:
        self._exec(apply_commands(self.dev, imp, ingress=self.ingress, ifb=self.ifb))

    def teardown(self) -> None:
        """Убирает правила. Чего нет — пропускает: команда может упасть, это нормально."""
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
        """Включает шаги профиля по очереди. Постоянный профиль просто включается."""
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
    sub.add_parser("list", help="список профилей")
    show = sub.add_parser("show", help="команды tc для профиля, без запуска")
    show.add_argument("name")
    show.add_argument("--dev", required=True, help="интерфейс, например enx0 или eth1")
    show.add_argument("--ingress", action="store_true", help="портить входящий трафик (через IFB)")
    show.add_argument("--ifb", default="ifb0")
    show.add_argument("--src", help="только трафик с этого IP (вместе с --ingress)")
    args = parser.parse_args(argv)

    profiles = load_profiles(args.profiles)

    if args.cmd == "list":
        for p in profiles.values():
            if p.is_static:
                summary = p.steps[0].impairment.describe()
            else:
                summary = f"шагов: {len(p.steps)}, всего {_num(p.duration_s or 0)} с"
            print(f"{p.name:<12} {p.title}: {summary}")
        return 0

    if args.name not in profiles:
        print(f"нет профиля {args.name!r}; есть: {', '.join(profiles)}", file=sys.stderr)
        return 2
    profile = profiles[args.name]
    opts = {"ingress": args.ingress, "ifb": args.ifb}

    def show_cmds(cmds: list[Command]) -> None:
        for cmd in cmds:
            print(" ".join(cmd))

    print("# подготовка")
    show_cmds(setup_commands(args.dev, src=args.src, **opts))
    for i, step in enumerate(profile.steps, start=1):
        length = "до конца теста" if step.duration_s is None else f"{_num(step.duration_s)} с"
        print(f"# шаг {i}: {step.impairment.describe()}, {length}")
        show_cmds(apply_commands(args.dev, step.impairment, **opts))
    print("# уборка")
    show_cmds(teardown_commands(args.dev, **opts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
