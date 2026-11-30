"""Home Assistant MQTT Discovery and throttled telemetry publisher (paho-mqtt v2)."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Collection, Dict, FrozenSet, List, Optional, Tuple

from se_modbus.bi_decoder import BackupInterfaceState
from se_modbus.config import BackupInterfaceConfig, BatteryConfig, Config, MeterConfig
from se_modbus.decoder import BatteryState
from se_modbus.meter_decoder import MeterState

logger = logging.getLogger(__name__)

# Sensor metadata for Home Assistant MQTT Discovery.
# Each entry is (metric_key, display_name, extra_discovery_fields).
SENSOR_DEFINITIONS: List[Tuple[str, str, Dict[str, Any]]] = [
    ("state", "State", {"icon": "mdi:battery-sync"}),
    (
        "dc_bus_voltage",
        "DC Bus Voltage",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "active_power",
        "Active Power",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
        },
    ),
    (
        "rated_nominal_capacity",
        "Rated Nominal Capacity",
        {
            "device_class": "energy_storage",
            "state_class": "measurement",
            "unit_of_measurement": "Wh",
            "entity_category": "diagnostic",
        },
    ),
    (
        "full_available_capacity",
        "Full Available Capacity",
        {
            "device_class": "energy_storage",
            "state_class": "measurement",
            "unit_of_measurement": "Wh",
        },
    ),
    (
        "remaining_energy",
        "Remaining Energy",
        {
            "device_class": "energy_storage",
            "state_class": "measurement",
            "unit_of_measurement": "Wh",
        },
    ),
    (
        "dc_bus_current",
        "DC Bus Current",
        {
            "device_class": "current",
            "state_class": "measurement",
            "unit_of_measurement": "A",
            "suggested_display_precision": 1,
        },
    ),
    (
        "max_continuous_charge_limit",
        "Max Continuous Charge Limit",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "entity_category": "diagnostic",
        },
    ),
    (
        "max_continuous_discharge_limit",
        "Max Continuous Discharge Limit",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "entity_category": "diagnostic",
        },
    ),
    (
        "dynamic_charge_power_limit",
        "Dynamic Charge Power Limit",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
        },
    ),
    (
        "dynamic_discharge_power_limit",
        "Dynamic Discharge Power Limit",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
        },
    ),
    (
        "max_temperature",
        "Max Temperature",
        {
            "device_class": "temperature",
            "state_class": "measurement",
            "unit_of_measurement": "°C",
            "suggested_display_precision": 1,
        },
    ),
    (
        "min_temperature",
        "Min Temperature",
        {
            "device_class": "temperature",
            "state_class": "measurement",
            "unit_of_measurement": "°C",
            "suggested_display_precision": 1,
        },
    ),
    (
        "avg_temperature",
        "Average Temperature",
        {
            "device_class": "temperature",
            "state_class": "measurement",
            "unit_of_measurement": "°C",
            "suggested_display_precision": 1,
        },
    ),
    (
        "peak_10s_discharge_limit",
        "Peak 10s Discharge Limit",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "entity_category": "diagnostic",
        },
    ),
    (
        "soe_percent",
        "State of Energy",
        {
            "device_class": "battery",
            "state_class": "measurement",
            "unit_of_measurement": "%",
            "suggested_display_precision": 1,
        },
    ),
    (
        "soh_percent",
        "State of Health",
        {
            "state_class": "measurement",
            "unit_of_measurement": "%",
            "icon": "mdi:battery-heart-variant",
            "suggested_display_precision": 1,
        },
    ),
    (
        "fault_active",
        "Fault Active",
        {
            "device_class": "problem",
            "entity_category": "diagnostic",
            "icon": "mdi:alert-circle-outline",
            "payload_on": "true",
            "payload_off": "false",
            "value_template": "{{ 'true' if value_json.fault_active else 'false' }}",
        },
    ),
    (
        "fault_registers",
        "Fault Registers",
        {
            "entity_category": "diagnostic",
            "icon": "mdi:code-tags",
        },
    ),
]

BINARY_SENSOR_KEYS: FrozenSet[str] = frozenset({"fault_active"})
ALL_METRIC_KEYS: FrozenSet[str] = frozenset(key for key, _, _ in SENSOR_DEFINITIONS)

METER_SENSOR_DEFINITIONS: List[Tuple[str, str, Dict[str, Any]]] = [
    (
        "power",
        "Active Power",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "suggested_display_precision": 1,
        },
    ),
    (
        "power_a",
        "Power Phase A",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "suggested_display_precision": 1,
        },
    ),
    (
        "power_b",
        "Power Phase B",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "suggested_display_precision": 1,
        },
    ),
    (
        "power_c",
        "Power Phase C",
        {
            "device_class": "power",
            "state_class": "measurement",
            "unit_of_measurement": "W",
            "suggested_display_precision": 1,
        },
    ),
    (
        "voltage_a",
        "Voltage Phase A",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "voltage_b",
        "Voltage Phase B",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "voltage_c",
        "Voltage Phase C",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "current_a",
        "Current Phase A",
        {
            "device_class": "current",
            "state_class": "measurement",
            "unit_of_measurement": "A",
            "suggested_display_precision": 2,
        },
    ),
    (
        "current_b",
        "Current Phase B",
        {
            "device_class": "current",
            "state_class": "measurement",
            "unit_of_measurement": "A",
            "suggested_display_precision": 2,
        },
    ),
    (
        "current_c",
        "Current Phase C",
        {
            "device_class": "current",
            "state_class": "measurement",
            "unit_of_measurement": "A",
            "suggested_display_precision": 2,
        },
    ),
    (
        "frequency",
        "Frequency",
        {
            "device_class": "frequency",
            "state_class": "measurement",
            "unit_of_measurement": "Hz",
            "suggested_display_precision": 2,
        },
    ),
    (
        "power_factor",
        "Power Factor",
        {
            "device_class": "power_factor",
            "state_class": "measurement",
            "suggested_display_precision": 3,
        },
    ),
    (
        "reactive_power",
        "Reactive Power",
        {
            "device_class": "reactive_power",
            "state_class": "measurement",
            "unit_of_measurement": "var",
            "suggested_display_precision": 1,
        },
    ),
    (
        "apparent_power",
        "Apparent Power",
        {
            "device_class": "apparent_power",
            "state_class": "measurement",
            "unit_of_measurement": "VA",
            "suggested_display_precision": 1,
        },
    ),
    (
        "energy_net",
        "Net Energy",
        {
            "device_class": "energy",
            "state_class": "total",
            "unit_of_measurement": "kWh",
            "suggested_display_precision": 3,
        },
    ),
    (
        "energy_exported",
        "Energy Exported",
        {
            "device_class": "energy",
            "state_class": "total_increasing",
            "unit_of_measurement": "kWh",
            "suggested_display_precision": 3,
        },
    ),
    (
        "energy_imported",
        "Energy Imported",
        {
            "device_class": "energy",
            "state_class": "total_increasing",
            "unit_of_measurement": "kWh",
            "suggested_display_precision": 3,
        },
    ),
]

ALL_METER_METRIC_KEYS: FrozenSet[str] = frozenset(
    key for key, _, _ in METER_SENSOR_DEFINITIONS
)

BI_SENSOR_DEFINITIONS: List[Tuple[str, str, Dict[str, Any]]] = [
    (
        "status_code",
        "Status Code",
        {
            "entity_category": "diagnostic",
            "icon": "mdi:state-machine",
        },
    ),
    (
        "status_flags",
        "Status Flags",
        {
            "entity_category": "diagnostic",
            "icon": "mdi:code-tags",
        },
    ),
    (
        "grid_voltage_ll",
        "Grid Voltage L1-L2",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "load_voltage_ll",
        "Backup Load Voltage L1-L2",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "load_voltage_l1",
        "Backup Load Voltage L1",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "load_voltage_l2",
        "Backup Load Voltage L2",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "suggested_display_precision": 1,
        },
    ),
    (
        "grid_frequency",
        "Grid Frequency",
        {
            "device_class": "frequency",
            "state_class": "measurement",
            "unit_of_measurement": "Hz",
            "suggested_display_precision": 2,
        },
    ),
    (
        "error_code",
        "Error Code",
        {
            "entity_category": "diagnostic",
            "icon": "mdi:alert-circle-outline",
        },
    ),
    (
        "temperature",
        "Temperature",
        {
            "device_class": "temperature",
            "state_class": "measurement",
            "unit_of_measurement": "°C",
            "suggested_display_precision": 1,
        },
    ),
]

ALL_BI_METRIC_KEYS: FrozenSet[str] = frozenset(key for key, _, _ in BI_SENSOR_DEFINITIONS)
ALL_KNOWN_METRIC_KEYS: FrozenSet[str] = (
    ALL_METRIC_KEYS | ALL_METER_METRIC_KEYS | ALL_BI_METRIC_KEYS
)


def _ha_component(key: str) -> str:
    return "binary_sensor" if key in BINARY_SENSOR_KEYS else "sensor"


def build_discovery_messages(
    battery: BatteryConfig,
    base_topic: str,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Build Home Assistant MQTT Discovery (topic, payload_dict) pairs for one battery."""
    device_id = f"lg_resu10h_{battery.pack_id}"
    state_topic = f"{base_topic}/battery_{battery.pack_id}/state"
    availability_topic = f"{base_topic}/status"
    excluded = set(exclude_metrics) if exclude_metrics else set()

    device: Dict[str, Any] = {
        "identifiers": [device_id],
        "name": battery.name,
        "manufacturer": "LG Chem",
        "model": "RESU10H",
    }
    if battery.serial_number:
        device["serial_number"] = battery.serial_number

    messages: List[Tuple[str, Dict[str, Any]]] = []
    for key, display_name, extra in SENSOR_DEFINITIONS:
        if key in excluded:
            continue
        component = _ha_component(key)
        topic = f"homeassistant/{component}/{device_id}/{key}/config"
        payload: Dict[str, Any] = {
            "name": display_name,
            "unique_id": f"{device_id}_{key}",
            "object_id": f"{device_id}_{key}",
            "state_topic": state_topic,
            "value_template": f"{{{{ value_json.{key} }}}}",
            "availability_topic": availability_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        payload.update(extra)
        messages.append((topic, payload))

    return messages


def build_removed_discovery_topics(
    battery: BatteryConfig,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[str]:
    """Return discovery topics to clear (empty retained payload) for excluded/migrated entities."""
    device_id = f"lg_resu10h_{battery.pack_id}"
    excluded = set(exclude_metrics) if exclude_metrics else set()
    topics: List[str] = []

    # Legacy topic from before fault_active became a binary_sensor
    topics.append(f"homeassistant/sensor/{device_id}/fault_active/config")

    if excluded:
        for key, _, _ in SENSOR_DEFINITIONS:
            if key in excluded:
                component = _ha_component(key)
                topics.append(f"homeassistant/{component}/{device_id}/{key}/config")

    return topics


def build_meter_discovery_messages(
    meter: MeterConfig,
    base_topic: str,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Build Home Assistant MQTT Discovery (topic, payload_dict) pairs for one WattNode meter."""
    device_id = f"wattnode_{meter.meter_id}"
    state_topic = f"{base_topic}/meter_{meter.meter_id}/state"
    availability_topic = f"{base_topic}/status"
    excluded = set(exclude_metrics) if exclude_metrics else set()

    device: Dict[str, Any] = {
        "identifiers": [device_id],
        "name": meter.name,
        "manufacturer": "Continental Control Systems",
        "model": "WattNode Modbus",
    }

    messages: List[Tuple[str, Dict[str, Any]]] = []
    for key, display_name, extra in METER_SENSOR_DEFINITIONS:
        if key in excluded:
            continue
        topic = f"homeassistant/sensor/{device_id}/{key}/config"
        payload: Dict[str, Any] = {
            "name": display_name,
            "unique_id": f"{device_id}_{key}",
            "object_id": f"{device_id}_{key}",
            "state_topic": state_topic,
            "value_template": f"{{{{ value_json.{key} }}}}",
            "availability_topic": availability_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        payload.update(extra)
        messages.append((topic, payload))

    return messages


def build_removed_meter_discovery_topics(
    meter: MeterConfig,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[str]:
    """Return meter discovery topics to clear (empty retained payload) for excluded/migrated entities."""
    device_id = f"wattnode_{meter.meter_id}"
    excluded = set(exclude_metrics) if exclude_metrics else set()
    topics: List[str] = [
        # Legacy topics from before energy_pos/energy_neg/energy_sum were renamed
        f"homeassistant/sensor/{device_id}/energy_pos/config",
        f"homeassistant/sensor/{device_id}/energy_neg/config",
        f"homeassistant/sensor/{device_id}/energy_sum/config",
    ]
    if excluded:
        for key, _, _ in METER_SENSOR_DEFINITIONS:
            if key in excluded:
                topics.append(f"homeassistant/sensor/{device_id}/{key}/config")
    return topics


def build_bi_discovery_messages(
    bi: BackupInterfaceConfig,
    base_topic: str,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Build Home Assistant MQTT Discovery (topic, payload_dict) pairs for a Backup Interface."""
    device_id = f"solaredge_bi_{bi.bi_id}"
    state_topic = f"{base_topic}/bi_{bi.bi_id}/state"
    availability_topic = f"{base_topic}/status"
    excluded = set(exclude_metrics) if exclude_metrics else set()

    device: Dict[str, Any] = {
        "identifiers": [device_id],
        "name": bi.name,
        "manufacturer": "SolarEdge",
        "model": "BI-NUSGN-01",
    }
    if bi.serial_number:
        device["serial_number"] = bi.serial_number

    messages: List[Tuple[str, Dict[str, Any]]] = []
    for key, display_name, extra in BI_SENSOR_DEFINITIONS:
        if key in excluded:
            continue
        topic = f"homeassistant/sensor/{device_id}/{key}/config"
        payload: Dict[str, Any] = {
            "name": display_name,
            "unique_id": f"{device_id}_{key}",
            "object_id": f"{device_id}_{key}",
            "state_topic": state_topic,
            "value_template": f"{{{{ value_json.{key} }}}}",
            "availability_topic": availability_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        payload.update(extra)
        messages.append((topic, payload))

    return messages


def build_removed_bi_discovery_topics(
    bi: BackupInterfaceConfig,
    exclude_metrics: Optional[Collection[str]] = None,
) -> List[str]:
    """Return Backup Interface discovery topics to clear for excluded entities."""
    device_id = f"solaredge_bi_{bi.bi_id}"
    excluded = set(exclude_metrics) if exclude_metrics else set()
    if not excluded:
        return []
    return [
        f"homeassistant/sensor/{device_id}/{key}/config"
        for key, _, _ in BI_SENSOR_DEFINITIONS
        if key in excluded
    ]


HEALTH_HEARTBEAT_INTERVAL_SEC = 60.0
HEALTH_EXPIRE_AFTER_SEC = 180


def build_health_discovery_message(
    base_topic: str,
    expire_after: int = HEALTH_EXPIRE_AFTER_SEC,
) -> Tuple[str, Dict[str, Any]]:
    """Build Home Assistant MQTT Discovery (topic, payload_dict) for sniffer health."""
    device_id = "solaredge_rs485_sniffer"
    state_topic = f"{base_topic}/health"
    availability_topic = f"{base_topic}/status"
    topic = f"homeassistant/sensor/{device_id}/status/config"
    payload: Dict[str, Any] = {
        "name": "Status",
        "unique_id": f"{device_id}_status",
        "object_id": f"{device_id}_status",
        "state_topic": state_topic,
        "value_template": "{{ value_json.status }}",
        "json_attributes_topic": state_topic,
        "json_attributes_template": "{{ {'last_error': value_json.last_error} | tojson }}",
        "availability_topic": availability_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "expire_after": expire_after,
        "entity_category": "diagnostic",
        "icon": "mdi:heart-pulse",
        "device": {
            "identifiers": [device_id],
            "name": "SolarEdge RS485 Sniffer",
            "manufacturer": "Custom",
            "model": "RS485 Passive Modbus Sniffer",
        },
    }
    return topic, payload


def should_publish_health(
    last_status: Optional[str],
    last_error: Optional[str],
    last_ts: float,
    status: str,
    last_error_msg: str,
    interval_sec: float,
    now: float,
) -> bool:
    """Return True if sniffer health should be published (on change or heartbeat)."""
    if last_ts == 0.0 or status != last_status or last_error_msg != last_error:
        return True
    return (now - last_ts) >= interval_sec


def should_publish_bi(
    state: BackupInterfaceState,
    urgent: bool,
    interval_sec: float,
    now: float,
) -> bool:
    """Return True if the Backup Interface state should be published now."""
    if not state.telemetry:
        return False
    if urgent or state.last_published_ts == 0.0:
        return True
    return (now - state.last_published_ts) >= interval_sec


def should_publish(
    state: BatteryState,
    urgent: bool,
    interval_sec: float,
    now: float,
) -> bool:
    """Return True if the battery state should be published now."""
    if not state.telemetry and not state.faults:
        return False
    if urgent or state.last_published_ts == 0.0:
        return True
    return (now - state.last_published_ts) >= interval_sec


def should_publish_meter(
    state: MeterState,
    interval_sec: float,
    now: float,
) -> bool:
    """Return True if the meter state has full blocks populated and interval elapsed."""
    if "energy_exported" not in state.telemetry or "energy_imported" not in state.telemetry:
        return False
    if state.last_published_ts == 0.0:
        return True
    return (now - state.last_published_ts) >= interval_sec


class MqttPublisher:
    """Manages MQTT connection, LWT, HA Discovery, and throttled state publishing."""

    def __init__(self, config: Config) -> None:
        import paho.mqtt.client as mqtt

        self._config = config
        self._availability_topic = f"{config.mqtt_base_topic}/status"
        self._health_topic = f"{config.mqtt_base_topic}/health"
        self._connected = False
        self._last_health_status: Optional[str] = None
        self._last_health_error: Optional[str] = None
        self._last_health_ts: float = 0.0

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"{config.mqtt_base_topic}_sniffer",
        )
        if config.mqtt_user:
            self._client.username_pw_set(config.mqtt_user, config.mqtt_password)

        self._client.will_set(
            self._availability_topic,
            payload="offline",
            qos=1,
            retain=True,
        )
        self._client.reconnect_delay_set(min_delay=1, max_delay=60)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect

    def start(self, stop_event: Any = None) -> None:
        """Connect to the MQTT broker with exponential backoff and start network loop."""
        backoff = 1.0
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            try:
                logger.info(
                    "Connecting to MQTT broker %s:%d",
                    self._config.mqtt_host,
                    self._config.mqtt_port,
                )
                self._client.connect(
                    self._config.mqtt_host,
                    self._config.mqtt_port,
                    keepalive=60,
                )
                self._client.loop_start()
                return
            except Exception as exc:
                logger.warning(
                    "MQTT initial connect failed (%s); retrying in %.0fs",
                    exc,
                    backoff,
                )
                if stop_event is not None:
                    stop_event.wait(backoff)
                else:
                    time.sleep(backoff)
                backoff = min(backoff * 2.0, 60.0)

    def stop(self) -> None:
        """Publish offline availability and cleanly disconnect from MQTT."""
        try:
            if self._connected:
                info = self._client.publish(
                    self._availability_topic,
                    payload="offline",
                    qos=1,
                    retain=True,
                )
                info.wait_for_publish(timeout=2.0)
        except Exception as exc:
            logger.debug("Error publishing offline status during shutdown: %s", exc)
        finally:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._client.loop_stop()
            self._connected = False

    def publish_health(
        self,
        status: str,
        last_error: str = "none",
        now: Optional[float] = None,
        force: bool = False,
    ) -> bool:
        """Publish sniffer health/heartbeat to {base_topic}/health without DB churn."""
        ts = time.monotonic() if now is None else now
        if not force and not should_publish_health(
            self._last_health_status,
            self._last_health_error,
            self._last_health_ts,
            status,
            last_error,
            HEALTH_HEARTBEAT_INTERVAL_SEC,
            ts,
        ):
            return False

        self._last_health_status = status
        self._last_health_error = last_error
        self._last_health_ts = ts

        if not self._connected:
            return False

        payload = {"status": status, "last_error": last_error}
        self._client.publish(
            self._health_topic,
            payload=json.dumps(payload, separators=(",", ":")),
            qos=0,
            retain=False,
        )
        return True

    def publish_state(
        self,
        battery: BatteryConfig,
        state: BatteryState,
        urgent: bool,
        now: Optional[float] = None,
    ) -> bool:
        """Publish battery JSON state if interval elapsed or urgent change occurred."""
        ts = time.monotonic() if now is None else now
        if not should_publish(state, urgent, self._config.publish_interval_sec, ts):
            return False

        payload_dict = state.to_payload(
            exclude_metrics=self._config.excluded_metrics_for(battery)
        )
        if not payload_dict:
            return False

        topic = f"{self._config.mqtt_base_topic}/battery_{battery.pack_id}/state"
        payload = json.dumps(payload_dict, separators=(",", ":"))

        if self._connected:
            result = self._client.publish(topic, payload=payload, qos=0, retain=False)
            if result.rc != 0:
                logger.warning("Failed to publish %s (rc=%s)", topic, result.rc)
                return False
            state.last_published_ts = ts
            logger.debug(
                "Published %s (%s): %s",
                topic,
                "urgent" if urgent else "periodic",
                payload,
            )
            return True

        logger.debug("Skipping publish to %s (MQTT disconnected)", topic)
        return False

    def publish_meter_state(
        self,
        meter: MeterConfig,
        state: MeterState,
        now: Optional[float] = None,
    ) -> bool:
        """Publish WattNode meter JSON state if ready and interval elapsed."""
        ts = time.monotonic() if now is None else now
        interval = (
            self._config.meter_publish_interval_sec
            if self._config.meter_publish_interval_sec is not None
            else self._config.publish_interval_sec
        )
        if not should_publish_meter(state, interval, ts):
            return False

        payload_dict = state.to_payload(
            exclude_metrics=self._config.excluded_metrics_for(meter)
        )
        if not payload_dict:
            return False

        topic = f"{self._config.mqtt_base_topic}/meter_{meter.meter_id}/state"
        payload = json.dumps(payload_dict, separators=(",", ":"))

        if self._connected:
            result = self._client.publish(topic, payload=payload, qos=0, retain=False)
            if result.rc != 0:
                logger.warning("Failed to publish %s (rc=%s)", topic, result.rc)
                return False
            state.last_published_ts = ts
            logger.debug("Published %s: %s", topic, payload)
            return True

        logger.debug("Skipping publish to %s (MQTT disconnected)", topic)
        return False

    def publish_bi_state(
        self,
        bi: BackupInterfaceConfig,
        state: BackupInterfaceState,
        urgent: bool,
        now: Optional[float] = None,
    ) -> bool:
        """Publish Backup Interface JSON state if interval elapsed or urgent change occurred."""
        ts = time.monotonic() if now is None else now
        if not should_publish_bi(state, urgent, self._config.publish_interval_sec, ts):
            return False

        payload_dict = state.to_payload(exclude_metrics=self._config.excluded_metrics_for(bi))
        if not payload_dict:
            return False

        topic = f"{self._config.mqtt_base_topic}/bi_{bi.bi_id}/state"
        payload = json.dumps(payload_dict, separators=(",", ":"))

        if self._connected:
            result = self._client.publish(topic, payload=payload, qos=0, retain=False)
            if result.rc != 0:
                logger.warning("Failed to publish %s (rc=%s)", topic, result.rc)
                return False
            state.last_published_ts = ts
            logger.debug(
                "Published %s (%s): %s",
                topic,
                "urgent" if urgent else "periodic",
                payload,
            )
            return True

        logger.debug("Skipping publish to %s (MQTT disconnected)", topic)
        return False

    def _publish_discovery(self) -> None:
        if self._config.exclude_metrics:
            unknown = sorted(set(self._config.exclude_metrics) - ALL_KNOWN_METRIC_KEYS)
            if unknown:
                logger.warning(
                    "Unknown metric(s) in exclude_metrics ignored: %s", ", ".join(unknown)
                )

        count = 0
        removed = 0
        for battery in self._config.batteries.values():
            if battery.exclude_metrics:
                unknown_dev = sorted(set(battery.exclude_metrics) - ALL_METRIC_KEYS)
                if unknown_dev:
                    logger.warning(
                        "Unknown metric(s) in battery '%s' exclude_metrics ignored: %s",
                        battery.pack_id,
                        ", ".join(unknown_dev),
                    )
            bat_excluded = self._config.excluded_metrics_for(battery)
            for topic, payload_dict in build_discovery_messages(
                battery,
                self._config.mqtt_base_topic,
                exclude_metrics=bat_excluded,
            ):
                self._client.publish(
                    topic,
                    payload=json.dumps(payload_dict, separators=(",", ":")),
                    qos=1,
                    retain=True,
                )
                count += 1
            for topic in build_removed_discovery_topics(
                battery,
                exclude_metrics=bat_excluded,
            ):
                self._client.publish(
                    topic,
                    payload="",
                    qos=1,
                    retain=True,
                )
                removed += 1
        for meter in self._config.meters.values():
            if meter.exclude_metrics:
                unknown_dev = sorted(set(meter.exclude_metrics) - ALL_METER_METRIC_KEYS)
                if unknown_dev:
                    logger.warning(
                        "Unknown metric(s) in meter '%s' exclude_metrics ignored: %s",
                        meter.meter_id,
                        ", ".join(unknown_dev),
                    )
            meter_excluded = self._config.excluded_metrics_for(meter)
            for topic, payload_dict in build_meter_discovery_messages(
                meter,
                self._config.mqtt_base_topic,
                exclude_metrics=meter_excluded,
            ):
                self._client.publish(
                    topic,
                    payload=json.dumps(payload_dict, separators=(",", ":")),
                    qos=1,
                    retain=True,
                )
                count += 1
            for topic in build_removed_meter_discovery_topics(
                meter,
                exclude_metrics=meter_excluded,
            ):
                self._client.publish(
                    topic,
                    payload="",
                    qos=1,
                    retain=True,
                )
                removed += 1
        for bi in self._config.backup_interfaces.values():
            if bi.exclude_metrics:
                unknown_dev = sorted(set(bi.exclude_metrics) - ALL_BI_METRIC_KEYS)
                if unknown_dev:
                    logger.warning(
                        "Unknown metric(s) in backup_interface '%s' exclude_metrics ignored: %s",
                        bi.bi_id,
                        ", ".join(unknown_dev),
                    )
            bi_excluded = self._config.excluded_metrics_for(bi)
            for topic, payload_dict in build_bi_discovery_messages(
                bi,
                self._config.mqtt_base_topic,
                exclude_metrics=bi_excluded,
            ):
                self._client.publish(
                    topic,
                    payload=json.dumps(payload_dict, separators=(",", ":")),
                    qos=1,
                    retain=True,
                )
                count += 1
            for topic in build_removed_bi_discovery_topics(
                bi,
                exclude_metrics=bi_excluded,
            ):
                self._client.publish(
                    topic,
                    payload="",
                    qos=1,
                    retain=True,
                )
                removed += 1
        health_topic, health_payload = build_health_discovery_message(
            self._config.mqtt_base_topic,
        )
        self._client.publish(
            health_topic,
            payload=json.dumps(health_payload, separators=(",", ":")),
            qos=1,
            retain=True,
        )
        count += 1
        logger.info(
            "Published %d Home Assistant MQTT Discovery configs (cleared %d)",
            count,
            removed,
        )

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        if getattr(reason_code, "is_failure", False) or reason_code != 0:
            logger.error("MQTT connection refused: %s", reason_code)
            return
        self._connected = True
        logger.info("Connected to MQTT broker")
        self._publish_discovery()
        client.publish(
            self._availability_topic,
            payload="online",
            qos=1,
            retain=True,
        )
        if self._last_health_status is not None:
            self.publish_health(
                self._last_health_status,
                self._last_health_error or "none",
                force=True,
            )

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        self._connected = False
        if getattr(reason_code, "is_failure", False) or reason_code != 0:
            logger.warning("Unexpected MQTT disconnect: %s (will auto-reconnect)", reason_code)
        else:
            logger.info("Disconnected from MQTT broker")
