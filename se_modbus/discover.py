"""Passive RS485-1 Modbus RTU bus discovery and traffic summary."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from se_modbus.modbus import (
    FC_READ_HOLDING_REGISTERS,
    FC_READ_INPUT_REGISTERS,
    FC_READ_WRITE_MULTIPLE_REGISTERS,
    FC_WRITE_MULTIPLE_REGISTERS,
    FC_WRITE_SINGLE_REGISTER,
    ModbusTransaction,
)

FC_LABELS: Dict[int, str] = {
    FC_READ_HOLDING_REGISTERS: "FC03 ReadHold",
    FC_READ_INPUT_REGISTERS: "FC04 ReadIn",
    FC_WRITE_SINGLE_REGISTER: "FC06 Write1",
    FC_WRITE_MULTIPLE_REGISTERS: "FC10 WriteN",
    FC_READ_WRITE_MULTIPLE_REGISTERS: "FC23 ReadWrite",
}

BlockKey = Tuple[int, int, int, int]  # (slave_id, function_code, start_addr, quantity)


def extract_ascii_hint(registers: Tuple[int, ...], min_chars: int = 4) -> Optional[str]:
    """Return a printable ASCII string if registers decode cleanly to text (e.g. SunSpec)."""
    if not registers:
        return None
    raw = struct.pack(f">{len(registers)}H", *registers)
    # Strip trailing NUL padding common in SunSpec fixed-width strings
    trimmed = raw.rstrip(b"\x00 ")
    if len(trimmed) < min_chars:
        return None
    printable = sum(1 for b in trimmed if 0x20 <= b <= 0x7E)
    if printable / len(trimmed) < 0.85:
        return None
    text = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in trimmed)
    return text.strip() or None


@dataclass
class BlockObservation:
    """Aggregated observations for a single (slave, fc, start_addr, quantity) block."""

    slave_id: int
    function_code: int
    start_addr: int
    quantity: int
    count: int = 0
    first_ts: float = 0.0
    last_ts: float = 0.0
    first_registers: Tuple[int, ...] = ()
    last_registers: Tuple[int, ...] = ()
    changed_offsets: Set[int] = field(default_factory=set)

    def record(self, tx: ModbusTransaction) -> None:
        if self.count == 0:
            self.first_ts = tx.timestamp
            self.first_registers = tx.registers
        else:
            for idx, (prev, curr) in enumerate(zip(self.last_registers, tx.registers)):
                if prev != curr:
                    self.changed_offsets.add(idx)
        self.count += 1
        self.last_ts = tx.timestamp
        self.last_registers = tx.registers

    @property
    def avg_interval_sec(self) -> Optional[float]:
        if self.count < 2:
            return None
        elapsed = self.last_ts - self.first_ts
        if elapsed <= 0:
            return None
        return elapsed / (self.count - 1)

    def to_dict(self) -> Dict[str, Any]:
        interval = self.avg_interval_sec
        return {
            "slave_id": self.slave_id,
            "function_code": self.function_code,
            "function_label": FC_LABELS.get(self.function_code, f"FC{self.function_code:02X}"),
            "start_addr": self.start_addr,
            "start_addr_hex": f"0x{self.start_addr:04x}",
            "quantity": self.quantity,
            "count": self.count,
            "avg_interval_sec": round(interval, 2) if interval is not None else None,
            "changed_offsets": sorted(self.changed_offsets),
            "ascii_hint": extract_ascii_hint(self.last_registers),
            "first_registers": list(self.first_registers),
            "last_registers": list(self.last_registers),
            "last_registers_hex": [f"0x{v:04x}" for v in self.last_registers],
        }


class BusDiscoveryTracker:
    """Collects and summarizes all Modbus RTU transactions observed on the bus."""

    def __init__(self) -> None:
        self._blocks: Dict[BlockKey, BlockObservation] = {}
        self.total_transactions: int = 0

    def record(self, transactions: Iterable[ModbusTransaction]) -> None:
        for tx in transactions:
            key: BlockKey = (tx.slave_id, tx.function_code, tx.start_addr, tx.quantity)
            obs = self._blocks.get(key)
            if obs is None:
                obs = BlockObservation(
                    slave_id=tx.slave_id,
                    function_code=tx.function_code,
                    start_addr=tx.start_addr,
                    quantity=tx.quantity,
                )
                self._blocks[key] = obs
            obs.record(tx)
            self.total_transactions += 1

    def observations(self) -> List[BlockObservation]:
        return sorted(
            self._blocks.values(),
            key=lambda o: (o.slave_id, o.function_code, o.start_addr, o.quantity),
        )

    def to_dict(
        self,
        *,
        duration_sec: float,
        frames_matched: int,
        frames_skipped: int,
        bytes_discarded: int,
        discarded_sample: bytes = b"",
        known_slaves: Optional[Dict[int, str]] = None,
    ) -> Dict[str, Any]:
        return {
            "duration_sec": round(duration_sec, 2),
            "total_transactions": self.total_transactions,
            "frames_matched": frames_matched,
            "frames_skipped": frames_skipped,
            "bytes_discarded": bytes_discarded,
            "discarded_sample_hex": discarded_sample.hex(),
            "known_slaves": {str(k): v for k, v in (known_slaves or {}).items()},
            "blocks": [obs.to_dict() for obs in self.observations()],
        }

    def format_report(
        self,
        *,
        duration_sec: float,
        frames_matched: int,
        frames_skipped: int,
        bytes_discarded: int,
        discarded_sample: bytes = b"",
        known_slaves: Optional[Dict[int, str]] = None,
        max_preview_regs: int = 12,
    ) -> str:
        known = known_slaves or {}
        obs_list = self.observations()

        lines: List[str] = [
            f"=== RS485-1 Bus Discovery Report ({duration_sec:.1f}s) ===",
            (
                f"Transactions: {self.total_transactions} | "
                f"Matched: {frames_matched} | Skipped: {frames_skipped} | "
                f"Discarded bytes: {bytes_discarded}"
            ),
        ]

        if not obs_list:
            lines.append("No valid Modbus RTU transactions observed.")
        else:
            by_slave: Dict[int, List[BlockObservation]] = {}
            for obs in obs_list:
                by_slave.setdefault(obs.slave_id, []).append(obs)

            for slave_id, blocks in by_slave.items():
                label = f" ({known[slave_id]})" if slave_id in known else ""
                lines.append("")
                lines.append(f"Slave {slave_id} (0x{slave_id:02x}){label}:")
                for obs in blocks:
                    fc_str = FC_LABELS.get(obs.function_code, f"FC{obs.function_code:02X}")
                    interval = obs.avg_interval_sec
                    rate_str = f"~{interval:.2f}s" if interval is not None else "once"
                    if obs.changed_offsets:
                        changed_sorted = sorted(obs.changed_offsets)
                        if len(changed_sorted) > 8:
                            changed_str = (
                                "changed=["
                                + ",".join(f"+{i}" for i in changed_sorted[:8])
                                + f",...({len(changed_sorted)})]"
                            )
                        else:
                            changed_str = "changed=[" + ",".join(f"+{i}" for i in changed_sorted) + "]"
                    else:
                        changed_str = "static"

                    lines.append(
                        f"  {fc_str:<13} addr={obs.start_addr:<5d} (0x{obs.start_addr:04x}) "
                        f"qty={obs.quantity:<3d} | {obs.count:>4d}x ({rate_str:<7}) | {changed_str}"
                    )

                    preview_regs = obs.last_registers[:max_preview_regs]
                    hex_str = " ".join(f"{v:04x}" for v in preview_regs)
                    if len(obs.last_registers) > max_preview_regs:
                        hex_str += f" ... (+{len(obs.last_registers) - max_preview_regs} more)"
                    lines.append(f"    last hex: {hex_str}")

                    ascii_hint = extract_ascii_hint(obs.last_registers)
                    if ascii_hint:
                        lines.append(f"    ascii:    {ascii_hint!r}")

        if bytes_discarded > 0 and discarded_sample:
            sample_hex = discarded_sample[:64].hex()
            lines.append("")
            lines.append(
                f"Discarded bytes sample (first {min(len(discarded_sample), 64)} of {bytes_discarded}B): "
                f"{sample_hex}"
            )

        return "\n".join(lines)
