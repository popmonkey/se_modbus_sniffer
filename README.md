# SolarEdge RS485-1 Passive Modbus Sniffer

Lightweight Python 3 daemon for Raspberry Pi (3B+ / Debian / Raspberry Pi OS) that **passively** sniffs a SolarEdge `RS485-1` Modbus RTU bus over a Waveshare RS485-to-Ethernet raw TCP stream and publishes dual LG Chem `RESU10H` battery telemetry to Home Assistant via MQTT Discovery.

## Safety Guarantee

- **Strictly read-only:** The TCP client (`ReadOnlyTcpStream`) only calls `recv()` and exposes no write/send methods. It never transmits bytes onto the RS485 bus, leaving the SolarEdge `SE7600H-US` inverter as the sole Modbus master.

## What It Decodes

Tracks two LG Chem `RESU10H` packs (default Slaves `15` and `14`, `FC 04` Read Input Registers) while cleanly skipping traffic for other slaves on the bus (e.g., Slaves `1` & `2` using `FC 03`):

- **Block `201` (`0x00c9`) × 29 registers:** State enum (`Standby` / `Charging` / `Discharging`), DC bus voltage & current, active power, rated/full/remaining Wh, continuous/dynamic/peak 10s charge & discharge limits, min/max/avg temperatures, plus derived `soe_percent` and `soh_percent`.
- **Block `2001` (`0x07d1`) × 10 registers:** Fault/alarm bitmasks (`fault_active` binary sensor + `fault_registers` non-zero `reg:0xhex` list or `"none"`).

By default all 19 metrics per battery are published. To filter out unwanted metrics in Home Assistant (and automatically clear excluded entities via empty retained discovery messages), list them under `exclude_metrics:` in `config.yaml` (or comma-separated `EXCLUDE_METRICS` env var).

Telemetry is throttled per pack to `PUBLISH_INTERVAL_SEC` (default `10s`), with **immediate** publishes whenever `state` or `fault_active` changes. MQTT Last Will and Testament (`{MQTT_BASE_TOPIC}/status`) tracks `online`/`offline` availability across all Home Assistant entities.

## Installation (Raspberry Pi OS / Debian)

```bash
sudo mkdir -p /opt/se_modbus_sniffer
sudo chown "$USER:$USER" /opt/se_modbus_sniffer
git clone <your-repo-url> /opt/se_modbus_sniffer
cd /opt/se_modbus_sniffer

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp config.example.yaml config.yaml
chmod 600 config.yaml
nano config.yaml   # Set waveshare.host, mqtt.*, and battery serials
```

> **Note:** `config.yaml` is gitignored so your local IPs, MQTT credentials, and battery serial numbers stay out of version control. Any setting can also be overridden with environment variables (`WAVESHARE_HOST`, `WAVESHARE_PORT`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_BASE_TOPIC`, `PUBLISH_INTERVAL_SEC`).

## Test with `--dry-run` & `--discover`

Verify battery decoding live from the Waveshare stream without connecting to MQTT:

```bash
.venv/bin/python sniffer.py --dry-run --log-level DEBUG
```

Survey **all** Modbus RTU slaves, function codes, and register blocks crossing `RS485-1` (e.g., Meter 1, Meter 2, Backup Interface, and battery write commands) in strictly read-only mode:

```bash
.venv/bin/python sniffer.py --discover --discover-seconds 30 --discover-json bus_dump.json
```

Run the unit test suite (no external dependencies required):

```bash
python3 -m unittest discover -s tests -v
```

## Install & Run as a `systemd` Service

Edit `User=` / `Group=` in `solaredge-rs485-sniffer.service` if your Pi user is not `pi`, then install and enable it:

```bash
sudo cp solaredge-rs485-sniffer.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now solaredge-rs485-sniffer.service
```

## Useful `systemd` & `journalctl` Commands

```bash
# Check service status
sudo systemctl status solaredge-rs485-sniffer.service

# Follow live logs
journalctl -u solaredge-rs485-sniffer.service -f

# Show logs since last boot
journalctl -u solaredge-rs485-sniffer.service -b --no-pager

# Restart after editing config.yaml
sudo systemctl restart solaredge-rs485-sniffer.service
```
