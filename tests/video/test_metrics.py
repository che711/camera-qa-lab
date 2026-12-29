import pytest

from stand.common.netem import Impairment, Profile, Step
from stand.common.results import MetricsWriter, read_metrics
from stand.video.analyze.check import LogCheck
from stand.video.analyze.metrics import ViewedFrame, measure, recovery_ms
from stand.video.analyze.tags import TagReading
from stand.video.run import CLEAN, ProfileRun, main, report, result_dir, summary, write_metrics

MS = 1000
START = 1_798_000_000_000_000  # computer clock, Unix


def frame(at_ms: float, tag: int | None, lag_ms: float = 30) -> ViewedFrame:
    """The frame arrived ``at_ms`` after the start and was taken ``lag_ms`` earlier."""
    reading = None if tag is None else TagReading(tag, 0.0, 0.0)
    return ViewedFrame(int((at_ms - lag_ms) * MS), START + int(at_ms * MS), reading)


def smooth(begin_ms: int, end_ms: int, first_tag: int = 0, lag_ms: float = 30):
    """A new tag every 50 ms."""
    times = range(begin_ms, end_ms, 50)
    return [frame(t, first_tag + i, lag_ms) for i, t in enumerate(times)]


def test_smooth_video_has_no_freezes():
    stats = measure(smooth(0, 10_000), START, START + 10_000 * MS)
    assert (stats.fps, stats.freezes, stats.frozen_ms) == (20, 0, 0)


def test_freeze_is_when_tag_stays_the_same():
    # Frames arrive with the same tag in them; an unreadable frame does not "revive" the picture.
    stuck = [frame(t, 19) for t in range(1000, 1500, 50)] + [frame(1500, None)]
    frames = smooth(0, 1000) + stuck + smooth(1550, 3000, first_tag=30)
    stats = measure(frames, START, START + 3000 * MS)
    assert stats.freezes == 1
    assert stats.longest_freeze_ms == pytest.approx(600)  # from tag 19 at 950 ms to 1550
    assert stats.freezes_per_min == pytest.approx(20)


def test_silence_until_the_end_is_a_freeze():
    stats = measure(smooth(0, 1000), START, START + 5000 * MS)
    assert stats.freezes == 1
    assert stats.frozen_ms == pytest.approx(4050)
    empty = measure([], START, START + 5000 * MS)
    assert (empty.fps, empty.frozen_ms, empty.lag_p50_ms) == (0, 5000, None)


def test_freeze_is_split_between_steps():
    frames = smooth(0, 1000) + smooth(3000, 4000, first_tag=60)
    first = measure(frames, START, START + 2000 * MS)
    second = measure(frames, START + 2000 * MS, START + 4000 * MS)
    assert first.frozen_ms == pytest.approx(1050)
    assert second.frozen_ms == pytest.approx(1000)
    assert first.fps == 10  # 20 frames in 2 s


def test_recovery_after_outage():
    frames = [*smooth(0, 1000), frame(6200, 19), *smooth(6500, 7000, first_tag=130)]
    # An old tag that arrives after the outage is not a recovery yet.
    assert recovery_ms(frames, START + 6000 * MS) == pytest.approx(500)
    assert recovery_ms(frames[:20], START + 6000 * MS) is None


def outage_run(frames: list[ViewedFrame]) -> ProfileRun:
    good, dead = Impairment(delay_ms=20), Impairment(loss_pct=100)
    return ProfileRun(
        profile=Profile("tunnel", "Tunnel", (Step(2, good), Step(5, dead), Step(3, good))),
        frames=frames,
        opened_us=START - 200 * MS,
        closed_us=START + 10_000 * MS,
        step_starts_us=[START, START + 2000 * MS, START + 7000 * MS],
        breaks=1,
        check=LogCheck(100, 0, (-25.0, 25.0), shown=200, seen=100),
    )


def test_metrics_of_a_run_with_outage(tmp_path):
    clean = measure(smooth(0, 1000), START, START + 1000 * MS)
    run = outage_run(smooth(0, 2000, lag_ms=130) + smooth(7400, 10_000, 148, lag_ms=130))
    with MetricsWriter(tmp_path / "metrics.jsonl", component="video", version="fake") as writer:
        write_metrics(writer, run, clean)
    got = {(m.scenario, m.metric): m.value for m in read_metrics(tmp_path / "metrics.jsonl")}
    assert got["tunnel", "time_to_first_frame_ms"] == 200
    assert got["tunnel", "recovery_ms"] == 400
    assert got["tunnel", "latency_added_p50_ms"] == 100
    assert got["tunnel", "dropped_frames_pct"] == 50
    assert got["tunnel", "freeze_max_ms"] == 5450
    assert got["tunnel_step2", "fps_mean"] == 0
    assert ("tunnel_step2", "latency_added_p50_ms") not in got  # there were no frames
    assert "video came back 0.4 s after the outage" in report(run, clean)
    assert summary(run) == (
        "tunnel: 9.2 fps, longest pause 5.45 s, frozen 54 % of the time, lost tags 50 %, "
        "breaks of the stream: 1"
    )


def test_report_survives_a_run_without_frames(tmp_path):
    clean = measure(smooth(0, 1000), START, START + 1000 * MS)
    empty = ProfileRun(
        CLEAN, [], START, START + 1000 * MS, [START], 3, LogCheck(0, 0, (0, 0), 0, 0)
    )
    assert "—" in report(empty, clean)
    assert "clean: 0.0 fps" in summary(empty)
    with MetricsWriter(tmp_path / "metrics.jsonl", component="video", version="fake") as writer:
        write_metrics(writer, empty, clean)
    assert read_metrics(tmp_path / "metrics.jsonl")


def test_result_folder_says_when_and_what(tmp_path):
    path = result_dir(tmp_path, "2026-12-23T09:15:38Z", "loss_vs_jitter")
    assert path == tmp_path / "2026-12-23T09-15-38Z_loss_vs_jitter"


@pytest.mark.parametrize("name", ["../other", "größe", "a b"])
def test_rejects_bad_folder_name(name, capsys):
    with pytest.raises(SystemExit):
        main(["loss_only", "--name", name])
    assert "--name" in capsys.readouterr().err
