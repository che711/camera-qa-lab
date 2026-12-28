"""The sudo rule for Jenkins allows the commands of a run and nothing that gives root rights."""

import re
from pathlib import Path

import pytest

from stand.common.netem import apply_commands, load_profiles, setup_commands, teardown_commands

SUDOERS = Path(__file__).resolve().parents[2] / "jenkins" / "sudoers"


def allowed(command):
    text = re.sub(r"^#.*\n", "", SUDOERS.read_text(encoding="utf-8"), flags=re.M)
    _, _, rules = text.replace("\\\n", " ").partition("NOPASSWD:")
    program, *args = command
    for rule in rules.split(", "):
        path, _, pattern = rule.strip().partition(" ")
        assert pattern.startswith("^") and pattern.endswith("$")  # otherwise it is not a regex
        if path == f"/usr/sbin/{program}" and re.fullmatch(pattern, " ".join(args)):
            return True
    return False


@pytest.mark.parametrize("dev", ["eth0", "enp3s0", "enx00e04c680001"])
def test_every_command_of_a_run_is_allowed(dev):
    commands = setup_commands(dev, ingress=True, src="192.0.2.7")
    commands += teardown_commands(dev, ingress=True)
    for profile in load_profiles().values():
        for step in profile.steps:
            commands += apply_commands(dev, step.impairment, ingress=True)
    assert [c for c in commands if not allowed(c)] == []


@pytest.mark.parametrize(
    "command",
    [
        "ip netns exec x sh",  # runs any program
        "ip -batch /tmp/x",
        "ip link del eth0",
        "tc -batch /tmp/x",
        "tc qdisc replace dev eth0 root netem loss 100%",
        "tc qdisc replace dev ifb0 root netem delay 1ms distribution /tmp/x",
        "ethtool -K eth0 gro on -f",
        "sh -c id",
    ],
)
def test_other_commands_are_refused(command):
    assert not allowed(command.split())
