"""LG Chem RESU10H Modbus FC 04 register decoder."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Collection, Dict, Optional, Sequence, Tuple

BLOCK_TELEMETRY_START = 201  # 0x00c9
BLOCK_TELEMETRY_QTY = 29

BLOCK_FAULTS_START = 2001  # 0x07d1
BLOCK_FAULTS_QTY = 10

STATE_ENUM: Dict[int, str] = {
    0: "Off",
    1: "Standby",
    2: "Initializing",
    3: "Active",
    4: "Fault",
}


def to_i16(value: int) -> int:
    """Interpret an unsigned 16-bit register value as signed two's-complement."""
    return value - 0x10000 if value >= 0x8000 else value


def decode_state_enum(value: int, active_power: Optional[int] = None) -> str:
    """Map register 201 operating mode (+ optional active power) to human-readable state.

    On LG Chem RESU10H, reg 201 == 3 means the DC/DC converter is active/regulating
    for both charging (active_power > 0) and discharging (active_power < 0).
    """
    if value == 3 and active_power is not None:
        if active_power > 0:
            return "Charging"
        if active_power < 0:
            return "Discharging"
        return "Active"
    return STATE_ENUM.get(value, f"Unknown ({value})")


def decode_block_201(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode LG Chem RESU10H Block 201 (0x00c9) x 29 input registers."""
    if len(registers) < BLOCK_TELEMETRY_QTY:
        raise ValueError(
            f"Block 201 requires {BLOCK_TELEMETRY_QTY} registers, got {len(registers)}"
        )

    def u16(addr: int) -> int:
        return registers[addr - BLOCK_TELEMETRY_START]

    def i16(addr: int) -> int:
        return to_i16(registers[addr - BLOCK_TELEMETRY_START])

    reg_201 = u16(201)
    active_power = i16(203)
    reg_204 = u16(204)
    reg_205 = u16(205)
    reg_206 = u16(206)

    soe_percent: Optional[float] = (
        round((reg_206 / reg_205) * 100.0, 1) if reg_205 > 0 else None
    )
    soh_percent: Optional[float] = (
        round((reg_205 / reg_204) * 100.0, 1) if reg_204 > 0 else None
    )

    return {
        "state": decode_state_enum(reg_201, active_power=active_power),
        "state_code": reg_201,
        "dc_bus_voltage": round(u16(202) * 0.1, 1),
        "active_power": active_power,
        "rated_nominal_capacity": reg_204,
        "full_available_capacity": reg_205,
        "remaining_energy": reg_206,
        "dc_bus_current": round(i16(207) * 0.1, 1),
        "max_continuous_charge_limit": u16(211),
        "max_continuous_discharge_limit": u16(212),
        "dynamic_charge_power_limit": u16(213),
        "dynamic_discharge_power_limit": u16(214),
        "max_temperature": round(i16(217) * 0.1, 1),
        "min_temperature": round(i16(219) * 0.1, 1),
        "avg_temperature": round(i16(225) * 0.1, 1),
        "peak_10s_discharge_limit": u16(229),
        "soe_percent": soe_percent,
        "soh_percent": soh_percent,
    }


def decode_block_2001(registers: Sequence[int]) -> Dict[str, Any]:
    """Decode LG Chem RESU10H Block 2001 (0x07d1) x 10 fault/alarm registers."""
    if len(registers) < BLOCK_FAULTS_QTY:
        raise ValueError(
            f"Block 2001 requires {BLOCK_FAULTS_QTY} registers, got {len(registers)}"
        )

    non_zero = [
        f"{BLOCK_FAULTS_START + idx}:0x{val:04x}"
        for idx, val in enumerate(registers[:BLOCK_FAULTS_QTY])
        if val != 0
    ]

    return {
        "fault_active": len(non_zero) > 0,
        "fault_registers": ",".join(non_zero) if non_zero else "none",
    }


@dataclass
class BatteryState:
    """Merged live telemetry state for a single battery pack."""

    pack_id: str
    slave_id: int
    telemetry: Dict[str, Any] = field(default_factory=dict)
    faults: Dict[str, Any] = field(default_factory=dict)
    last_published_ts: float = 0.0

    def update(self, start_addr: int, registers: Sequence[int]) -> Tuple[bool, bool]:
        """Apply a decoded FC 04 block.

        Returns ``(updated, urgent)`` where ``urgent`` is True if ``state``
        (reg 201) or ``fault_active`` changed.
        """
        if start_addr == BLOCK_TELEMETRY_START and len(registers) >= BLOCK_TELEMETRY_QTY:
            prev_state = self.telemetry.get("state")
            new_data = decode_block_201(registers)
            self.telemetry = new_data
            urgent = prev_state is not None and prev_state != new_data["state"]
            return True, urgent

        if start_addr == BLOCK_FAULTS_START and len(registers) >= BLOCK_FAULTS_QTY:
            prev_fault = self.faults.get("fault_active")
            new_faults = decode_block_2001(registers)
            self.faults = new_faults
            urgent = prev_fault is not None and prev_fault != new_faults["fault_active"]
            return True, urgent

        return False, False

    def to_payload(self, exclude_metrics: Optional[Collection[str]] = None) -> Dict[str, Any]:
        """Build the combined JSON state dictionary for publishing."""
        payload: Dict[str, Any] = {}
        payload.update(self.telemetry)
        payload.update(self.faults)
        if exclude_metrics:
            excluded = set(exclude_metrics)
            return {k: v for k, v in payload.items() if k not in excluded}
        return payload
