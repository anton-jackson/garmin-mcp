"""JSON normalization helpers."""
from __future__ import annotations

import math
import struct
from datetime import date, datetime
from typing import Any


def _as_float32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


def clean_float(x: float) -> float:
    """Strip float32 noise: Garmin stores many values as 32-bit floats, so 0.1
    arrives as 0.10000000149011612. A value that is exactly a float32 is replaced
    by the shortest decimal that maps to the same float32; genuine doubles (GPS
    coordinates, computed values) and whole numbers are left untouched."""
    if not math.isfinite(x) or x.is_integer():
        return x
    try:
        if _as_float32(x) != x:
            return x
    except OverflowError:
        return x
    for digits in range(6, 10):
        shorter = float(f"{x:.{digits}g}")
        if _as_float32(shorter) == x:
            return shorter
    return x


def normalize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: normalize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [normalize(v) for v in obj]
    if isinstance(obj, float):
        return clean_float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return obj
