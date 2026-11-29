"""Unit tests for Home Assistant MQTT Discovery, throttling, and config loading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from se_modbus.config import BatteryConfig, _parse_simple_yaml, load_config
from se_modbus.decoder import BatteryState
from se_modbus.mqtt_publisher import (
    SENSOR_DEFINITIONS,
    build_discovery_messages,
    build_removed_discovery_topics,
    should_publish,
)


class TestMqttDiscoveryAndThrottling(unittest.TestCase):
    def test_discovery_messages_structure(self) -> None:
        bat = BatteryConfig(
            pack_id="primary",
            slave_id=15,
            name="LG Chem RESU10H Primary",
            serial_number="TEST_SERIAL_001",
        )
        msgs = dict(build_discovery_messages(bat, base_topic="solaredge_rs485"))

        self.assertEqual(len(msgs), len(SENSOR_DEFINITIONS))
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/dc_bus_voltage/config", msgs)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/soe_percent/config", msgs)
        self.assertIn("homeassistant/binary_sensor/lg_resu10h_primary/fault_active/config", msgs)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/fault_registers/config", msgs)

        fault = msgs["homeassistant/binary_sensor/lg_resu10h_primary/fault_active/config"]
        self.assertEqual(fault["device_class"], "problem")
        self.assertEqual(fault["payload_on"], "true")
        self.assertEqual(fault["payload_off"], "false")
        self.assertEqual(
            fault["value_template"],
            "{{ 'true' if value_json.fault_active else 'false' }}",
        )

        volt = msgs["homeassistant/sensor/lg_resu10h_primary/dc_bus_voltage/config"]
        self.assertEqual(volt["unique_id"], "lg_resu10h_primary_dc_bus_voltage")
        self.assertEqual(volt["state_topic"], "solaredge_rs485/battery_primary/state")
        self.assertEqual(volt["availability_topic"], "solaredge_rs485/status")
        self.assertEqual(volt["value_template"], "{{ value_json.dc_bus_voltage }}")
        self.assertEqual(volt["device_class"], "voltage")
        self.assertEqual(volt["state_class"], "measurement")
        self.assertEqual(volt["unit_of_measurement"], "V")
        self.assertEqual(volt["device"]["identifiers"], ["lg_resu10h_primary"])
        self.assertEqual(volt["device"]["serial_number"], "TEST_SERIAL_001")

    def test_throttling_and_urgent_bypass(self) -> None:
        st = BatteryState(pack_id="secondary", slave_id=14)
        self.assertFalse(should_publish(st, urgent=False, interval_sec=10.0, now=100.0))

        st.update(201, [1] + [0] * 28)
        # First publish is always allowed
        self.assertTrue(should_publish(st, urgent=False, interval_sec=10.0, now=100.0))
        st.last_published_ts = 100.0

        # Within interval -> throttled
        self.assertFalse(should_publish(st, urgent=False, interval_sec=10.0, now=105.0))

        # Urgent change bypasses throttle immediately
        self.assertTrue(should_publish(st, urgent=True, interval_sec=10.0, now=105.0))

        # After interval -> allowed
        self.assertTrue(should_publish(st, urgent=False, interval_sec=10.0, now=110.0))

    def test_load_config_from_yaml_with_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.yaml"
            cfg_path.write_text(
                "# Test config\n"
                "waveshare:\n"
                '  host: "10.0.0.50"\n'
                "  port: 5000\n"
                "  timeout_sec: 20\n"
                "mqtt:\n"
                '  host: "10.0.0.10"\n'
                "  port: 1883\n"
                '  user: "u1"\n'
                '  password: "p1"\n'
                '  base_topic: "custom_se"\n'
                "publish_interval_sec: 15\n"
                "batteries:\n"
                '  - pack_id: "primary"\n'
                "    slave_id: 15\n"
                '    name: "LG Chem RESU10H Primary"\n'
                '    serial_number: "SN-12345"\n',
                encoding="utf-8",
            )
            keys = [
                "WAVESHARE_HOST",
                "WAVESHARE_PORT",
                "MQTT_HOST",
                "MQTT_PORT",
                "MQTT_USER",
                "MQTT_PASSWORD",
                "MQTT_BASE_TOPIC",
                "PUBLISH_INTERVAL_SEC",
            ]
            saved = {k: os.environ.pop(k, None) for k in keys}
            try:
                os.environ["MQTT_HOST"] = "10.0.0.99"
                cfg = load_config(config_path=cfg_path)
                self.assertEqual(cfg.waveshare_host, "10.0.0.50")
                self.assertEqual(cfg.waveshare_port, 5000)
                self.assertEqual(cfg.tcp_timeout_sec, 20.0)
                self.assertEqual(cfg.mqtt_host, "10.0.0.99")  # env override
                self.assertEqual(cfg.mqtt_user, "u1")
                self.assertEqual(cfg.mqtt_password, "p1")
                self.assertEqual(cfg.mqtt_base_topic, "custom_se")
                self.assertEqual(cfg.publish_interval_sec, 15.0)
                self.assertEqual(cfg.batteries[15].serial_number, "SN-12345")
                self.assertEqual(list(cfg.batteries.keys()), [15])
                self.assertEqual(cfg.exclude_metrics, ())
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_exclude_metrics_discovery_and_payload(self) -> None:
        bat = BatteryConfig(
            pack_id="primary",
            slave_id=15,
            name="LG Chem RESU10H Primary",
        )
        excluded = (
            "state",
            "dc_bus_voltage",
            "dc_bus_current",
            "remaining_energy",
            "full_available_capacity",
            "rated_nominal_capacity",
            "avg_temperature",
            "min_temperature",
            "dynamic_charge_power_limit",
            "dynamic_discharge_power_limit",
            "max_continuous_charge_limit",
            "max_continuous_discharge_limit",
            "peak_10s_discharge_limit",
            "fault_registers",
        )
        msgs = dict(
            build_discovery_messages(
                bat, base_topic="solaredge_rs485", exclude_metrics=excluded
            )
        )
        self.assertEqual(
            set(msgs.keys()),
            {
                "homeassistant/sensor/lg_resu10h_primary/soe_percent/config",
                "homeassistant/sensor/lg_resu10h_primary/active_power/config",
                "homeassistant/sensor/lg_resu10h_primary/soh_percent/config",
                "homeassistant/sensor/lg_resu10h_primary/max_temperature/config",
                "homeassistant/binary_sensor/lg_resu10h_primary/fault_active/config",
            },
        )

        removed = set(build_removed_discovery_topics(bat, exclude_metrics=excluded))
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/dc_bus_voltage/config", removed)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/fault_registers/config", removed)
        # Legacy sensor topic for fault_active is always cleared
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/fault_active/config", removed)
        # Remaining enabled topics must not be in removed
        self.assertTrue(removed.isdisjoint(msgs.keys()))

        # State payload filtering
        st = BatteryState(pack_id="primary", slave_id=15)
        regs_201 = [0] * 29
        regs_201[0] = 3  # Charging
        regs_201[2] = 1000  # active_power
        regs_201[3] = 9800  # rated
        regs_201[4] = 8800  # full
        regs_201[5] = 4400  # remaining
        regs_201[16] = 215  # max_temperature -> 21.5
        st.update(201, regs_201)
        st.update(2001, [0] * 10)

        full_payload = st.to_payload()
        self.assertIn("dc_bus_voltage", full_payload)
        self.assertIn("fault_registers", full_payload)

        filtered = st.to_payload(exclude_metrics=excluded)
        for key in excluded:
            self.assertNotIn(key, filtered)
        self.assertEqual(filtered["soe_percent"], 50.0)
        self.assertEqual(filtered["active_power"], 1000)
        self.assertEqual(filtered["max_temperature"], 21.5)
        self.assertIs(filtered["fault_active"], False)

    def test_load_exclude_metrics_from_yaml_and_fallback_parser(self) -> None:
        yaml_text = (
            "exclude_metrics:\n"
            "  - dc_bus_voltage\n"
            "  - fault_registers\n"
            "batteries:\n"
            '  - pack_id: "primary"\n'
            "    slave_id: 15\n"
        )
        parsed = _parse_simple_yaml(yaml_text)
        self.assertEqual(parsed["exclude_metrics"], ["dc_bus_voltage", "fault_registers"])

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.yaml"
            cfg_path.write_text(yaml_text, encoding="utf-8")
            saved = os.environ.pop("EXCLUDE_METRICS", None)
            try:
                cfg = load_config(config_path=cfg_path)
                self.assertEqual(cfg.exclude_metrics, ("dc_bus_voltage", "fault_registers"))

                os.environ["EXCLUDE_METRICS"] = "state, min_temperature"
                cfg_env = load_config(config_path=cfg_path)
                self.assertEqual(cfg_env.exclude_metrics, ("state", "min_temperature"))
            finally:
                if saved is None:
                    os.environ.pop("EXCLUDE_METRICS", None)
                else:
                    os.environ["EXCLUDE_METRICS"] = saved


if __name__ == "__main__":
    unittest.main()
