import subprocess
from dataclasses import replace

import pytest

from stand.common.netem import (
    DEFAULT_PROFILES,
    Impairment,
    Netem,
    apply_commands,
    load_profiles,
    main,
)

# --- profiles from the repository ----------------------------------------------


@pytest.fixture(scope="module")
def profiles():
    return load_profiles(DEFAULT_PROFILES)


def test_repo_profiles_match_design_doc(profiles):
    """The starting numbers from the project document; changed on purpose, along with this test."""
    expected = {
        "good_wifi": Impairment(delay_ms=20, loss_pct=0.1),
        "busy_wifi": Impairment(delay_ms=50, jitter_ms=30, loss_pct=2),
        "lte_rural": Impairment(delay_ms=80, jitter_ms=40, loss_pct=1, rate_kbit=2000),
        "weak_3g": Impairment(delay_ms=200, jitter_ms=80, loss_pct=1, rate_kbit=500),
    }
    for name, imp in expected.items():
        assert profiles[name].is_static
        assert profiles[name].steps[0].impairment == imp


def test_busy_wifi_is_split_into_loss_and_jitter(profiles):
    """Each of the two profiles is busy_wifi minus one cause, or they could not be compared."""
    busy, loss, jitter = (
        profiles[name].steps[0].impairment for name in ("busy_wifi", "loss_only", "jitter_only")
    )
    assert loss == replace(busy, jitter_ms=0)
    assert jitter == replace(busy, loss_pct=0)


def test_tunnel_drops_for_5_seconds(profiles):
    tunnel = profiles["tunnel"]
    outage = [s for s in tunnel.steps if s.impairment.loss_pct == 100]
    assert [s.duration_s for s in outage] == [5]
    assert tunnel.steps[0].impairment == profiles["good_wifi"].steps[0].impairment


def test_staircase_rate_falls_every_20s(profiles):
    steps = profiles["staircase"].steps
    rates = [s.impairment.rate_kbit for s in steps]
    assert rates == sorted(rates, reverse=True)
    assert len(set(rates)) == len(rates)
    assert {s.duration_s for s in steps} == {20}


# --- loading YAML ---------------------------------------------------------------


def write(tmp_path, text):
    path = tmp_path / "profiles.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_steps_may_reference_profile_defined_later(tmp_path):
    path = write(
        tmp_path,
        """
profiles:
  flap:
    steps:
      - {duration_s: 1, use: base, loss_pct: 50}
  base:
    delay_ms: 10
""",
    )
    flap = load_profiles(path)["flap"]
    assert flap.steps[0].impairment == Impairment(delay_ms=10, loss_pct=50)
    assert flap.duration_s == 1


@pytest.mark.parametrize(
    ("yaml_text", "error"),
    [
        ("profiles:\n  a: {delay: 20}\n", "unknown fields"),
        ("profiles:\n  a: {delay_ms: 10, jitter_ms: 20}\n", "jitter_ms"),
        ("profiles:\n  a: {loss_pct: 101}\n", "loss_pct"),
        ("profiles:\n  a: {rate_kbit: 0}\n", "rate_kbit"),
        ("profiles:\n  a: {rate_kbit: 1.5}\n", "rate_kbit"),
        ("profiles:\n  LTE: {delay_ms: 1}\n", "snake_case"),
        ("profiles:\n  a: {steps: [{use: b}]}\n  b: {}\n", "duration_s"),
        ("profiles:\n  a: {steps: [{duration_s: 1, use: nope}]}\n", "nope"),
        ("profiles:\n  a: {steps: [{duration_s: 1}]}\n  b: {steps: [{duration_s: 1, use: a}]}\n",
         "without steps"),
        ("profiles:\n  a: {steps: [], delay_ms: 1}\n", "extra fields"),
        ("nothing: here\n", "profiles"),
    ],
)  # fmt: skip
def test_rejects_bad_yaml(tmp_path, yaml_text, error):
    with pytest.raises(ValueError, match=error):
        load_profiles(write(tmp_path, yaml_text))


# --- tc commands ----------------------------------------------------------------


def test_netem_args():
    assert Impairment(delay_ms=80, jitter_ms=40, loss_pct=1, rate_kbit=2000).netem_args() == [
        "delay", "80ms", "40ms", "loss", "1%", "rate", "2000kbit",
    ]  # fmt: skip
    assert Impairment(delay_ms=20, loss_pct=0.1).netem_args() == ["delay", "20ms", "loss", "0.1%"]
    assert Impairment(loss_pct=100).netem_args() == ["loss", "100%"]
    assert Impairment().netem_args() == []


def test_rate_limit_does_not_stick_to_next_profile():
    # tc replace resets delay and loss by itself, but not the rate.
    assert apply_commands("eth1", Impairment(delay_ms=20))[0][-2:] == ["rate", "0kbit"]
    assert apply_commands("eth1", Impairment(rate_kbit=500))[0][-2:] == ["rate", "500kbit"]


def test_ingress_filter_by_camera_ip():
    run = FakeRunner()
    Netem("wlan0", ingress=True, src="192.168.1.129", run=run).setup()
    cmds = [" ".join(c) for c in run.calls]
    assert (
        "tc filter add dev wlan0 parent ffff: protocol ip flower src_ip 192.168.1.129 "
        "action mirred egress redirect dev ifb0" in cmds
    )
    assert not any("matchall" in c for c in cmds)
    # Packet merging is off during the run, and the cleanup turns it back on.
    gro = [c for c in cmds if c.startswith("ethtool")]
    assert gro == ["ethtool -K wlan0 gro on", "ethtool -K wlan0 gro off"]

    with pytest.raises(ValueError, match="src"):
        Netem("wlan0", src="192.168.1.129")


def test_apply_targets_ifb_for_ingress():
    imp = Impairment(delay_ms=20)
    assert apply_commands("eth1", imp)[0][:5] == ["tc", "qdisc", "replace", "dev", "eth1"]
    assert apply_commands("eth1", imp, ingress=True, ifb="ifb3")[0][4] == "ifb3"


class FakeRunner:
    """Records the commands instead of running them; fails on the given ones, like the real tc."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, cmd):
        self.calls.append(cmd)
        if any(word in cmd for word in self.fail_on):
            raise subprocess.CalledProcessError(2, cmd)


def test_controller_ingress_lifecycle(profiles):
    run = FakeRunner(fail_on=("del",))  # there is nothing to remove on a clean interface
    sleeps = []
    with Netem("enx0", ingress=True, sudo=True, run=run) as net:
        net.play(profiles["tunnel"], sleep=sleeps.append)

    cmds = [" ".join(c) for c in run.calls]
    assert all(c.startswith("sudo -n ") for c in cmds)
    assert sleeps == [30, 5, 30]
    assert [c for c in cmds if "replace" in c] == [
        "sudo -n tc qdisc replace dev ifb0 root netem delay 20ms loss 0.1% rate 0kbit",
        "sudo -n tc qdisc replace dev ifb0 root netem loss 100% rate 0kbit",
        "sudo -n tc qdisc replace dev ifb0 root netem delay 20ms loss 0.1% rate 0kbit",
    ]
    # Cleanup both before and after: the previous run may have left its rules.
    assert cmds.count("sudo -n ip link del ifb0") == 2
    assert cmds[-1] == "sudo -n ip link del ifb0"
    assert "matchall action mirred egress redirect dev ifb0" in " ".join(cmds)


def test_controller_cleans_up_on_error():
    run = FakeRunner()
    with pytest.raises(RuntimeError), Netem("veth0", run=run) as net:
        net.apply(Impairment(delay_ms=5))
        raise RuntimeError("the test failed")
    assert run.calls[-1] == ["tc", "qdisc", "del", "dev", "veth0", "root"]


def test_static_profile_does_not_sleep(profiles):
    sleeps = []
    Netem("veth0", run=FakeRunner()).play(profiles["lte_rural"], sleep=sleeps.append)
    assert sleeps == []


def test_cli(capsys):
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "lte_rural" in out
    assert "80 ± 40 ms, loss 1%, 2000 kbit/s" in out

    assert main(["show", "tunnel", "--dev", "enx0", "--ingress"]) == 0
    out = capsys.readouterr().out
    assert "tc qdisc replace dev ifb0 root netem loss 100% rate 0kbit" in out
    assert "# step 2: loss 100%, 5 s" in out

    assert main(["show", "nope", "--dev", "eth0"]) == 2
