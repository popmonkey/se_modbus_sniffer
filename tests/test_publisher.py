"""Unit tests for Home Assistant MQTT Discovery, throttling, and config loading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from se_modbus.config import BatteryConfig, _parse_simple_yaml, load_config
from se_modbus.decoder import BatteryState
from se_modbus.mqtt_publisher import (
    ALL_BI_METRIC_KEYS,
    ALL_KNOWN_METRIC_KEYS,
    ALL_METER_METRIC_KEYS,
    ALL_METRIC_KEYS,
    SENSOR_DEFINITIONS,
    HEALTH_EXPIRE_AFTER_SEC,
    build_bi_discovery_messages,
    build_discovery_messages,
    build_health_discovery_message,
    build_meter_discovery_messages,
    build_removed_bi_discovery_topics,
    build_removed_discovery_topics,
    build_removed_meter_discovery_topics,
    should_publish,
    should_publish_health,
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

    def test_metric_key_sets_are_disjoint(self) -> None:
        self.assertTrue(ALL_METRIC_KEYS.isdisjoint(ALL_METER_METRIC_KEYS))
        self.assertTrue(ALL_METRIC_KEYS.isdisjoint(ALL_BI_METRIC_KEYS))
        self.assertTrue(ALL_METER_METRIC_KEYS.isdisjoint(ALL_BI_METRIC_KEYS))
        self.assertEqual(
            ALL_KNOWN_METRIC_KEYS,
            ALL_METRIC_KEYS | ALL_METER_METRIC_KEYS | ALL_BI_METRIC_KEYS,
        )

    def test_exclude_any_metric_globally_and_per_device(self) -> None:
        yaml_text = """
waveshare:
  host: 192.168.1.50
  port: 4196
exclude_metrics:
  - rated_nominal_capacity
  - reactive_power
  - status_flags
batteries:
  - pack_id: primary
    slave_id: 15
    name: Primary Battery
    exclude_metrics:
      - dc_bus_voltage
  - pack_id: secondary
    slave_id: 14
    name: Secondary Battery
meters:
  - meter_id: production
    slave_id: 1
    name: Production Meter
    exclude_metrics:
      - energy_imported
  - meter_id: grid
    slave_id: 2
    name: Grid Meter
    invert_direction: true
backup_interface:
  bi_id: primary
  slave_id: 96
  name: Backup Interface
  exclude_metrics:
    - temperature
"""
        parsed = _parse_simple_yaml(yaml_text)
        self.assertEqual(
            parsed["exclude_metrics"],
            ["rated_nominal_capacity", "reactive_power", "status_flags"],
        )
        self.assertEqual(parsed["batteries"][0]["exclude_metrics"], ["dc_bus_voltage"])
        self.assertEqual(parsed["meters"][0]["exclude_metrics"], ["energy_imported"])
        self.assertEqual(parsed["backup_interface"]["exclude_metrics"], ["temperature"])

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.yaml"
            cfg_path.write_text(yaml_text, encoding="utf-8")
            saved = os.environ.pop("EXCLUDE_METRICS", None)
            try:
                cfg = load_config(config_path=cfg_path)
            finally:
                if saved is not None:
                    os.environ["EXCLUDE_METRICS"] = saved

        # Batteries: global + per-battery
        bat_primary = cfg.batteries[15]
        bat_secondary = cfg.batteries[14]
        self.assertIn("rated_nominal_capacity", cfg.excluded_metrics_for(bat_primary))
        self.assertIn("dc_bus_voltage", cfg.excluded_metrics_for(bat_primary))
        self.assertIn("rated_nominal_capacity", cfg.excluded_metrics_for(bat_secondary))
        self.assertNotIn("dc_bus_voltage", cfg.excluded_metrics_for(bat_secondary))

        primary_topics = dict(
            build_discovery_messages(
                bat_primary,
                base_topic="solaredge_rs485",
                exclude_metrics=cfg.excluded_metrics_for(bat_primary),
            )
        )
        self.assertNotIn(
            "homeassistant/sensor/lg_resu10h_primary/rated_nominal_capacity/config",
            primary_topics,
        )
        self.assertNotIn(
            "homeassistant/sensor/lg_resu10h_primary/dc_bus_voltage/config",
            primary_topics,
        )
        secondary_topics = dict(
            build_discovery_messages(
                bat_secondary,
                base_topic="solaredge_rs485",
                exclude_metrics=cfg.excluded_metrics_for(bat_secondary),
            )
        )
        self.assertIn(
            "homeassistant/sensor/lg_resu10h_secondary/dc_bus_voltage/config",
            secondary_topics,
        )

        # Meters: global + per-meter
        prod_meter = cfg.meters[1]
        grid_meter = cfg.meters[2]
        prod_excl = cfg.excluded_metrics_for(prod_meter)
        grid_excl = cfg.excluded_metrics_for(grid_meter)
        self.assertTrue({"reactive_power", "energy_imported"} <= prod_excl)
        self.assertIn("reactive_power", grid_excl)
        self.assertNotIn("energy_imported", grid_excl)

        prod_topics = dict(
            build_meter_discovery_messages(
                prod_meter, base_topic="solaredge_rs485", exclude_metrics=prod_excl
            )
        )
        self.assertNotIn(
            "homeassistant/sensor/wattnode_production/reactive_power/config", prod_topics
        )
        self.assertNotIn(
            "homeassistant/sensor/wattnode_production/energy_imported/config", prod_topics
        )
        prod_removed = set(
            build_removed_meter_discovery_topics(prod_meter, exclude_metrics=prod_excl)
        )
        self.assertIn(
            "homeassistant/sensor/wattnode_production/reactive_power/config", prod_removed
        )
        self.assertIn(
            "homeassistant/sensor/wattnode_production/energy_imported/config", prod_removed
        )

        grid_topics = dict(
            build_meter_discovery_messages(
                grid_meter, base_topic="solaredge_rs485", exclude_metrics=grid_excl
            )
        )
        self.assertIn(
            "homeassistant/sensor/wattnode_grid/energy_imported/config", grid_topics
        )

        # Backup Interface: global + per-BI
        bi = cfg.backup_interfaces[96]
        bi_excl = cfg.excluded_metrics_for(bi)
        self.assertTrue({"status_flags", "temperature"} <= bi_excl)
        bi_topics = dict(
            build_bi_discovery_messages(bi, base_topic="solaredge_rs485", exclude_metrics=bi_excl)
        )
        self.assertNotIn(
            "homeassistant/sensor/solaredge_bi_primary/status_flags/config", bi_topics
        )
        self.assertNotIn(
            "homeassistant/sensor/solaredge_bi_primary/temperature/config", bi_topics
        )
        bi_removed = set(build_removed_bi_discovery_topics(bi, exclude_metrics=bi_excl))
        self.assertEqual(
            bi_removed,
            {
                "homeassistant/sensor/solaredge_bi_primary/status_flags/config",
                "homeassistant/sensor/solaredge_bi_primary/temperature/config",
            },
        )

    def test_health_discovery_and_heartbeat_throttling(self) -> None:
        topic, payload = build_health_discovery_message(base_topic="solaredge_rs485")
        self.assertEqual(topic, "homeassistant/sensor/solaredge_rs485_sniffer/status/config")
        self.assertEqual(payload["unique_id"], "solaredge_rs485_sniffer_status")
        self.assertEqual(payload["object_id"], "solaredge_rs485_sniffer_status")
        self.assertEqual(payload["state_topic"], "solaredge_rs485/health")
        self.assertEqual(payload["availability_topic"], "solaredge_rs485/status")
        self.assertEqual(payload["expire_after"], HEALTH_EXPIRE_AFTER_SEC)
        self.assertEqual(payload["value_template"], "{{ value_json.status }}")
        self.assertEqual(payload["entity_category"], "diagnostic")
        self.assertNotIn("force_update", payload)

        # First publish always allowed
        self.assertTrue(
            should_publish_health(None, None, 0.0, "online", "none", 60.0, 100.0)
        )
        # Same status within heartbeat interval -> throttled
        self.assertFalse(
            should_publish_health("online", "none", 100.0, "online", "none", 60.0, 130.0)
        )
        # Status change -> immediate
        self.assertTrue(
            should_publish_health("online", "none", 100.0, "stalled", "timeout", 60.0, 130.0)
        )
        # Error message change -> immediate
        self.assertTrue(
            should_publish_health("error", "conn refused", 100.0, "error", "reset", 60.0, 110.0)
        )
        # Heartbeat interval elapsed -> allowed
        self.assertTrue(
            should_publish_health("online", "none", 100.0, "online", "none", 60.0, 160.0)
        )


if __name__ == "__main__":
    unittest.main()
