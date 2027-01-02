"""Changing an .espdl file and the spoiled models for the camera, checked without a camera.

There is no YOLO11n in the repository, so the network is made here: the first layer and the three
layers with the scores, as they lie in the file of Espressif.
"""

import struct

import flatbuffers
import numpy as np
import pytest

from stand.detection import detector, espdl, spoil_chip
from stand.detection.espdl import Network
from stand.video.camera import TEST_MODEL

CLASSES = len(detector.NAMES)


def table(builder, fields):
    """``fields``: number of the field → ("offset", place in the file) or ("int", value)."""
    builder.StartObject(max(fields) + 1)
    for number, (kind, value) in fields.items():
        if kind == "int":
            builder.PrependInt32Slot(number, value, 0)
        else:
            builder.PrependUOffsetTRelativeSlot(number, value, 0)
    return builder.EndObject()


def offsets(builder, items):
    builder.StartVector(4, len(items), 4)
    for item in reversed(items):
        builder.PrependUOffsetTRelative(item)
    return builder.EndVector()


def tensor(builder, name, dims, numbers, exponents):
    kind = {"int8": 3, "int32": 6}[numbers.dtype.name]
    raw = numbers.tobytes()
    raw += bytes(-len(raw) % 16)
    builder.StartVector(16, len(raw) // 16, 16)
    builder.head -= len(raw)
    builder.Bytes[builder.head : builder.head + len(raw)] = raw
    data = builder.EndVector()
    sizes, steps = (builder.CreateNumpyVector(np.array(x, "<i8")) for x in (dims, exponents))
    fields = {
        espdl.TENSOR_DIMS: ("offset", sizes),
        espdl.TENSOR_TYPE: ("int", kind),
        espdl.TENSOR_NAME: ("offset", builder.CreateString(name)),
        espdl.TENSOR_DATA: ("offset", data),
        espdl.TENSOR_EXPONENTS: ("offset", steps),
    }
    return table(builder, fields)


def conv(builder, source, result, weights):
    names = [builder.CreateString(x) for x in (source, f"{weights}.weight", f"{weights}.bias")]
    fields = {
        espdl.NODE_INPUTS: ("offset", offsets(builder, names)),
        espdl.NODE_OUTPUTS: ("offset", offsets(builder, [builder.CreateString(result)])),
        espdl.NODE_TYPE: ("offset", builder.CreateString("Conv")),
    }
    return table(builder, fields)


@pytest.fixture(scope="module")
def layers():
    """Name → size, weights in the order of the file, bias, exponents of both."""
    random = np.random.default_rng(0)
    made = {}
    for name, dims in {
        "first": (3, 3, 3, 16),
        **{score: (1, 1, 80, CLASSES) for score in spoil_chip.SCORES},
    }.items():
        weights = random.integers(-128, 128, int(np.prod(dims)), np.int8)
        bias = random.integers(-20000, 20000, dims[3], np.int32)
        exponents = random.integers(-10, -7, dims[3])
        made[name] = (dims, weights, bias, exponents, exponents - 2)
    return made


@pytest.fixture
def good(layers, tmp_path):
    builder = flatbuffers.Builder(0)
    tensors, nodes = [], []
    for name, (dims, weights, bias, steps, bias_steps) in layers.items():
        tensors.append(tensor(builder, f"{name}.weight", dims, weights, steps))
        tensors.append(tensor(builder, f"{name}.bias", dims[3:], bias, bias_steps))
        ends = ("images", "middle") if name == "first" else ("middle", name)
        nodes.append(conv(builder, *ends, name))
    fields = {
        espdl.GRAPH_NODES: ("offset", offsets(builder, nodes)),
        espdl.GRAPH_TENSORS: ("offset", offsets(builder, tensors)),
    }
    graph = table(builder, fields)
    builder.Finish(table(builder, {espdl.MODEL_GRAPH: ("offset", graph)}))
    body = bytes(builder.Output())
    path = tmp_path / "good.espdl"
    path.write_bytes(b"EDL2" + struct.pack("<3I", 0, len(body), 0) + body)
    return path


def real(network, name):
    """What a layer really counts with: height, width, input, output channel; and the bias."""
    find = network.conv_with_input if name == "images" else network.conv_with_output
    c = find(name)
    blocks, height, width, inputs, lanes = c.weights.shape
    weights = c.weights.transpose(1, 2, 3, 0, 4).reshape(height, width, inputs, blocks * lanes)
    return weights * np.exp2(c.weight_exponents), c.bias * np.exp2(c.bias_exponents)


def both(good, name, tmp_path):
    bad = spoil_chip.spoiled(good, name, tmp_path / "bad")
    assert bad.stat().st_size == good.stat().st_size
    return Network(good.read_bytes()), Network(bad.read_bytes())


def test_numbers_are_read_from_their_places(good, layers):
    network = Network(good.read_bytes())
    dims, weights, bias, steps, _ = layers["score1"]
    layer = network.conv_with_output("score1")
    # Output channel 37 is in block 2, place 5; input channel 7.
    assert layer.weights[2, 0, 0, 7, 5] == weights[2 * 80 * 16 + 7 * 16 + 5]
    assert layer.bias.tolist() == bias.tolist()
    assert layer.weight_exponents.tolist() == steps.tolist()
    assert dims[3] == 5 * espdl.LANES


def test_file_that_is_not_a_model():
    with pytest.raises(RuntimeError, match=r"not an \.espdl"):
        Network(b"PK\3\4" + bytes(100))


def test_model_of_espressif_can_be_read():
    network = Network(TEST_MODEL.read_bytes())
    assert len(network.nodes) >= 3
    assert all(name for name in network.tensors)


def test_red_and_blue(good, tmp_path):
    before, after = (real(n, "images") for n in both(good, "red_and_blue", tmp_path))
    np.testing.assert_array_equal(after[0], before[0][:, :, ::-1])
    np.testing.assert_array_equal(after[1], before[1])


def test_too_bright(good, tmp_path):
    networks = both(good, "too_bright", tmp_path)
    before, after = (real(n, "images") for n in networks)
    np.testing.assert_array_equal(after[0], before[0] * 64)
    # The bias is the same up to rounding to its new, bigger step.
    step = np.exp2(networks[1].conv_with_input("images").bias_exponents)
    assert (np.abs(after[1] - before[1]) <= step / 2).all()


def test_wrong_classes(good, tmp_path):
    networks = both(good, "wrong_classes", tmp_path)
    person, bicycle = (detector.NAMES.index(name) for name in ("person", "bicycle"))
    for score in spoil_chip.SCORES:
        before, after = (real(n, score) for n in networks)
        np.testing.assert_array_equal(after[0][..., bicycle], before[0][..., person])
        for b, a in zip(before, after, strict=True):
            np.testing.assert_array_equal(a, np.roll(b, 1, axis=-1))


@pytest.mark.parametrize(("name", "limit"), [("threshold_060", 0.6), ("threshold_010", 0.1)])
def test_threshold(good, tmp_path, name, limit):
    """A score that was just at ``limit`` comes to 0.25, the limit of the camera."""
    networks = both(good, name, tmp_path)
    for score in spoil_chip.SCORES:
        before, after = (real(n, score) for n in networks)
        np.testing.assert_array_equal(after[0], before[0])
        moved = detector.raw_limit(limit) + (after[1] - before[1])
        assert 1 / (1 + np.exp(-moved)) == pytest.approx(0.25, abs=1e-3)


def test_only_these_layers_are_changed(good, tmp_path):
    for name in spoil_chip.CASES:
        before, after = both(good, name, tmp_path)
        assert before.data != after.data
        first = name in ("too_bright", "red_and_blue")
        for untouched in spoil_chip.SCORES if first else ["images"]:
            for b, a in zip(real(before, untouched), real(after, untouched), strict=True):
                np.testing.assert_array_equal(a, b)
