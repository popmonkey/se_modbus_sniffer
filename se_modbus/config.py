"""Configuration loader from config.yaml with environment variable overrides."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Union


@dataclass(frozen=True)
class BatteryConfig:
    """Configuration for a single LG Chem RESU10H battery pack."""

    pack_id: str  # e.g. "primary" or "secondary"
    slave_id: int  # Modbus slave address (e.g. 15 or 14)
    name: str  # Display name in Home Assistant
    serial_number: str = ""
    location: str = ""
    exclude_metrics: Tuple[str, ...] = ()


@dataclass(frozen=True)
class MeterConfig:
    """Configuration for a single WattNode Modbus meter."""

    meter_id: str  # e.g. "production" or "grid"
    slave_id: int  # Modbus slave address (e.g. 1 or 2)
    name: str  # Display name in Home Assistant
    location: str = ""
    invert_direction: bool = False  # True for Grid E+I meter (matches SolarEdge sign convention)
    exclude_metrics: Tuple[str, ...] = ()


@dataclass(frozen=True)
class BackupInterfaceConfig:
    """Configuration for a SolarEdge Backup Interface (BI-NUSGN-01) over FC 23."""

    bi_id: str  # e.g. "primary"
    slave_id: int  # Modbus slave address (default 96 / 0x60)
    name: str  # Display name in Home Assistant
    serial_number: str = ""
    location: str = ""
    exclude_metrics: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    """Runtime configuration for the sniffer daemon."""

    waveshare_host: str
    waveshare_port: int
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_password: str
    mqtt_base_topic: str
    publish_interval_sec: float
    tcp_timeout_sec: float
    batteries: Dict[int, BatteryConfig]  # keyed by Modbus slave_id
    exclude_metrics: Tuple[str, ...] = ()  # empty = publish all metrics (any device type)
    meters: Dict[int, MeterConfig] = field(default_factory=dict)  # keyed by Modbus slave_id
    meter_publish_interval_sec: Optional[float] = None  # None = use publish_interval_sec
    backup_interfaces: Dict[int, BackupInterfaceConfig] = field(default_factory=dict)

    def excluded_metrics_for(
        self,
        device: Optional[Union[BatteryConfig, MeterConfig, BackupInterfaceConfig]] = None,
    ) -> FrozenSet[str]:
        """Effective excluded metrics for a device (global + per-device)."""
        if device is None or not device.exclude_metrics:
            return frozenset(self.exclude_metrics)
        return frozenset(self.exclude_metrics) | frozenset(device.exclude_metrics)


DEFAULT_BATTERIES: List[Dict[str, Any]] = [
    {
        "pack_id": "primary",
        "slave_id": 15,
        "name": "LG Chem RESU10H Primary",
        "serial_number": "",
        "location": "",
    },
    {
        "pack_id": "secondary",
        "slave_id": 14,
        "name": "LG Chem RESU10H Secondary",
        "serial_number": "",
        "location": "",
    },
]


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val or val in ("null", "~"):
        return None
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    # Strip inline comments on unquoted values
    if " #" in val:
        val = val.split(" #", 1)[0].strip()
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(val, 0)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        return val


def _parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Minimal fallback parser for flat/nested mappings and lists of mappings."""
    root: Dict[str, Any] = {}
    current_key: Optional[str] = None
    current_item: Optional[Dict[str, Any]] = None
    nested_list_owner: Optional[Dict[str, Any]] = None
    nested_list_key: Optional[str] = None
    nested_list_indent: int = 0

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0:
            current_item = None
            nested_list_owner = None
            nested_list_key = None
            key, _, rest = stripped.partition(":")
            key = key.strip()
            rest = rest.strip()
            if rest and not rest.startswith("#"):
                root[key] = _parse_scalar(rest)
                current_key = None
            else:
                current_key = key
            continue

        if current_key is None:
            continue

        if stripped.startswith("- "):
            if (
                nested_list_owner is not None
                and nested_list_key is not None
                and indent >= nested_list_indent
            ):
                nested_list_owner[nested_list_key].append(_parse_scalar(stripped[2:].strip()))
                continue

            nested_list_owner = None
            nested_list_key = None
            if current_key not in root:
                root[current_key] = []
            entry_text = stripped[2:].strip()
            if ":" in entry_text:
                item: Dict[str, Any] = {}
                k, _, v = entry_text.partition(":")
                item[k.strip()] = _parse_scalar(v)
                root[current_key].append(item)
                current_item = item
            else:
                root[current_key].append(_parse_scalar(entry_text))
                current_item = None
        elif ":" in stripped:
            nested_list_owner = None
            nested_list_key = None
            k, _, v = stripped.partition(":")
            k = k.strip()
            v_stripped = v.strip()
            if current_item is not None and isinstance(root.get(current_key), list):
                target = current_item
            else:
                if current_key not in root or not isinstance(root[current_key], dict):
                    root[current_key] = {}
                target = root[current_key]

            if not v_stripped or v_stripped.startswith("#"):
                target[k] = []
                nested_list_owner = target
                nested_list_key = k
                nested_list_indent = indent
            else:
                target[k] = _parse_scalar(v)

    return root


def _load_yaml_file(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-untyped]

        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except ImportError:
        return _parse_simple_yaml(text)


def _parse_metric_list(raw: Any) -> Tuple[str, ...]:
    """Parse a YAML list/tuple or comma-separated string of metric keys."""
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(m).strip() for m in raw if str(m).strip())
    if isinstance(raw, str):
        return tuple(m.strip() for m in raw.split(",") if m.strip())
    return ()


def _env_str(name: str, default: str) -> str:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw, 0)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return float(raw)


def _resolve_config_path(config_path: Optional[Path]) -> Optional[Path]:
    if config_path is not None:
        return config_path

    env_path = os.environ.get("SNIFFER_CONFIG", "").strip()
    if env_path:
        return Path(env_path)

    repo_root = Path(__file__).resolve().parent.parent
    for candidate in (
        Path.cwd() / "config.yaml",
        Path.cwd() / "config.yml",
        repo_root / "config.yaml",
        repo_root / "config.yml",
    ):
        if candidate.is_file():
            return candidate

    return None


def load_config(config_path: Optional[Path] = None) -> Config:
    """Load configuration from config.yaml, allowing env vars to override."""
    data: Dict[str, Any] = {}
    resolved = _resolve_config_path(config_path)
    if resolved is not None:
        if not resolved.is_file():
            raise FileNotFoundError(f"Configuration file not found: {resolved}")
        data = _load_yaml_file(resolved)

    ws_cfg = data.get("waveshare") or {}
    mqtt_cfg = data.get("mqtt") or {}
    raw_batteries = data.get("batteries", DEFAULT_BATTERIES)
    raw_meters = data.get("meters") or []
    raw_bis = data.get("backup_interfaces")
    if raw_bis is None and isinstance(data.get("backup_interface"), dict):
        raw_bis = [data["backup_interface"]]
    raw_bis = raw_bis or []

    batteries: Dict[int, BatteryConfig] = {}
    for entry in raw_batteries:
        slave_id = int(entry["slave_id"])
        if slave_id <= 0:
            continue
        batteries[slave_id] = BatteryConfig(
            pack_id=str(entry["pack_id"]).strip(),
            slave_id=slave_id,
            name=str(entry.get("name") or f"LG Chem RESU10H ({slave_id})").strip(),
            serial_number=str(entry.get("serial_number") or "").strip(),
            location=str(entry.get("location") or "").strip(),
            exclude_metrics=_parse_metric_list(entry.get("exclude_metrics")),
        )

    meters: Dict[int, MeterConfig] = {}
    for entry in raw_meters:
        slave_id = int(entry["slave_id"])
        if slave_id <= 0:
            continue
        meters[slave_id] = MeterConfig(
            meter_id=str(entry["meter_id"]).strip(),
            slave_id=slave_id,
            name=str(entry.get("name") or f"WattNode Meter ({slave_id})").strip(),
            location=str(entry.get("location") or "").strip(),
            invert_direction=bool(entry.get("invert_direction", False)),
            exclude_metrics=_parse_metric_list(entry.get("exclude_metrics")),
        )

    backup_interfaces: Dict[int, BackupInterfaceConfig] = {}
    for entry in raw_bis:
        slave_id = int(entry.get("slave_id", 96))
        if slave_id <= 0:
            continue
        backup_interfaces[slave_id] = BackupInterfaceConfig(
            bi_id=str(entry.get("bi_id") or "primary").strip(),
            slave_id=slave_id,
            name=str(entry.get("name") or "SolarEdge Backup Interface").strip(),
            serial_number=str(entry.get("serial_number") or "").strip(),
            location=str(entry.get("location") or "").strip(),
            exclude_metrics=_parse_metric_list(entry.get("exclude_metrics")),
        )

    mqtt_password = os.environ.get("MQTT_PASSWORD")
    if mqtt_password is None:
        mqtt_password = str(mqtt_cfg.get("password") or "")

    env_exclude = os.environ.get("EXCLUDE_METRICS")
    if env_exclude is not None:
        exclude_metrics = _parse_metric_list(env_exclude)
    else:
        exclude_metrics = _parse_metric_list(data.get("exclude_metrics"))

    publish_interval_sec = _env_float(
        "PUBLISH_INTERVAL_SEC", float(data.get("publish_interval_sec", 10.0))
    )
    raw_meter_interval = os.environ.get("METER_PUBLISH_INTERVAL_SEC", "").strip()
    if raw_meter_interval:
        meter_publish_interval_sec: Optional[float] = float(raw_meter_interval)
    elif data.get("meter_publish_interval_sec") is not None:
        meter_publish_interval_sec = float(data["meter_publish_interval_sec"])
    else:
        meter_publish_interval_sec = None

    return Config(
        waveshare_host=_env_str("WAVESHARE_HOST", str(ws_cfg.get("host") or "127.0.0.1")),
        waveshare_port=_env_int("WAVESHARE_PORT", int(ws_cfg.get("port", 4196))),
        tcp_timeout_sec=_env_float("TCP_TIMEOUT_SEC", float(ws_cfg.get("timeout_sec", 15.0))),
        mqtt_host=_env_str("MQTT_HOST", str(mqtt_cfg.get("host") or "127.0.0.1")),
        mqtt_port=_env_int("MQTT_PORT", int(mqtt_cfg.get("port", 1883))),
        mqtt_user=_env_str("MQTT_USER", str(mqtt_cfg.get("user") or "")),
        mqtt_password=mqtt_password,
        mqtt_base_topic=_env_str(
            "MQTT_BASE_TOPIC", str(mqtt_cfg.get("base_topic") or "solaredge_rs485")
        ).strip("/"),
        publish_interval_sec=publish_interval_sec,
        batteries=batteries,
        exclude_metrics=exclude_metrics,
        meters=meters,
        meter_publish_interval_sec=meter_publish_interval_sec,
        backup_interfaces=backup_interfaces,
    )
