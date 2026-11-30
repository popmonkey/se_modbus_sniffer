"""Unit tests for passive RS485-1 bus discovery tracker and report formatting."""

from __future__ import annotations

import unittest

from se_modbus.discover import BusDiscoveryTracker, extract_ascii_hint
from se_modbus.modbus import (
    FC_READ_HOLDING_REGISTERS,
    FC_READ_INPUT_REGISTERS,
    ModbusTransaction,
)


class TestDiscover(unittest.TestCase):
    def test_extract_ascii_hint_sunspec(self) -> None:
        # "SunS" = 0x5375, 0x6e53
        self.assertEqual(extract_ascii_hint((0x5375, 0x6E53)), "SunS")
        # Binary telemetry should not produce an ASCII hint
        self.assertIsNone(extract_ascii_hint((0x0001, 0x0FA0, 0xFFFE, 0x0000)))

    def test_tracker_aggregates_changes_and_formats_report(self) -> None:
        tracker = BusDiscoveryTracker()
        tracker.record(
            [
                ModbusTransaction(
                    slave_id=2,
                    function_code=FC_READ_HOLDING_REGISTERS,
                    start_addr=40069,
                    quantity=3,
                    registers=(0x5375, 0x6E53, 100),
                    timestamp=10.0,
                ),
                ModbusTransaction(
                    slave_id=2,
                    function_code=FC_READ_HOLDING_REGISTERS,
                    start_addr=40069,
                    quantity=3,
                    registers=(0x5375, 0x6E53, 125),
                    timestamp=11.0,
                ),
                ModbusTransaction(
                    slave_id=15,
                    function_code=FC_READ_INPUT_REGISTERS,
                    start_addr=201,
                    quantity=2,
                    registers=(1, 4000),
                    timestamp=10.5,
                ),
            ]
        )

        report = tracker.format_report(
            duration_sec=10.0,
            frames_matched=3,
            frames_skipped=0,
            bytes_discarded=2,
            discarded_sample=b"\xaa\xbb",
            known_slaves={15: "configured battery: primary"},
        )
        self.assertIn("Slave 2 (0x02):", report)
        self.assertIn("FC03 ReadHold", report)
        self.assertIn("changed=[+2]", report)
        self.assertIn("Slave 15 (0x0f) (configured battery: primary):", report)
        self.assertIn("aabb", report)

        data = tracker.to_dict(
            duration_sec=10.0,
            frames_matched=3,
            frames_skipped=0,
            bytes_discarded=2,
            discarded_sample=b"\xaa\xbb",
            known_slaves={15: "configured battery: primary"},
        )
        self.assertEqual(data["total_transactions"], 3)
        self.assertEqual(len(data["blocks"]), 2)
        self.assertEqual(data["blocks"][0]["changed_offsets"], [2])
        self.assertEqual(data["blocks"][0]["avg_interval_sec"], 1.0)


if __name__ == "__main__":
    unittest.main()
