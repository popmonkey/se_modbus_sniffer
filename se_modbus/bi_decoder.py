"""SolarEdge Backup Interface (BI-NUSGN-01) decoder for FC 23 / 0x12345679 frames."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, Optional, Sequence, Tuple

SE_BUS_MAGIC = b"\x12\x34\x56\x79"
SE_BUS_HEADER_LEN = 20  # 4B magic + 2B len + 2B ~len + 2B seq + 4B src + 4B dst + 2B code
BI_STATUS_RESPONSE_CODE = 0x2680
BI_STATUS_MIN_PAYLOAD_LEN = 40


@dataclass(frozen=True)
class SolarEdgeBusFrame:
    """Unwrapped SolarEdge proprietary RS485 bus frame (0x12345679)."""

    seq: int
    src: int
    dst: int
    code: int
    payload: bytes


def registers_to_bytes(registers: Sequence[int]) -> bytes:
    """Convert big-endian 16-bit Modbus registers back to raw wire bytes."""
    if not registers:
        return b""
    return struct.pack(f">{len(registers)}H", *registers)


def unwrap_solaredge_frame(raw: bytes) -> Optional[SolarEdgeBusFrame]:
    """Extract and validate a SolarEdge 0x12345679 frame from raw FC 23 response bytes."""
    if len(raw) < SE_BUS_HEADER_LEN + 2 or not raw.startswith(SE_BUS_MAGIC):
        return None
    length, inv_len, seq, src, dst, code = struct.unpack_from("<HHHIIH", raw, 4)
    if ((length ^ inv_len) & 0xFFFF) != 0xFFFF:
        return None
    if SE_BUS_HEADER_LEN + length + 2 > len(raw):
        return None
    payload = raw[SE_BUS_HEADER_LEN : SE_BUS_HEADER_LEN + length]
    return SolarEdgeBusFrame(seq=seq, src=src, dst=dst, code=code, payload=payload)


def _f32_le(payload: bytes, offset: int, digits: int) -> Optional[float]:
    if offset < 0 or offset + 4 > len(payload):
        return None
    val = struct.unpack_from("<f", payload, offset)[0]
    if not math.isfinite(val):
        return None
    return round(val, digits)


def decode_bi_status_payload(payload: bytes) -> Dict[str, Any]:
    """Decode the 46-byte BI-NUSGN-01 status response payload (code 0x2680)."""
    if len(payload) < BI_STATUS_MIN_PAYLOAD_LEN:
        raise ValueError(
            f"BI status payload requires at least {BI_STATUS_MIN_PAYLOAD_LEN} bytes, got {len(payload)}"
        )

    status_code = struct.unpack_from("<H", payload, 0)[0]
    error_code = struct.unpack_from("<H", payload, 34)[0]

    data: Dict[str, Any] = {
        "status_code": status_code,
        "status_flags": payload[0:6].hex(),
        "grid_voltage_ll": _f32_le(payload, 6, 2),
        "load_voltage_ll": _f32_le(payload, 14, 2),
        "load_voltage_l1": _f32_le(payload, 18, 2),
        "load_voltage_l2": _f32_le(payload, 22, 2),
        "grid_frequency": _f32_le(payload, 26, 2),
        "error_code": error_code,
        "temperature": _f32_le(payload, 36, 1),
    }
    return {k: v for k, v in data.items() if v is not None}


@dataclass
class BackupInterfaceState:
    """Merged live telemetry state for a SolarEdge Backup Interface (BI-NUSGN-01)."""

    bi_id: str
    slave_id: int
    telemetry: Dict[str, Any] = field(default_factory=dict)
    last_published_ts: float = 0.0

    def update(self, registers: Sequence[int]) -> Tuple[bool, bool]:
        """Apply a decoded FC 23 response register sequence.

        Returns ``(updated, urgent)`` where ``urgent`` is True if
        ``status_flags`` or ``error_code`` changed.
        """
        raw = registers_to_bytes(registers)
        frame = unwrap_solaredge_frame(raw)
        if frame is None or frame.code != BI_STATUS_RESPONSE_CODE:
            return False, False
        if len(frame.payload) < BI_STATUS_MIN_PAYLOAD_LEN:
            return False, False

        prev_flags = self.telemetry.get("status_flags")
        prev_err = self.telemetry.get("error_code")
        new_data = decode_bi_status_payload(frame.payload)
        self.telemetry = new_data

        urgent = (
            (prev_flags is not None and prev_flags != new_data.get("status_flags"))
            or (prev_err is not None and prev_err != new_data.get("error_code"))
        )
        return True, urgent

    def to_payload(self, exclude_metrics: Optional[Collection[str]] = None) -> Dict[str, Any]:
        """Build the JSON state dictionary for publishing."""
        payload = dict(self.telemetry)
        if exclude_metrics:
            excluded = set(exclude_metrics)
            return {k: v for k, v in payload.items() if k not in excluded}
        return payload
