"""Configuration loader from environment variables and optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional


@dataclass(frozen=True)
class BatteryConfig:
    """Configuration for a single LG Chem RESU10H battery pack."""

    pack_id: str  # e.g. "primary" or "secondary"
    slave_id: int  # Modbus slave address (e.g. 15 or 14)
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


def load_dotenv_file(path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file without overriding existing env vars."""
    if not path.is_file():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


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


def load_config(env_file: Optional[Path] = None) -> Config:
    """Load configuration from an optional .env file and environment variables."""
    if env_file is not None:
        load_dotenv_file(env_file)
    else:
        # Look for .env in cwd first, then repo root
        cwd_env = Path.cwd() / ".env"
        repo_env = Path(__file__).resolve().parent.parent / ".env"
        if cwd_env.is_file():
            load_dotenv_file(cwd_env)
        elif repo_env.is_file():
            load_dotenv_file(repo_env)

    primary_slave = _env_int("BATTERY_PRIMARY_SLAVE", 15)
    secondary_slave = _env_int("BATTERY_SECONDARY_SLAVE", 14)

    batteries: Dict[int, BatteryConfig] = {}

    if primary_slave > 0:
        batteries[primary_slave] = BatteryConfig(
            pack_id="primary",
            slave_id=primary_slave,
            name=os.environ.get("BATTERY_PRIMARY_NAME", "LG Chem RESU10H Primary").strip(),
            serial_number=os.environ.get("BATTERY_PRIMARY_SERIAL", "").strip(),
            location=os.environ.get("BATTERY_PRIMARY_LOCATION", "").strip(),
        )

    if secondary_slave > 0:
        batteries[secondary_slave] = BatteryConfig(
            pack_id="secondary",
            slave_id=secondary_slave,
            name=os.environ.get("BATTERY_SECONDARY_NAME", "LG Chem RESU10H Secondary").strip(),
            serial_number=os.environ.get("BATTERY_SECONDARY_SERIAL", "").strip(),
            location=os.environ.get("BATTERY_SECONDARY_LOCATION", "").strip(),
        )

    return Config(
        waveshare_host=os.environ.get("WAVESHARE_HOST", "127.0.0.1").strip(),
        waveshare_port=_env_int("WAVESHARE_PORT", 4196),
        mqtt_host=os.environ.get("MQTT_HOST", "127.0.0.1").strip(),
        mqtt_port=_env_int("MQTT_PORT", 1883),
        mqtt_user=os.environ.get("MQTT_USER", "").strip(),
        mqtt_password=os.environ.get("MQTT_PASSWORD", ""),
        mqtt_base_topic=os.environ.get("MQTT_BASE_TOPIC", "solaredge_rs485").strip().strip("/"),
        publish_interval_sec=_env_float("PUBLISH_INTERVAL_SEC", 10.0),
        tcp_timeout_sec=_env_float("TCP_TIMEOUT_SEC", 15.0),
        batteries=batteries,
    )
