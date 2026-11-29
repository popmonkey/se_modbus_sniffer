"""Unit tests for Home Assistant MQTT Discovery, throttling, and config loading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from se_modbus.config import BatteryConfig, load_config
from se_modbus.decoder import BatteryState
from se_modbus.mqtt_publisher import build_discovery_messages, should_publish


class TestMqttDiscoveryAndThrottling(unittest.TestCase):
    def test_discovery_messages_structure(self) -> None:
        bat = BatteryConfig(
            pack_id="primary",
            slave_id=15,
            name="LG Chem RESU10H Primary",
            serial_number="TEST_SERIAL_001",
        )
        msgs = dict(build_discovery_messages(bat, base_topic="solaredge_rs485"))

        self.assertIn("homeassistant/sensor/lg_resu10h_primary/dc_bus_voltage/config", msgs)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/soe_percent/config", msgs)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/fault_active/config", msgs)
        self.assertIn("homeassistant/sensor/lg_resu10h_primary/fault_registers/config", msgs)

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

    def test_load_config_from_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "WAVESHARE_HOST=10.0.0.50\n"
                "WAVESHARE_PORT=5000\n"
                "MQTT_HOST=10.0.0.10\n"
                "MQTT_BASE_TOPIC=custom_se\n"
                "PUBLISH_INTERVAL_SEC=15\n"
                'BATTERY_PRIMARY_SERIAL="SN-12345"\n',
                encoding="utf-8",
            )
            keys = [
                "WAVESHARE_HOST",
                "WAVESHARE_PORT",
                "MQTT_HOST",
                "MQTT_BASE_TOPIC",
                "PUBLISH_INTERVAL_SEC",
                "BATTERY_PRIMARY_SERIAL",
            ]
            saved = {k: os.environ.pop(k, None) for k in keys}
            try:
                cfg = load_config(env_file=env_path)
                self.assertEqual(cfg.waveshare_host, "10.0.0.50")
                self.assertEqual(cfg.waveshare_port, 5000)
                self.assertEqual(cfg.mqtt_host, "10.0.0.10")
                self.assertEqual(cfg.mqtt_base_topic, "custom_se")
                self.assertEqual(cfg.publish_interval_sec, 15.0)
                self.assertEqual(cfg.batteries[15].serial_number, "SN-12345")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
