"""向量缓存的存储编码：紧凑的二进制，读出与写入逐位相同。

旧格式是 JSON 文本（每个 2048 维向量约 45 KB）；嵌入模型给出的值几乎总是 float32，存成 float32
字节只要 8 KB。为保证「质量完全不变」，编码前先核对每个值都能用 float32 精确表示，不能时改存
float64（与 JSON 的 Python float 精度相同），两种都能原样读回。

格式：1 字节类型标记（`f` = float32，`d` = float64）+ 小端字节序的数组。旧的 JSON 文本行
（SQLite 读出为 `str`）照常解码，供迁移期间与未迁移的库使用。
"""

from __future__ import annotations

import json
import sys
from array import array

_FLOAT32 = b"f"
_FLOAT64 = b"d"
_BIG_ENDIAN = sys.byteorder == "big"


def _to_bytes(values: array) -> bytes:
    if _BIG_ENDIAN:
        values = array(values.typecode, values)
        values.byteswap()
    return values.tobytes()


def encode_vector(vector: list[float]) -> bytes:
    """编码一个向量；float32 能精确表示全部值时用 float32，否则用 float64。"""
    as_float32 = array("f", vector)
    if as_float32.tolist() == [float(value) for value in vector]:
        return _FLOAT32 + _to_bytes(as_float32)
    return _FLOAT64 + _to_bytes(array("d", vector))


def decode_vector(encoded: bytes | str) -> list[float]:
    """解码二进制或旧的 JSON 文本；格式不对时抛 ValueError（调用方按缓存未命中处理）。"""
    if isinstance(encoded, str):
        value = json.loads(encoded)
        if not isinstance(value, list):
            raise ValueError("cached vector is not a JSON list")
        return value
    if not isinstance(encoded, (bytes, bytearray, memoryview)):
        raise ValueError(f"unsupported cached vector type: {type(encoded).__name__}")
    raw = bytes(encoded)
    tag, payload = raw[:1], raw[1:]
    if tag == _FLOAT32:
        values = array("f")
    elif tag == _FLOAT64:
        values = array("d")
    else:
        raise ValueError("unknown cached vector encoding")
    if len(payload) % values.itemsize:
        raise ValueError("truncated cached vector")
    values.frombytes(payload)
    if _BIG_ENDIAN:
        values.byteswap()
    return values.tolist()


__all__ = ["decode_vector", "encode_vector"]
