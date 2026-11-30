# SolarEdge RS485-1 Passive Modbus Sniffer

Lightweight Python 3 daemon that **passively** sniffs a SolarEdge `RS485-1` Modbus RTU bus over a Waveshare RS485-to-Ethernet raw TCP stream and publishes Meter, BI, and dual LG Chem `RESU10H` battery telemetry to Home Assistant via MQTT Discovery.

## Safety Guarantee

- **Strictly read-only:** The TCP client (`ReadOnlyTcpStream`) only calls `recv()` and exposes no write/send methods. It never transmits bytes onto the RS485 bus, leaving the SolarEdge `SE7600H-US` inverter as the sole Modbus master.

## What It Decodes

1. **LG Chem `RESU10H` Batteries** (default Slaves `15` and `14`, `FC 04` Read Input Registers):
   - **Block `201` (`0x00c9`) × 29 registers:** State enum (`Standby` / `Charging` / `Discharging`), DC bus voltage & current, active power, rated/full/remaining Wh, continuous/dynamic/peak 10s charge & discharge limits, min/max/avg temperatures, plus `soe_percent` and `soh_percent`.
   - **Block `2001` (`0x07d1`) × 10 registers:** Fault/alarm bitmasks (`fault_active` binary sensor + `fault_registers` non-zero `reg:0xhex` list or `"none"`).
2. **WattNode Modbus Meters** (optional `meters:` in `config.yaml`, e.g., Slaves `1` & `2`, `FC 03` Read Holding Registers, CDAB float32):
   - **Block `1000` (`0x03e8`) × 34 registers:** `power`, `power_a/b/c`, `voltage_a/b/c`, `frequency`, `energy_net`, `energy_exported` / `energy_imported` (respects per-meter `invert_direction` so Grid E+I matches SolarEdge's `+` = export convention).
   - **Block `1038` (`0x040e`) × 6 registers:** Fast (~1s) `power_a/b/c` and total `power`.
   - **Block `1100` (`0x044c`) × 82 registers & Block `1138` (`0x0472`) × 30 registers:** `energy_imported` / `energy_exported`, `power_factor`, `reactive_power`, `apparent_power`, `current_a/b/c`.
3. **SolarEdge Backup Interface (`BI-NUSGN-01`)** (optional `backup_interface:` in `config.yaml`, Slave `96` / `0x60`, Modbus `FC 23` tunneling SolarEdge `0x12345679` frames):
   - **Status Response `0x2680`:** `status_code`, `status_flags` (hex), `grid_voltage_ll`, `load_voltage_ll`, `load_voltage_l1`, `load_voltage_l2`, `grid_frequency`, `error_code`, and `temperature` (immediate publish on `status_flags` or `error_code` change).

By default all 19 metrics per battery, all 17 metrics per configured meter, and all 9 metrics per Backup Interface are published. To filter out any unwanted metric in Home Assistant (and automatically clear excluded entities via empty retained discovery messages), list them under top-level `exclude_metrics:` in `config.yaml` (or the `EXCLUDE_METRICS` env var), or under an individual battery/meter/backup_interface entry for per-device exclusions.

Telemetry is throttled to `PUBLISH_INTERVAL_SEC` (default `10s`, with optional `meter_publish_interval_sec` / `METER_PUBLISH_INTERVAL_SEC` override for faster meter updates), with **immediate** publishes whenever a battery's `state` or `fault_active` changes. MQTT Last Will and Testament (`{MQTT_BASE_TOPIC}/status`) tracks `online`/`offline` availability across all Home Assistant entities.

## Installation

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
