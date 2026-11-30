"""WattNode Modbus (FC 03) CDAB float32 register decoder."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, Optional, Sequence, Tuple

BLOCK_METER_BASIC_START = 1000  # 1-based 1001..1034 (EnergySum, Power, Voltage, Freq)
BLOCK_METER_BASIC_QTY = 34

BLOCK_METER_FAST_POWER_START = 1038  # 1-based 1039..1044 (Fast PowerA/B/C)
BLOCK_METER_FAST_POWER_QTY = 6

BLOCK_METER_EXTENDED_START = 1100  # 1-based 1101..1182 (EnergyNegSum, PF, VAR, VA, Currents)
BLOCK_METER_EXTENDED_QTY = 82

BLOCK_METER_FAST_EXT_START = 1138  # 1-based 1139..1168 (Fast PF, VAR, VA, Currents)
BLOCK_METER_FAST_EXT_QTY = 30


def decode_cdab_float32(registers: Sequence[int], offset: int) -> Optional[float]:
    """Decode two 16-bit Modbus registers as a WattNode CDAB (low-word-first) IEEE-754 float32."""
    if offset < 0 or offset + 1 >= len(registers):
        return None
    val = struct.unpack("<f", struct.pack("<HH", registers[offset], registers[offset + 1]))[0]
    if not math.isfinite(val):
        return None
    return val


def _rounded(val: Optional[float], digits: int) -> Optional[float]:
    return round(val, digits) if val is not None else None


def decode_meter_block_1000(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode WattNode Block 1000 (0x03e8) x 34 holding registers."""
    if len(registers) < BLOCK_METER_BASIC_QTY:
        raise ValueError(
            f"WattNode block 1000 requires {BLOCK_METER_BASIC_QTY} registers, got {len(registers)}"
        )

    def f32(addr: int, digits: int) -> Optional[float]:
        return _rounded(decode_cdab_float32(registers, addr - BLOCK_METER_BASIC_START), digits)

    data: Dict[str, Any] = {
        "energy_sum": f32(1000, 3),
        "energy_pos": f32(1002, 3),
        "power": f32(1008, 2),
        "power_a": f32(1010, 2),
        "power_b": f32(1012, 2),
        "power_c": f32(1014, 2),
        "voltage_a": f32(1018, 2),
        "voltage_b": f32(1020, 2),
        "voltage_c": f32(1022, 2),
        "frequency": f32(1032, 2),
    }
    return {k: v for k, v in data.items() if v is not None}


def decode_meter_block_1038(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode WattNode Block 1038 (0x040e) x 6 holding registers (fast per-phase power)."""
    if len(registers) < BLOCK_METER_FAST_POWER_QTY:
        raise ValueError(
            f"WattNode block 1038 requires {BLOCK_METER_FAST_POWER_QTY} registers, got {len(registers)}"
        )

    pa = decode_cdab_float32(registers, 0)
    pb = decode_cdab_float32(registers, 2)
    pc = decode_cdab_float32(registers, 4)

    data: Dict[str, Any] = {}
    if pa is not None:
        data["power_a"] = round(pa, 2)
    if pb is not None:
        data["power_b"] = round(pb, 2)
    if pc is not None:
        data["power_c"] = round(pc, 2)
    if pa is not None and pb is not None and pc is not None:
        data["power"] = round(pa + pb + pc, 2)
    return data


def decode_meter_block_1100(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode WattNode Block 1100 (0x044c) x 82 holding registers."""
    if len(registers) < BLOCK_METER_EXTENDED_QTY:
        raise ValueError(
            f"WattNode block 1100 requires {BLOCK_METER_EXTENDED_QTY} registers, got {len(registers)}"
        )

    def f32(addr: int, digits: int) -> Optional[float]:
        return _rounded(decode_cdab_float32(registers, addr - BLOCK_METER_EXTENDED_START), digits)

    data: Dict[str, Any] = {
        "energy_neg": f32(1112, 3),
        "power_factor": f32(1138, 3),
        "reactive_power": f32(1146, 2),
        "apparent_power": f32(1154, 2),
        "current_a": f32(1162, 3),
        "current_b": f32(1164, 3),
        "current_c": f32(1166, 3),
    }
    return {k: v for k, v in data.items() if v is not None}


def decode_meter_block_1138(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode WattNode Block 1138 (0x0472) x 30 holding registers (fast PF/VAR/VA/Currents)."""
    if len(registers) < BLOCK_METER_FAST_EXT_QTY:
        raise ValueError(
            f"WattNode block 1138 requires {BLOCK_METER_FAST_EXT_QTY} registers, got {len(registers)}"
        )

    def f32(addr: int, digits: int) -> Optional[float]:
        return _rounded(decode_cdab_float32(registers, addr - BLOCK_METER_FAST_EXT_START), digits)

    data: Dict[str, Any] = {
        "power_factor": f32(1138, 3),
        "reactive_power": f32(1146, 2),
        "apparent_power": f32(1154, 2),
        "current_a": f32(1162, 3),
        "current_b": f32(1164, 3),
        "current_c": f32(1166, 3),
    }
    return {k: v for k, v in data.items() if v is not None}


@dataclass
class MeterState:
    """Merged live telemetry state for a single WattNode Modbus meter."""

    meter_id: str
    slave_id: int
    telemetry: Dict[str, Any] = field(default_factory=dict)
    last_published_ts: float = 0.0

    def update(self, start_addr: int, registers: Sequence[int]) -> bool:
        """Apply a decoded FC 03 WattNode block. Returns True if recognized."""
        if start_addr == BLOCK_METER_BASIC_START and len(registers) >= BLOCK_METER_BASIC_QTY:
            self.telemetry.update(decode_meter_block_1000(registers))
            return True

        if (
            start_addr == BLOCK_METER_FAST_POWER_START
            and len(registers) >= BLOCK_METER_FAST_POWER_QTY
        ):
            self.telemetry.update(decode_meter_block_1038(registers))
            return True

        if (
            start_addr == BLOCK_METER_EXTENDED_START
            and len(registers) >= BLOCK_METER_EXTENDED_QTY
        ):
            self.telemetry.update(decode_meter_block_1100(registers))
            return True

        if (
            start_addr == BLOCK_METER_FAST_EXT_START
            and len(registers) >= BLOCK_METER_FAST_EXT_QTY
        ):
            self.telemetry.update(decode_meter_block_1138(registers))
            return True

        return False

    def to_payload(self, exclude_metrics: Optional[Collection[str]] = None) -> Dict[str, Any]:
        """Build the JSON state dictionary for publishing."""
        payload = dict(self.telemetry)
        if exclude_metrics:
            excluded = set(exclude_metrics)
            return {k: v for k, v in payload.items() if k not in excluded}
        return payload
