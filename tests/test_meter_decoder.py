"""Unit tests for WattNode Modbus meter decoder, config, and MQTT Discovery."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from se_modbus.config import MeterConfig, load_config
from se_modbus.meter_decoder import (
    BLOCK_METER_BASIC_QTY,
    BLOCK_METER_BASIC_START,
    BLOCK_METER_EXTENDED_QTY,
    BLOCK_METER_EXTENDED_START,
    BLOCK_METER_FAST_EXT_QTY,
    BLOCK_METER_FAST_POWER_START,
    MeterState,
    decode_cdab_float32,
    decode_meter_block_1000,
    decode_meter_block_1038,
    decode_meter_block_1100,
    decode_meter_block_1138,
)
from se_modbus.mqtt_publisher import (
    ALL_METER_METRIC_KEYS,
    build_meter_discovery_messages,
    build_removed_meter_discovery_topics,
    should_publish_meter,
)


def encode_cdab_float32(val: float) -> tuple[int, int]:
    lo, hi = struct.unpack("<HH", struct.pack("<f", val))
    return lo, hi


class TestWattNodeMeterDecoder(unittest.TestCase):
    def test_decode_block_1000_real_slave2_inverted_and_normal(self) -> None:
        # Real Slave 2 (Meter 2 E+I) capture from RS485-1 bus
        regs = [
            0xB181, 0xC595,  # 1000 EnergySum = -4790.188 kWh
            0x3097, 0x46DE,  # 1002 EnergyPosSum = 28440.295 kWh (Imported on Grid meter)
            0xB181, 0xC595,  # 1004 EnergySumNR
            0x3097, 0x46DE,  # 1006 EnergyPosSumNR
            0xE72E, 0x41F2,  # 1008 PowerSum = +30.36 W (Importing)
            0xE8D1, 0x4286,  # 1010 PowerA = +67.45 W
            0x1893, 0xC214,  # 1012 PowerB = -37.02 W
            0xA882, 0xBC7B,  # 1014 PowerC = -0.02 W
            0x0000, 0x0000,  # 1016 VoltAvgLN
            0xD71F, 0x42F2,  # 1018 VoltA = 121.42 V
            0x0BEC, 0x42F2,  # 1020 VoltB = 121.02 V
            0xCCCD, 0x3E28,  # 1022 VoltC = 0.16 V
            0x0000, 0x0000,
            0x0000, 0x0000,
            0x0000, 0x0000,
            0x0000, 0x0000,
            0xF5C3, 0x426F,  # 1032 Freq = 59.99 Hz
        ]
        # Default (invert_direction=False, e.g., Production meter)
        normal = decode_meter_block_1000(regs, invert_direction=False)
        self.assertAlmostEqual(normal["energy_net"], -4790.188, places=2)
        self.assertAlmostEqual(normal["energy_exported"], 28440.295, places=2)
        self.assertAlmostEqual(normal["power"], 30.36, places=2)
        self.assertAlmostEqual(normal["power_a"], 67.45, places=2)
        self.assertAlmostEqual(normal["power_b"], -37.02, places=2)

        # Inverted (invert_direction=True, Grid E+I meter matching SolarEdge sign)
        inv = decode_meter_block_1000(regs, invert_direction=True)
        self.assertAlmostEqual(inv["energy_net"], 4790.188, places=2)
        self.assertAlmostEqual(inv["energy_imported"], 28440.295, places=2)
        self.assertNotIn("energy_exported", inv)
        self.assertAlmostEqual(inv["power"], -30.36, places=2)
        self.assertAlmostEqual(inv["power_a"], -67.45, places=2)
        self.assertAlmostEqual(inv["power_b"], 37.02, places=2)
        self.assertAlmostEqual(inv["voltage_a"], 121.42, places=2)
        self.assertAlmostEqual(inv["voltage_b"], 121.02, places=2)
        self.assertAlmostEqual(inv["frequency"], 59.99, places=2)

    def test_decode_block_1038_fast_power(self) -> None:
        # Real Slave 2 fast power block: 1e4f 4286 8c7e c249 a882 bc7b
        regs = [0x1E4F, 0x4286, 0x8C7E, 0xC249, 0xA882, 0xBC7B]
        normal = decode_meter_block_1038(regs, invert_direction=False)
        self.assertAlmostEqual(normal["power_a"], 67.06, places=2)
        self.assertAlmostEqual(normal["power_b"], -50.39, places=2)
        self.assertAlmostEqual(normal["power_c"], -0.02, places=2)
        self.assertAlmostEqual(normal["power"], 16.66, places=2)

        inv = decode_meter_block_1038(regs, invert_direction=True)
        self.assertAlmostEqual(inv["power_a"], -67.06, places=2)
        self.assertAlmostEqual(inv["power_b"], 50.39, places=2)
        self.assertAlmostEqual(inv["power"], -16.66, places=2)

    def test_decode_block_1100_and_1138(self) -> None:
        regs_1100 = [0] * BLOCK_METER_EXTENDED_QTY
        regs_1100[12:14] = encode_cdab_float32(33230.484)  # 1112 EnergyNegSum
        regs_1100[38:40] = encode_cdab_float32(0.992)  # 1138 power_factor
        regs_1100[46:48] = encode_cdab_float32(-62.91)  # 1146 reactive_power
        regs_1100[54:56] = encode_cdab_float32(918.58)  # 1154 apparent_power
        regs_1100[62:64] = encode_cdab_float32(2.152)  # 1162 current_a
        regs_1100[64:66] = encode_cdab_float32(2.864)  # 1164 current_b
        regs_1100[66:68] = encode_cdab_float32(3.785)  # 1166 current_c

        d1100_normal = decode_meter_block_1100(regs_1100, invert_direction=False)
        self.assertAlmostEqual(d1100_normal["energy_imported"], 33230.484, places=3)
        self.assertAlmostEqual(d1100_normal["power_factor"], 0.992, places=3)
        self.assertAlmostEqual(d1100_normal["reactive_power"], -62.91, places=2)
        self.assertAlmostEqual(d1100_normal["apparent_power"], 918.58, places=2)
        self.assertAlmostEqual(d1100_normal["current_a"], 2.152, places=3)
        self.assertAlmostEqual(d1100_normal["current_b"], 2.864, places=3)
        self.assertAlmostEqual(d1100_normal["current_c"], 3.785, places=3)

        d1100_inv = decode_meter_block_1100(regs_1100, invert_direction=True)
        self.assertAlmostEqual(d1100_inv["energy_exported"], 33230.484, places=3)
        self.assertNotIn("energy_imported", d1100_inv)

        regs_1138 = regs_1100[38 : 38 + BLOCK_METER_FAST_EXT_QTY]
        d1138 = decode_meter_block_1138(regs_1138)
        self.assertAlmostEqual(d1138["power_factor"], 0.992, places=3)
        self.assertAlmostEqual(d1138["current_c"], 3.785, places=3)

    def test_nan_float_returns_none(self) -> None:
        self.assertIsNone(decode_cdab_float32([0x0000, 0x7FC0], 0))

    def test_meter_state_readiness_and_throttling(self) -> None:
        state = MeterState(meter_id="grid", slave_id=2, invert_direction=True)
        # Fast block alone is not ready until 1000 & 1100 arrive
        self.assertTrue(state.update(BLOCK_METER_FAST_POWER_START, [0] * 6))
        self.assertFalse(should_publish_meter(state, interval_sec=2.0, now=10.0))

        self.assertTrue(state.update(BLOCK_METER_BASIC_START, [0] * BLOCK_METER_BASIC_QTY))
        self.assertFalse(should_publish_meter(state, interval_sec=2.0, now=11.0))

        self.assertTrue(state.update(BLOCK_METER_EXTENDED_START, [0] * BLOCK_METER_EXTENDED_QTY))
        self.assertTrue(should_publish_meter(state, interval_sec=2.0, now=12.0))

        state.last_published_ts = 12.0
        self.assertFalse(should_publish_meter(state, interval_sec=2.0, now=13.5))
        self.assertTrue(should_publish_meter(state, interval_sec=2.0, now=14.0))

        # Unhandled block returns False
        self.assertFalse(state.update(1700, [0] * 23))

    def test_meter_discovery_and_config_loading(self) -> None:
        meter = MeterConfig(
            meter_id="grid",
            slave_id=2,
            name="SolarEdge Meter 2 Grid",
            invert_direction=True,
        )
        msgs = build_meter_discovery_messages(
            meter,
            base_topic="solaredge_rs485",
            exclude_metrics=("reactive_power", "apparent_power"),
        )
        self.assertEqual(len(msgs), len(ALL_METER_METRIC_KEYS) - 2)
        by_topic = dict(msgs)
        power_cfg = by_topic["homeassistant/sensor/wattnode_grid/power/config"]
        self.assertEqual(power_cfg["state_topic"], "solaredge_rs485/meter_grid/state")
        self.assertEqual(power_cfg["unit_of_measurement"], "W")

        exp_cfg = by_topic["homeassistant/sensor/wattnode_grid/energy_exported/config"]
        self.assertEqual(exp_cfg["name"], "Energy Exported")
        self.assertEqual(exp_cfg["state_class"], "total_increasing")

        imp_cfg = by_topic["homeassistant/sensor/wattnode_grid/energy_imported/config"]
        self.assertEqual(imp_cfg["name"], "Energy Imported")
        self.assertEqual(imp_cfg["state_class"], "total_increasing")

        removed = build_removed_meter_discovery_topics(
            meter, exclude_metrics=("reactive_power",)
        )
        self.assertEqual(
            removed,
            [
                "homeassistant/sensor/wattnode_grid/energy_pos/config",
                "homeassistant/sensor/wattnode_grid/energy_neg/config",
                "homeassistant/sensor/wattnode_grid/energy_sum/config",
                "homeassistant/sensor/wattnode_grid/reactive_power/config",
            ],
        )

        yaml_text = """
waveshare:
  host: 192.168.13.50
  port: 4196
publish_interval_sec: 10
meter_publish_interval_sec: 2
exclude_meter_metrics:
  - reactive_power
meters:
  - meter_id: production
    slave_id: 1
    name: SolarEdge Meter 1 Production
    invert_direction: false
  - meter_id: grid
    slave_id: 2
    name: SolarEdge Meter 2 Grid
    invert_direction: true
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(yaml_text, encoding="utf-8")
            cfg = load_config(cfg_path)
            self.assertEqual(cfg.meter_publish_interval_sec, 2.0)
            self.assertEqual(cfg.exclude_meter_metrics, ("reactive_power",))
            self.assertEqual(set(cfg.meters.keys()), {1, 2})
            self.assertFalse(cfg.meters[1].invert_direction)
            self.assertTrue(cfg.meters[2].invert_direction)


if __name__ == "__main__":
    unittest.main()
