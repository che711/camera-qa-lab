"""Reads and changes the numbers inside an .espdl file, the model for the camera.

It is an ONNX network after ESP-PPQ: FlatBuffers after a head of 16 bytes, the scheme is
``fbs_loader/espdl.fbs`` in esp-dl. Weights are whole numbers, the real value is number ·
2^exponent, and every output channel has an exponent of its own.

The library reads the file as it lies in flash, so nothing is moved here: the arrays are views of
the file, a change goes right into it and its size stays the same.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np
from flatbuffers.table import Table

HEAD = 16
LANES = 16  # the chip counts so many output channels at once, the weights are stored in such blocks

# The numbers of the fields in espdl.fbs, only those that are needed.
MODEL_GRAPH = 7
GRAPH_NODES, GRAPH_TENSORS = 0, 2
NODE_INPUTS, NODE_OUTPUTS, NODE_TYPE = 0, 1, 3
TENSOR_DIMS, TENSOR_TYPE, TENSOR_NAME, TENSOR_DATA, TENSOR_EXPONENTS = 0, 1, 6, 8, 13
TYPES = {3: np.dtype("i1"), 6: np.dtype("<i4")}


@dataclass(frozen=True)
class Conv:
    """A convolution, its arrays may be changed in place."""

    weights: np.ndarray  # block of 16 output channels, height, width, input channel, channel
    weight_exponents: np.ndarray  # one for each output channel
    bias: np.ndarray
    bias_exponents: np.ndarray


class Network:
    def __init__(self, data: bytes) -> None:
        if data[:4] != b"EDL2":
            raise RuntimeError("not an .espdl file with one model")
        self.data = bytearray(data)
        body = memoryview(self.data)[HEAD:]
        root = Table(body, struct.unpack_from("<I", body)[0])
        graph = Table(body, root.Indirect(root.Pos + root.Offset(4 + 2 * MODEL_GRAPH)))
        self.nodes = self._tables(graph, GRAPH_NODES)
        self.tensors = {self._text(t, TENSOR_NAME): t for t in self._tables(graph, GRAPH_TENSORS)}

    def _vector(self, table: Table, field: int) -> tuple[int, int]:
        """Where it starts and how many items it has."""
        offset = table.Offset(4 + 2 * field)
        return (table.Vector(offset), table.VectorLen(offset)) if offset else (0, 0)

    def _tables(self, table: Table, field: int) -> list[Table]:
        start, count = self._vector(table, field)
        return [Table(table.Bytes, table.Indirect(start + 4 * n)) for n in range(count)]

    def _text(self, table: Table, field: int) -> str:
        offset = table.Offset(4 + 2 * field)
        return table.String(table.Pos + offset).decode() if offset else ""

    def _texts(self, table: Table, field: int) -> list[str]:
        start, count = self._vector(table, field)
        return [table.String(start + 4 * n).decode() for n in range(count)]

    def _numbers(self, table: Table, field: int) -> np.ndarray:
        start, count = self._vector(table, field)
        return np.frombuffer(self.data, "<i8", count, HEAD + start)

    def tensor(self, name: str) -> tuple[np.ndarray, np.ndarray]:
        """Its numbers as they lie in the file, and the exponents."""
        table = self.tensors[name]
        offset = table.Offset(4 + 2 * TENSOR_TYPE)
        kind = struct.unpack_from("<i", table.Bytes, table.Pos + offset)[0] if offset else 0
        if kind not in TYPES:
            raise RuntimeError(f"{name}: numbers of type {kind}, expected int8 or int32")
        start, blocks = self._vector(table, TENSOR_DATA)
        count = int(np.prod(self._numbers(table, TENSOR_DIMS)))
        if count * TYPES[kind].itemsize > blocks * 16:
            raise RuntimeError(f"{name}: the file has fewer numbers than its size says")
        numbers = np.frombuffer(self.data, TYPES[kind], count, HEAD + start)
        return numbers, self._numbers(table, TENSOR_EXPONENTS)

    def _conv(self, node: Table) -> Conv:
        _, weights, bias = self._texts(node, NODE_INPUTS)
        numbers, exponents = self.tensor(weights)
        height, width, inputs, outputs = self._numbers(self.tensors[weights], TENSOR_DIMS).tolist()
        if self._text(node, NODE_TYPE) != "Conv" or outputs % LANES or len(exponents) != outputs:
            raise RuntimeError(f"{weights}: not a convolution with a whole number of blocks")
        blocks = numbers.reshape(outputs // LANES, height, width, inputs, LANES)
        return Conv(blocks, exponents, *self.tensor(bias))

    def conv_with_input(self, name: str) -> Conv:
        """The only convolution that takes this tensor."""
        [node] = [n for n in self.nodes if name in self._texts(n, NODE_INPUTS)]
        return self._conv(node)

    def conv_with_output(self, name: str) -> Conv:
        [node] = [n for n in self.nodes if name in self._texts(n, NODE_OUTPUTS)]
        return self._conv(node)
