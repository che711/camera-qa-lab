import numpy as np
import onnx
import onnxruntime as ort
import pytest
from onnx import helper, numpy_helper

from stand.detection import detector, gate, model, spoil
from stand.detection.detector import Detector, Settings
from stand.detection.gate import BLOCK, NOT_ENOUGH, PASS


@pytest.fixture(scope="module")
def good(tmp_path_factory):
    """A tiny network with the inputs and outputs of YOLO11n: the picture is shrunk to the size of
    each grid, and every output number is one of the three colors with its own weight."""
    random = np.random.default_rng(0)
    nodes, constants, outputs = [], [], []
    for n, stride in enumerate(detector.STRIDES):
        size = detector.INPUT // stride
        shrunk = f"shrunk{n}"
        nodes.append(
            helper.make_node(
                "AveragePool",
                ["images"],
                [shrunk],
                kernel_shape=[stride, stride],
                strides=[stride, stride],
            )
        )
        for kind, depth in (("box", 4 * detector.STEPS), ("score", len(detector.NAMES))):
            weights = random.normal(0, 1.5, (depth, 3, 1, 1)).astype(np.float32)
            # Scores are mostly far below the limit, as in a real model.
            bias = np.full(depth, -4.5 if kind == "score" else 0, np.float32)
            names = [f"weights_{kind}{n}", f"bias_{kind}{n}"]
            constants += map(numpy_helper.from_array, (weights, bias), names)
            nodes.append(helper.make_node("Conv", [shrunk, *names], [f"{kind}{n}"]))
            shape = [1, depth, size, size]
            outputs.append(
                helper.make_tensor_value_info(f"{kind}{n}", onnx.TensorProto.FLOAT, shape)
            )
    side = detector.INPUT
    images = helper.make_tensor_value_info("images", onnx.TensorProto.FLOAT, [1, 3, side, side])
    graph = helper.make_graph(nodes, "tiny", [images], outputs, constants)
    network = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    network.ir_version = 8
    path = tmp_path_factory.mktemp("model") / "good.onnx"
    onnx.save(network, path)
    return path


@pytest.fixture(scope="module")
def picture():
    small = np.random.default_rng(1).integers(0, 256, (10, 10, 3), np.uint8)
    return small.repeat(32, axis=0).repeat(32, axis=1)


def answer(path, square):
    """Raw numbers of the model for an input from 0 to 1."""
    session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    given = {"images": square.astype(np.float32).transpose(2, 0, 1)[None]}
    return dict(zip(detector.OUTPUTS, session.run(list(detector.OUTPUTS), given), strict=True))


def same(a, b):
    assert a.keys() == b.keys()
    for name in a:
        np.testing.assert_allclose(a[name], b[name], rtol=1e-4, atol=1e-3)


def test_not_divided_input(good, picture, tmp_path):
    bad = spoil.spoiled(good, "not_divided", tmp_path)
    same(answer(bad, picture / 255), answer(good, picture.astype(np.float32)))


def test_red_and_blue(good, picture, tmp_path):
    bad = spoil.spoiled(good, "red_and_blue", tmp_path)
    same(answer(bad, picture / 255), answer(good, picture[..., ::-1] / 255))


def test_wrong_classes(good, picture, tmp_path):
    before = answer(good, picture / 255)
    after = answer(spoil.spoiled(good, "wrong_classes", tmp_path), picture / 255)
    for n in range(3):
        np.testing.assert_array_equal(after[f"box{n}"], before[f"box{n}"])
        person, bicycle = (detector.NAMES.index(name) for name in ("person", "bicycle"))
        np.testing.assert_array_equal(
            after[f"score{n}"][:, bicycle], before[f"score{n}"][:, person]
        )
        np.testing.assert_array_equal(after[f"score{n}"][:, 0], before[f"score{n}"][:, -1])


def test_repeats(good, picture, tmp_path):
    """The usual boxes in one half of the cells, in the other one the right side is further."""
    before = answer(good, picture / 255)
    after = answer(spoil.spoiled(good, "repeats", tmp_path), picture / 255)
    for n, stride in enumerate(detector.STRIDES):
        np.testing.assert_array_equal(after[f"score{n}"], before[f"score{n}"])
        size = detector.INPUT // stride
        old, new = (x[f"box{n}"].reshape(4, detector.STEPS, size, size) for x in (before, after))
        wider = np.indices((size, size)).sum(axis=0) % 2 == 1
        np.testing.assert_array_equal(new[..., ~wider], old[..., ~wider])
        np.testing.assert_array_equal(new[2, 1:, wider], old[2, :-1, wider])
        np.testing.assert_array_equal(new[[0, 1, 3]], old[[0, 1, 3]])


@pytest.mark.parametrize(("name", "limit"), [("threshold_060", 0.6), ("threshold_010", 0.1)])
def test_threshold_gives_the_same_boxes_as_the_setting(good, picture, tmp_path, name, limit):
    many = 100_000  # with the usual 10 boxes the uncertain ones would not be seen anyway
    bad = Detector(spoil.spoiled(good, name, tmp_path), Settings(boxes=many))(picture)
    right = Detector(good, Settings(score=limit, boxes=many))(picture)
    usual = Detector(good, Settings(boxes=many))(picture)
    assert [(d.name, d.box) for d in bad] == [(d.name, d.box) for d in right]
    assert bad and (len(bad) < len(usual)) == (limit > 0.25)


def test_good_model_is_not_touched(good, tmp_path):
    before = good.read_bytes()
    for name in spoil.CASES:
        assert spoil.spoiled(good, name, tmp_path).read_bytes() != before
    assert good.read_bytes() == before


@pytest.fixture
def judged(monkeypatch, tmp_path, good):
    """The cases without running anything. ``decisions``: what the stand decides about each."""
    decisions = {name: BLOCK for name in spoil.CASES}
    monkeypatch.setattr(spoil, "RUNS", tmp_path)
    monkeypatch.setattr(model, "fetch", lambda role: good)
    monkeypatch.setattr(gate, "ask", lambda path, rules, folder: None)

    def judge(folders, rules, out):
        assert folders["current"].name == "current"
        assert folders["candidate"] == out
        decision = decisions.get(out.name, PASS)
        checks = [
            {"rule": "offline", "change": -20.0, "decision": decision},
            {"rule": "false_alarms", "change": 1.0, "decision": PASS},
        ]
        return {"decision": decision, "checks": checks}

    monkeypatch.setattr(gate, "judge", judge)
    return decisions


def test_all_cases_are_as_expected(judged, capsys):
    assert spoil.main([]) == 0
    out = capsys.readouterr().out
    assert out.count(BLOCK) == len(spoil.CASES)
    assert out.count(PASS) == 10  # the current model against itself, ten times
    assert out.count("* -20.00") == len(spoil.CASES) and "* +1.00" not in out


@pytest.mark.parametrize(
    ("name", "decision"),
    [("not_divided", PASS), ("wrong_classes", NOT_ENOUGH), ("same_10", BLOCK)],
)
def test_other_decision_is_a_failure(judged, capsys, name, decision):
    judged[name] = decision
    assert spoil.main([]) == 1
    assert capsys.readouterr().out.count("NOT WHAT WAS EXPECTED") == 1


def test_weak_fault_is_only_written_down(judged, capsys):
    judged["red_and_blue"] = PASS
    assert spoil.main(["--only", "red_and_blue"]) == 0
    assert "red and blue are swapped" in capsys.readouterr().out


def test_every_rule_has_a_model_that_breaks_it():
    """The spec asks for BLOCK in the first three cases, the recall stops them. It does not see the
    last two: the precision and the false alarms stop the fourth, only the precision the fifth."""
    expected = [name for name, case in spoil.CASES.items() if case.expected == BLOCK]
    assert expected == ["not_divided", "wrong_classes", "threshold_060", "threshold_010", "repeats"]
