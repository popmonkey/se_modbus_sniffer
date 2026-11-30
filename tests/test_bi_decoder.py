"""Unit tests for SolarEdge BI-NUSGN-01 (FC 23 / 0x12345679) decoding and MQTT Discovery."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from se_modbus.bi_decoder import (
    BI_STATUS_RESPONSE_CODE,
    SE_BUS_MAGIC,
    BackupInterfaceState,
    decode_bi_status_payload,
    registers_to_bytes,
    unwrap_solaredge_frame,
)
from se_modbus.config import BackupInterfaceConfig, load_config
from se_modbus.modbus import (
    FC_READ_WRITE_MULTIPLE_REGISTERS,
    ModbusRTUParser,
)
from se_modbus.mqtt_publisher import (
    ALL_BI_METRIC_KEYS,
    build_bi_discovery_messages,
    build_removed_bi_discovery_topics,
    should_publish_bi,
)

# Exact real FC 23 request + response captured on RS485-1 between SE7600H-US and BI-NUSGN-01
REAL_BI_FC23_EXCHANGE_HEX = (
    "6017100000512000000b16123456790000ffff857c141c0373200602630026c99d4d8c"
    "601796123456792e00d1ff857c20060263141c0373802601000000000033a470434a89"
    "a13ea1e5704384a8f042be22f142ccfa6f421fd2a03f00004232c341000000000000f134"
    + ("ff" * 82)
    + "1ac1"
)


class TestBackupInterfaceDecoder(unittest.TestCase):
    def test_end_to_end_fc23_parse_and_bi_decode_real_capture(self) -> None:
        raw = bytes.fromhex(REAL_BI_FC23_EXCHANGE_HEX)
        parser = ModbusRTUParser(
            target_slaves=(96,),
            target_function_codes=(FC_READ_WRITE_MULTIPLE_REGISTERS,),
        )
        txs = parser.feed(raw, now=100.0)
        self.assertEqual(len(txs), 1)
        self.assertEqual(parser.bytes_discarded, 0)
        self.assertEqual(parser.buffer_size, 0)

        tx = txs[0]
        self.assertEqual(tx.slave_id, 96)
        self.assertEqual(tx.function_code, FC_READ_WRITE_MULTIPLE_REGISTERS)
        self.assertEqual(tx.quantity, 75)  # 150 bytes

        frame = unwrap_solaredge_frame(registers_to_bytes(tx.registers))
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(frame.src, 0x63020620)
        self.assertEqual(frame.dst, 0x73031C14)
        self.assertEqual(frame.code, BI_STATUS_RESPONSE_CODE)
        self.assertEqual(len(frame.payload), 46)

        state = BackupInterfaceState(bi_id="primary", slave_id=96)
        updated, urgent = state.update(tx.registers)
        self.assertTrue(updated)
        self.assertFalse(urgent)  # first update is not urgent

        t = state.telemetry
        self.assertEqual(t["status_code"], 1)
        self.assertEqual(t["status_flags"], "010000000000")
        self.assertAlmostEqual(t["grid_voltage_ll"], 240.64, places=2)
        self.assertAlmostEqual(t["load_voltage_ll"], 240.90, places=2)
        self.assertAlmostEqual(t["load_voltage_l1"], 120.33, places=2)
        self.assertAlmostEqual(t["load_voltage_l2"], 120.57, places=2)
        self.assertAlmostEqual(t["grid_frequency"], 59.99, places=2)
        self.assertEqual(t["error_code"], 0)
        self.assertAlmostEqual(t["temperature"], 24.4, places=1)

    def test_urgent_flag_on_status_or_error_change(self) -> None:
        payload = bytearray(46)
        struct.pack_into("<H", payload, 0, 1)
        struct.pack_into("<f", payload, 6, 240.0)
        struct.pack_into("<f", payload, 14, 240.0)
        struct.pack_into("<f", payload, 18, 120.0)
        struct.pack_into("<f", payload, 22, 120.0)
        struct.pack_into("<f", payload, 26, 60.0)
        struct.pack_into("<H", payload, 34, 0)
        struct.pack_into("<f", payload, 36, 25.0)

        def wrap_regs(pl: bytes) -> tuple[int, ...]:
            hdr = SE_BUS_MAGIC + struct.pack(
                "<HHHIIH", len(pl), (~len(pl)) & 0xFFFF, 1, 0x63020620, 0x73031C14, 0x2680
            )
            body = hdr + pl + b"\x00\x00"
            if len(body) % 2:
                body += b"\xff"
            return struct.unpack(f">{len(body) // 2}H", body)

        state = BackupInterfaceState(bi_id="primary", slave_id=96)
        self.assertEqual(state.update(wrap_regs(bytes(payload))), (True, False))
        # Same flags/error -> not urgent
        self.assertEqual(state.update(wrap_regs(bytes(payload))), (True, False))

        # Status byte changes (e.g., switch toggled or islanding) -> urgent!
        payload[0] = 2
        self.assertEqual(state.update(wrap_regs(bytes(payload))), (True, True))

        # Error code changes -> urgent!
        struct.pack_into("<H", payload, 34, 0x0010)
        self.assertEqual(state.update(wrap_regs(bytes(payload))), (True, True))
        self.assertEqual(state.telemetry["error_code"], 0x0010)

    def test_bi_discovery_and_config_loading(self) -> None:
        bi = BackupInterfaceConfig(
            bi_id="primary",
            slave_id=96,
            name="SolarEdge Backup Interface",
            serial_number="63020620-8B",
        )
        msgs = build_bi_discovery_messages(
            bi,
            base_topic="solaredge_rs485",
            exclude_metrics=("status_flags",),
        )
        self.assertEqual(len(msgs), len(ALL_BI_METRIC_KEYS) - 1)
        by_topic = dict(msgs)
        temp_cfg = by_topic["homeassistant/sensor/solaredge_bi_primary/temperature/config"]
        self.assertEqual(temp_cfg["state_topic"], "solaredge_rs485/bi_primary/state")
        self.assertEqual(temp_cfg["device"]["model"], "BI-NUSGN-01")
        self.assertEqual(temp_cfg["device"]["serial_number"], "63020620-8B")

        removed = build_removed_bi_discovery_topics(bi, exclude_metrics=("status_flags",))
        self.assertEqual(
            removed, ["homeassistant/sensor/solaredge_bi_primary/status_flags/config"]
        )

        state = BackupInterfaceState(bi_id="primary", slave_id=96, telemetry={"status_code": 1})
        self.assertTrue(should_publish_bi(state, urgent=False, interval_sec=10.0, now=5.0))
        state.last_published_ts = 5.0
        self.assertFalse(should_publish_bi(state, urgent=False, interval_sec=10.0, now=10.0))
        self.assertTrue(should_publish_bi(state, urgent=True, interval_sec=10.0, now=10.0))

        yaml_text = """
waveshare:
  host: 192.168.13.50
  port: 4196
exclude_bi_metrics:
  - status_flags
backup_interface:
  bi_id: primary
  slave_id: 96
  name: SolarEdge Backup Interface
  serial_number: 63020620-8B
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(yaml_text, encoding="utf-8")
            cfg = load_config(cfg_path)
            self.assertEqual(set(cfg.backup_interfaces.keys()), {96})
            self.assertEqual(cfg.backup_interfaces[96].serial_number, "63020620-8B")
            self.assertEqual(cfg.exclude_bi_metrics, ("status_flags",))


if __name__ == "__main__":
    unittest.main()
