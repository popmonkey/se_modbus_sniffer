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

from se_modbus.config import Config, load_config
from se_modbus.decoder import BatteryState
from se_modbus.modbus import ModbusRTUParser, ReadOnlyTcpStream
from se_modbus.mqtt_publisher import MqttPublisher, should_publish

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

    if not config.batteries:
        logger.error("No target batteries configured; exiting.")
        return 1

    states: Dict[int, BatteryState] = {
        slave_id: BatteryState(pack_id=bat.pack_id, slave_id=slave_id)
        for slave_id, bat in config.batteries.items()
    }
    parser = ModbusRTUParser(target_slaves=config.batteries.keys())

    publisher: Optional[MqttPublisher] = None
    if not dry_run:
        publisher = MqttPublisher(config)
        publisher.start(stop_event=stop_event)
    else:
        logger.info("Running in --dry-run mode (MQTT disabled)")

    logger.info(
        "Tracking %d battery pack(s): %s",
        len(config.batteries),
        ", ".join(
            f"{b.pack_id}=slave {b.slave_id} ({b.name})"
            for b in config.batteries.values()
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
                        logger.warning(
                            "Waveshare stream stalled (no data for %.0fs); reconnecting",
                            config.tcp_timeout_sec,
                        )
                        break

                    if not chunk:
                        logger.warning("Waveshare TCP stream closed by remote; reconnecting")
                        break

                    if not received_any:
                        received_any = True
                        backoff = 1.0

                    now = time.monotonic()
                    transactions = parser.feed(chunk, now=now)
                    for tx in transactions:
                        bat = config.batteries.get(tx.slave_id)
                        state = states.get(tx.slave_id)
                        if bat is None or state is None:
                            continue

                        updated, urgent = state.update(tx.start_addr, tx.registers)
                        if not updated:
                            logger.debug(
                                "Ignoring unhandled block from slave=%d addr=%d qty=%d",
                                tx.slave_id,
                                tx.start_addr,
                                tx.quantity,
                            )
                            continue

                        if dry_run:
                            if should_publish(
                                state, urgent, config.publish_interval_sec, now
                            ):
                                payload = state.to_payload(exclude_metrics=config.exclude_metrics)
                                if payload:
                                    state.last_published_ts = now
                                    print(
                                        f"[{bat.pack_id} | slave {bat.slave_id}] "
                                        f"{json.dumps(payload, sort_keys=True)}",
                                        flush=True,
                                    )
                        elif publisher is not None:
                            publisher.publish_state(bat, state, urgent=urgent, now=now)

            except OSError as exc:
                if stop_event.is_set():
                    break
                logger.warning(
                    "Waveshare connection error (%s); retrying in %.0fs",
                    exc,
                    backoff,
                )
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


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = load_config(config_path=args.config)
    return run_daemon(config, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
