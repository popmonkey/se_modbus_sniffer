#!/usr/bin/env python3
"""Passive SolarEdge RS485-1 Modbus RTU sniffer for dual LG Chem RESU10H batteries.

HARD SAFETY CONSTRAINT: This daemon operates strictly read-only on the Waveshare
RS485-to-Ethernet TCP stream (only ``recv()`` is ever called). It never writes
any bytes to the RS485 bus.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from se_modbus.bi_decoder import BackupInterfaceState
from se_modbus.config import Config, load_config
from se_modbus.decoder import BatteryState
from se_modbus.discover import BusDiscoveryTracker
from se_modbus.meter_decoder import MeterState
from se_modbus.modbus import (
    FC_READ_HOLDING_REGISTERS,
    FC_READ_INPUT_REGISTERS,
    FC_READ_WRITE_MULTIPLE_REGISTERS,
    ModbusRTUParser,
    ReadOnlyTcpStream,
)
from se_modbus.mqtt_publisher import (
    MqttPublisher,
    should_publish,
    should_publish_bi,
    should_publish_meter,
)

logger = logging.getLogger("se_modbus_sniffer")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Passively sniff SolarEdge RS485-1 Modbus RTU traffic for LG Chem RESU10H batteries.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Decode and print battery telemetry to stdout without connecting to MQTT.",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help=(
            "Passively sniff all Modbus RTU slaves and function codes on the bus "
            "(strictly read-only, no MQTT) and print a traffic summary."
        ),
    )
    parser.add_argument(
        "--discover-seconds",
        type=float,
        default=30.0,
        help="Capture duration in seconds for --discover mode (default: 30).",
    )
    parser.add_argument(
        "--discover-json",
        type=Path,
        default=None,
        help="Optional path to write full --discover results (including all registers) as JSON.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        type=str.upper,
        help="Logging verbosity (default: INFO).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to YAML configuration file (defaults to ./config.yaml if present).",
    )
    return parser.parse_args(argv)


def run_daemon(config: Config, dry_run: bool = False) -> int:
    """Main read-only sniffing loop with exponential backoff reconnects."""
    stop_event = threading.Event()
    stream = ReadOnlyTcpStream(
        host=config.waveshare_host,
        port=config.waveshare_port,
        timeout_sec=config.tcp_timeout_sec,
    )

    def _handle_signal(signum: int, _frame: object) -> None:
        sig_name = signal.Signals(signum).name
        logger.info("Received %s, shutting down cleanly...", sig_name)
        stop_event.set()
        stream.close()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if not config.batteries and not config.meters and not config.backup_interfaces:
        logger.error("No target batteries, meters, or backup interfaces configured; exiting.")
        return 1

    battery_states: Dict[int, BatteryState] = {
        slave_id: BatteryState(pack_id=bat.pack_id, slave_id=slave_id)
        for slave_id, bat in config.batteries.items()
    }
    meter_states: Dict[int, MeterState] = {
        slave_id: MeterState(
            meter_id=meter.meter_id,
            slave_id=slave_id,
            invert_direction=meter.invert_direction,
        )
        for slave_id, meter in config.meters.items()
    }
    bi_states: Dict[int, BackupInterfaceState] = {
        slave_id: BackupInterfaceState(bi_id=bi.bi_id, slave_id=slave_id)
        for slave_id, bi in config.backup_interfaces.items()
    }

    target_slaves = (
        set(config.batteries.keys())
        | set(config.meters.keys())
        | set(config.backup_interfaces.keys())
    )
    target_fcs = []
    if config.batteries:
        target_fcs.append(FC_READ_INPUT_REGISTERS)
    if config.meters:
        target_fcs.append(FC_READ_HOLDING_REGISTERS)
    if config.backup_interfaces:
        target_fcs.append(FC_READ_WRITE_MULTIPLE_REGISTERS)
    parser = ModbusRTUParser(target_slaves=target_slaves, target_function_codes=target_fcs)

    meter_interval = (
        config.meter_publish_interval_sec
        if config.meter_publish_interval_sec is not None
        else config.publish_interval_sec
    )

    publisher: Optional[MqttPublisher] = None
    if not dry_run:
        publisher = MqttPublisher(config)
        publisher.start(stop_event=stop_event)
    else:
        logger.info("Running in --dry-run mode (MQTT disabled)")

    if config.batteries:
        logger.info(
            "Tracking %d battery pack(s): %s",
            len(config.batteries),
            ", ".join(
                f"{b.pack_id}=slave {b.slave_id} ({b.name})"
                for b in config.batteries.values()
            ),
        )
    if config.meters:
        logger.info(
            "Tracking %d WattNode meter(s): %s",
            len(config.meters),
            ", ".join(
                f"{m.meter_id}=slave {m.slave_id} ({m.name})"
                for m in config.meters.values()
            ),
        )
    if config.backup_interfaces:
        logger.info(
            "Tracking %d Backup Interface(s): %s",
            len(config.backup_interfaces),
            ", ".join(
                f"{b.bi_id}=slave {b.slave_id} ({b.name})"
                for b in config.backup_interfaces.values()
            ),
        )

    backoff = 1.0
    try:
        while not stop_event.is_set():
            try:
                logger.info(
                    "Connecting read-only to Waveshare %s:%d (timeout=%.0fs)",
                    config.waveshare_host,
                    config.waveshare_port,
                    config.tcp_timeout_sec,
                )
                stream.connect()
                parser.reset()
                received_any = False
                logger.info("Connected to Waveshare RS485 stream")

                while not stop_event.is_set():
                    try:
                        chunk = stream.recv(1024)
                    except socket.timeout:
                        msg = f"Waveshare stream stalled (no data for {config.tcp_timeout_sec:.0f}s)"
                        logger.warning("%s; reconnecting", msg)
                        if publisher is not None:
                            publisher.publish_health("stalled", msg)
                        break

                    if not chunk:
                        msg = "Waveshare TCP stream closed by remote"
                        logger.warning("%s; reconnecting", msg)
                        if publisher is not None:
                            publisher.publish_health("error", msg)
                        break

                    if not received_any:
                        received_any = True
                        backoff = 1.0

                    now = time.monotonic()
                    transactions = parser.feed(chunk, now=now)
                    if transactions and publisher is not None:
                        publisher.publish_health("online", now=now)
                    for tx in transactions:
                        if tx.function_code == FC_READ_INPUT_REGISTERS:
                            bat = config.batteries.get(tx.slave_id)
                            state = battery_states.get(tx.slave_id)
                            if bat is None or state is None:
                                continue

                            updated, urgent = state.update(tx.start_addr, tx.registers)
                            if not updated:
                                logger.debug(
                                    "Ignoring unhandled battery block from slave=%d addr=%d qty=%d",
                                    tx.slave_id,
                                    tx.start_addr,
                                    tx.quantity,
                                )
                                continue

                            if dry_run:
                                if should_publish(
                                    state, urgent, config.publish_interval_sec, now
                                ):
                                    payload = state.to_payload(
                                        exclude_metrics=config.excluded_metrics_for(bat)
                                    )
                                    if payload:
                                        state.last_published_ts = now
                                        print(
                                            f"[battery:{bat.pack_id} | slave {bat.slave_id}] "
                                            f"{json.dumps(payload, sort_keys=True)}",
                                            flush=True,
                                        )
                            elif publisher is not None:
                                publisher.publish_state(bat, state, urgent=urgent, now=now)

                        elif tx.function_code == FC_READ_HOLDING_REGISTERS:
                            meter = config.meters.get(tx.slave_id)
                            mstate = meter_states.get(tx.slave_id)
                            if meter is None or mstate is None:
                                continue

                            if not mstate.update(tx.start_addr, tx.registers):
                                logger.debug(
                                    "Ignoring unhandled meter block from slave=%d addr=%d qty=%d",
                                    tx.slave_id,
                                    tx.start_addr,
                                    tx.quantity,
                                )
                                continue

                            if dry_run:
                                if should_publish_meter(mstate, meter_interval, now):
                                    payload = mstate.to_payload(
                                        exclude_metrics=config.excluded_metrics_for(meter)
                                    )
                                    if payload:
                                        mstate.last_published_ts = now
                                        print(
                                            f"[meter:{meter.meter_id} | slave {meter.slave_id}] "
                                            f"{json.dumps(payload, sort_keys=True)}",
                                            flush=True,
                                        )
                            elif publisher is not None:
                                publisher.publish_meter_state(meter, mstate, now=now)

                        elif tx.function_code == FC_READ_WRITE_MULTIPLE_REGISTERS:
                            bi = config.backup_interfaces.get(tx.slave_id)
                            bstate = bi_states.get(tx.slave_id)
                            if bi is None or bstate is None:
                                continue

                            updated, urgent = bstate.update(tx.registers)
                            if not updated:
                                logger.debug(
                                    "Ignoring unhandled BI frame from slave=%d qty=%d",
                                    tx.slave_id,
                                    tx.quantity,
                                )
                                continue

                            if dry_run:
                                if should_publish_bi(
                                    bstate, urgent, config.publish_interval_sec, now
                                ):
                                    payload = bstate.to_payload(
                                        exclude_metrics=config.excluded_metrics_for(bi)
                                    )
                                    if payload:
                                        bstate.last_published_ts = now
                                        print(
                                            f"[bi:{bi.bi_id} | slave {bi.slave_id}] "
                                            f"{json.dumps(payload, sort_keys=True)}",
                                            flush=True,
                                        )
                            elif publisher is not None:
                                publisher.publish_bi_state(bi, bstate, urgent=urgent, now=now)

            except OSError as exc:
                if stop_event.is_set():
                    break
                logger.warning(
                    "Waveshare connection error (%s); retrying in %.0fs",
                    exc,
                    backoff,
                )
                if publisher is not None:
                    publisher.publish_health("error", str(exc))
            finally:
                stream.close()

            if not stop_event.is_set():
                stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 60.0)
    finally:
        if publisher is not None:
            publisher.stop()
        logger.info(
            "Stopped (matched=%d, skipped=%d, discarded_bytes=%d)",
            parser.frames_matched,
            parser.frames_skipped,
            parser.bytes_discarded,
        )

    return 0


def run_discover(
    config: Config,
    duration_sec: float = 30.0,
    json_path: Optional[Path] = None,
) -> int:
    """Passively survey all Modbus RTU traffic on the RS485 bus for `duration_sec`."""
    stop_event = threading.Event()
    socket_timeout = min(max(config.tcp_timeout_sec, 1.0), 2.0)
    stream = ReadOnlyTcpStream(
        host=config.waveshare_host,
        port=config.waveshare_port,
        timeout_sec=socket_timeout,
    )

    def _handle_signal(signum: int, _frame: object) -> None:
        sig_name = signal.Signals(signum).name
        logger.info("Received %s, finishing discovery early...", sig_name)
        stop_event.set()
        stream.close()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    parser = ModbusRTUParser(
        target_slaves=None,
        target_function_codes=None,
        capture_discarded_limit=256,
    )
    tracker = BusDiscoveryTracker()
    known_slaves = {
        slave_id: f"configured battery: {bat.pack_id} / {bat.name}"
        for slave_id, bat in config.batteries.items()
    }
    for slave_id, meter in config.meters.items():
        known_slaves[slave_id] = f"configured meter: {meter.meter_id} / {meter.name}"
    for slave_id, bi in config.backup_interfaces.items():
        known_slaves[slave_id] = f"configured BI: {bi.bi_id} / {bi.name}"

    logger.info(
        "Starting read-only bus discovery on %s:%d for %.0fs (Ctrl-C to stop early)...",
        config.waveshare_host,
        config.waveshare_port,
        duration_sec,
    )

    start_ts = time.monotonic()
    deadline = start_ts + max(duration_sec, 1.0)
    try:
        stream.connect()
        while not stop_event.is_set() and time.monotonic() < deadline:
            try:
                chunk = stream.recv(1024)
            except socket.timeout:
                continue
            if not chunk:
                logger.warning("Waveshare TCP stream closed by remote during discovery")
                break
            now = time.monotonic()
            txs = parser.feed(chunk, now=now)
            if txs:
                tracker.record(txs)
    except OSError as exc:
        if not stop_event.is_set():
            logger.error("Waveshare connection error during discovery: %s", exc)
            return 1
    finally:
        stream.close()

    elapsed = max(0.0, time.monotonic() - start_ts)
    report = tracker.format_report(
        duration_sec=elapsed,
        frames_matched=parser.frames_matched,
        frames_skipped=parser.frames_skipped,
        bytes_discarded=parser.bytes_discarded,
        discarded_sample=bytes(parser.discarded_sample),
        known_slaves=known_slaves,
    )
    print(report, flush=True)

    if json_path is not None:
        payload = tracker.to_dict(
            duration_sec=elapsed,
            frames_matched=parser.frames_matched,
            frames_skipped=parser.frames_skipped,
            bytes_discarded=parser.bytes_discarded,
            discarded_sample=bytes(parser.discarded_sample),
            known_slaves=known_slaves,
        )
        json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        logger.info("Wrote full discovery JSON to %s", json_path)

    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = load_config(config_path=args.config)
    if args.discover:
        return run_discover(
            config,
            duration_sec=args.discover_seconds,
            json_path=args.discover_json,
        )
    return run_daemon(config, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
