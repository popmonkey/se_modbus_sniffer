"""Configuration loader from config.yaml with environment variable overrides."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class BatteryConfig:
    """Configuration for a single LG Chem RESU10H battery pack."""

    pack_id: str  # e.g. "primary" or "secondary"
    slave_id: int  # Modbus slave address (e.g. 15 or 14)
    name: str  # Display name in Home Assistant
    serial_number: str = ""
    location: str = ""


@dataclass(frozen=True)
class MeterConfig:
    """Configuration for a single WattNode Modbus meter."""

    meter_id: str  # e.g. "production" or "grid"
    slave_id: int  # Modbus slave address (e.g. 1 or 2)
    name: str  # Display name in Home Assistant
    location: str = ""
    invert_direction: bool = False  # True for Grid E+I meter (matches SolarEdge sign convention)


@dataclass(frozen=True)
class BackupInterfaceConfig:
    """Configuration for a SolarEdge Backup Interface (BI-NUSGN-01) over FC 23."""

    bi_id: str  # e.g. "primary"
    slave_id: int  # Modbus slave address (default 96 / 0x60)
    name: str  # Display name in Home Assistant
    serial_number: str = ""
    location: str = ""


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
    exclude_metrics: Tuple[str, ...] = ()  # empty = publish all battery metrics
    meters: Dict[int, MeterConfig] = field(default_factory=dict)  # keyed by Modbus slave_id
    meter_publish_interval_sec: Optional[float] = None  # None = use publish_interval_sec
    exclude_meter_metrics: Tuple[str, ...] = ()  # empty = publish all meter metrics
    backup_interfaces: Dict[int, BackupInterfaceConfig] = field(default_factory=dict)
    exclude_bi_metrics: Tuple[str, ...] = ()  # empty = publish all BI metrics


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

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0:
            current_item = None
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
            k, _, v = stripped.partition(":")
            k = k.strip()
            val = _parse_scalar(v)
            if current_item is not None and isinstance(root.get(current_key), list):
                current_item[k] = val
            else:
                if current_key not in root or not isinstance(root[current_key], dict):
                    root[current_key] = {}
                root[current_key][k] = val

    return root


def _load_yaml_file(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-untyped]

        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except ImportError:
        return _parse_simple_yaml(text)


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
        )

    mqtt_password = os.environ.get("MQTT_PASSWORD")
    if mqtt_password is None:
        mqtt_password = str(mqtt_cfg.get("password") or "")

    exclude_metrics: Tuple[str, ...] = ()
    env_exclude = os.environ.get("EXCLUDE_METRICS")
    if env_exclude is not None:
        exclude_metrics = tuple(m.strip() for m in env_exclude.split(",") if m.strip())
    elif "exclude_metrics" in data and data["exclude_metrics"] is not None:
        raw_exclude = data["exclude_metrics"]
        if isinstance(raw_exclude, (list, tuple)):
            exclude_metrics = tuple(str(m).strip() for m in raw_exclude if str(m).strip())
        elif isinstance(raw_exclude, str):
            exclude_metrics = tuple(m.strip() for m in raw_exclude.split(",") if m.strip())

    exclude_meter_metrics: Tuple[str, ...] = ()
    env_exclude_meter = os.environ.get("EXCLUDE_METER_METRICS")
    if env_exclude_meter is not None:
        exclude_meter_metrics = tuple(
            m.strip() for m in env_exclude_meter.split(",") if m.strip()
        )
    elif "exclude_meter_metrics" in data and data["exclude_meter_metrics"] is not None:
        raw_exclude_meter = data["exclude_meter_metrics"]
        if isinstance(raw_exclude_meter, (list, tuple)):
            exclude_meter_metrics = tuple(
                str(m).strip() for m in raw_exclude_meter if str(m).strip()
            )
        elif isinstance(raw_exclude_meter, str):
            exclude_meter_metrics = tuple(
                m.strip() for m in raw_exclude_meter.split(",") if m.strip()
            )

    exclude_bi_metrics: Tuple[str, ...] = ()
    env_exclude_bi = os.environ.get("EXCLUDE_BI_METRICS")
    if env_exclude_bi is not None:
        exclude_bi_metrics = tuple(m.strip() for m in env_exclude_bi.split(",") if m.strip())
    elif "exclude_bi_metrics" in data and data["exclude_bi_metrics"] is not None:
        raw_exclude_bi = data["exclude_bi_metrics"]
        if isinstance(raw_exclude_bi, (list, tuple)):
            exclude_bi_metrics = tuple(str(m).strip() for m in raw_exclude_bi if str(m).strip())
        elif isinstance(raw_exclude_bi, str):
            exclude_bi_metrics = tuple(
                m.strip() for m in raw_exclude_bi.split(",") if m.strip()
            )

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
        exclude_meter_metrics=exclude_meter_metrics,
        backup_interfaces=backup_interfaces,
        exclude_bi_metrics=exclude_bi_metrics,
    )
