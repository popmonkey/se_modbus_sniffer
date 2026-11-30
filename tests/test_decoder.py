"""Unit tests for LG Chem RESU10H Block 201 and Block 2001 register decoding."""

from __future__ import annotations

import struct
import unittest

from se_modbus.decoder import (
    BatteryState,
    decode_block_201,
    decode_block_2001,
    to_i16,
)
from se_modbus.modbus import FC_READ_INPUT_REGISTERS, ModbusRTUParser, append_crc16


def _u16_from_i16(val: int) -> int:
    return val & 0xFFFF


class TestResu10hDecoder(unittest.TestCase):
    def test_decode_block_201_real_sample_hex_discharging(self) -> None:
        # Build a realistic LG Chem RESU10H Block 201 (29 registers) frame in raw hex:
        # 201: 4 (Discharging)
        # 202: 3985 -> 398.5 V
        # 203: -2450 W (0xF66E)
        # 204: 9800 Wh (rated nominal)
        # 205: 9114 Wh (full available -> SoH = 93.0%)
        # 206: 6835 Wh (remaining -> SoE = 75.0%)
        # 207: -62 -> -6.2 A (0xFFC2)
        # 211: 5000 W (max continuous charge)
        # 212: 5000 W (max continuous discharge)
        # 213: 4800 W (dynamic charge limit)
        # 214: 4950 W (dynamic discharge limit)
        # 217: 268 -> 26.8 °C (max temp)
        # 219: -15 -> -1.5 °C (0xFFF1, signed negative temp test)
        # 225: 254 -> 25.4 °C (avg / DC-DC temp)
        # 229: 7000 W (peak 10s discharge)
        regs = [0] * 29
        regs[201 - 201] = 3  # Active DC/DC regulating (Discharging because power < 0)
        regs[202 - 201] = 3985
        regs[203 - 201] = _u16_from_i16(-2450)
        regs[204 - 201] = 9800
        regs[205 - 201] = 9114
        regs[206 - 201] = 6835
        regs[207 - 201] = _u16_from_i16(-62)
        regs[211 - 201] = 5000
        regs[212 - 201] = 5000
        regs[213 - 201] = 4800
        regs[214 - 201] = 4950
        regs[217 - 201] = 268
        regs[219 - 201] = _u16_from_i16(-15)
        regs[225 - 201] = 254
        regs[229 - 201] = 7000

        req_hex = append_crc16(struct.pack(">BBHH", 0x0F, FC_READ_INPUT_REGISTERS, 201, 29)).hex()
        resp_hex = append_crc16(
            struct.pack(">BBB", 0x0F, FC_READ_INPUT_REGISTERS, 58)
            + struct.pack(">29H", *regs)
        ).hex()

        parser = ModbusRTUParser(target_slaves=(14, 15))
        txs = parser.feed(bytes.fromhex(req_hex + resp_hex), now=1.0)
        self.assertEqual(len(txs), 1)

        decoded = decode_block_201(txs[0].registers)
        self.assertEqual(decoded["state"], "Discharging")
        self.assertEqual(decoded["dc_bus_voltage"], 398.5)
        self.assertEqual(decoded["active_power"], -2450)
        self.assertEqual(decoded["rated_nominal_capacity"], 9800)
        self.assertEqual(decoded["full_available_capacity"], 9114)
        self.assertEqual(decoded["remaining_energy"], 6835)
        self.assertEqual(decoded["dc_bus_current"], -6.2)
        self.assertEqual(decoded["max_continuous_charge_limit"], 5000)
        self.assertEqual(decoded["max_continuous_discharge_limit"], 5000)
        self.assertEqual(decoded["dynamic_charge_power_limit"], 4800)
        self.assertEqual(decoded["dynamic_discharge_power_limit"], 4950)
        self.assertEqual(decoded["max_temperature"], 26.8)
        self.assertEqual(decoded["min_temperature"], -1.5)
        self.assertEqual(decoded["avg_temperature"], 25.4)
        self.assertEqual(decoded["peak_10s_discharge_limit"], 7000)
        self.assertEqual(decoded["soe_percent"], 75.0)
        self.assertEqual(decoded["soh_percent"], 93.0)

    def test_state_enums_and_zero_capacity_guard(self) -> None:
        regs = [0] * 29
        regs[0] = 1
        d1 = decode_block_201(regs)
        self.assertEqual(d1["state"], "Standby")
        self.assertIsNone(d1["soe_percent"])
        self.assertIsNone(d1["soh_percent"])

        regs[0] = 3
        regs[2] = 0
        self.assertEqual(decode_block_201(regs)["state"], "Active")

        regs[2] = 1500
        self.assertEqual(decode_block_201(regs)["state"], "Charging")

        regs[2] = _u16_from_i16(-981)
        self.assertEqual(decode_block_201(regs)["state"], "Discharging")

        regs[0] = 4
        self.assertEqual(decode_block_201(regs)["state"], "Fault")

        regs[0] = 99
        self.assertEqual(decode_block_201(regs)["state"], "Unknown (99)")

    def test_decode_block_2001_faults(self) -> None:
        clean = decode_block_2001([0] * 10)
        self.assertFalse(clean["fault_active"])
        self.assertEqual(clean["fault_registers"], "none")

        faulty_regs = [0] * 10
        faulty_regs[0] = 0x0004  # reg 2001
        faulty_regs[4] = 0x0100  # reg 2005
        faulty = decode_block_2001(faulty_regs)
        self.assertTrue(faulty["fault_active"])
        self.assertEqual(faulty["fault_registers"], "2001:0x0004,2005:0x0100")

    def test_battery_state_urgency_on_state_and_fault_changes(self) -> None:
        st = BatteryState(pack_id="primary", slave_id=15)

        regs = [0] * 29
        regs[0] = 1  # Standby
        updated, urgent = st.update(201, regs)
        self.assertTrue(updated)
        self.assertFalse(urgent)  # initial populate, not a transition

        # Same state -> not urgent
        updated, urgent = st.update(201, regs)
        self.assertTrue(updated)
        self.assertFalse(urgent)

        # Transition Standby -> Charging -> urgent!
        regs[0] = 3
        updated, urgent = st.update(201, regs)
        self.assertTrue(updated)
        self.assertTrue(urgent)

        # Initial fault block (all zero) -> not urgent
        updated, urgent = st.update(2001, [0] * 10)
        self.assertTrue(updated)
        self.assertFalse(urgent)

        # Fault becomes active -> urgent!
        updated, urgent = st.update(2001, [0x0001] + [0] * 9)
        self.assertTrue(updated)
        self.assertTrue(urgent)

    def test_to_i16(self) -> None:
        self.assertEqual(to_i16(0), 0)
        self.assertEqual(to_i16(32767), 32767)
        self.assertEqual(to_i16(32768), -32768)
        self.assertEqual(to_i16(65535), -1)


if __name__ == "__main__":
    unittest.main()
