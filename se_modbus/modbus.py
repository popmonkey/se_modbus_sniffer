"""Passive Modbus RTU stream parser and strictly read-only TCP reader."""

from __future__ import annotations

import logging
import socket
import struct
import time
from dataclasses import dataclass
from typing import Collection, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Precomputed Modbus RTU CRC-16 lookup table (init 0xFFFF, polynomial 0xA001).
_CRC16_TABLE: Tuple[int, ...] = tuple(
    (lambda v: [v := (v >> 1) ^ 0xA001 if (v & 1) else (v >> 1) for _ in range(8)][-1])(i)
    for i in range(256)
)

FC_READ_HOLDING_REGISTERS = 0x03
FC_READ_INPUT_REGISTERS = 0x04
FC_WRITE_SINGLE_REGISTER = 0x06
FC_WRITE_MULTIPLE_REGISTERS = 0x10
FC_READ_WRITE_MULTIPLE_REGISTERS = 0x17

MAX_MODBUS_READ_QTY = 125
MAX_MODBUS_WRITE_QTY = 123
MAX_BUFFER_BYTES = 4096
PENDING_REQUEST_TTL_SEC = 2.0


def modbus_crc16(data: bytes | bytearray | memoryview) -> int:
    """Compute standard Modbus RTU CRC-16 (0xFFFF init, 0xA001 reflected poly)."""
    crc = 0xFFFF
    table = _CRC16_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc


def verify_crc16(frame: bytes | bytearray | memoryview) -> bool:
    """Verify that the last 2 bytes of `frame` match its little-endian Modbus CRC-16."""
    if len(frame) < 4:
        return False
    expected = frame[-2] | (frame[-1] << 8)
    return modbus_crc16(frame[:-2]) == expected


def append_crc16(payload: bytes | bytearray) -> bytes:
    """Return `payload` with its 2-byte little-endian Modbus CRC-16 appended."""
    crc = modbus_crc16(payload)
    return bytes(payload) + struct.pack("<H", crc)


@dataclass(frozen=True)
class ModbusRequest:
    """A decoded 8-byte Modbus RTU Read Registers request."""

    slave_id: int
    function_code: int
    start_addr: int
    quantity: int
    timestamp: float


@dataclass(frozen=True)
class ModbusTransaction:
    """A paired Modbus RTU request and slave response."""

    slave_id: int
    function_code: int
    start_addr: int
    quantity: int
    registers: Tuple[int, ...]
    timestamp: float


class ReadOnlyTcpStream:
    """Strictly read-only TCP client wrapper for the Waveshare RS485 adapter.

    HARD SAFETY CONSTRAINT: This class NEVER sends or writes any bytes to the
    socket. Only ``recv()`` is invoked on the connected socket.
    """

    def __init__(self, host: str, port: int, timeout_sec: float = 15.0) -> None:
        self._host = host
        self._port = port
        self._timeout_sec = timeout_sec
        self._sock: Optional[socket.socket] = None

    def connect(self) -> None:
        """Open a TCP connection in strictly receive-only mode."""
        self.close()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self._timeout_sec)
        try:
            sock.connect((self._host, self._port))
        except Exception:
            sock.close()
            raise
        self._sock = sock

    def recv(self, bufsize: int = 1024) -> bytes:
        """Read raw bytes from the TCP stream. Returns b'' on remote EOF."""
        if self._sock is None:
            raise ConnectionError("TCP stream is not connected")
        return self._sock.recv(bufsize)

    def close(self) -> None:
        """Close the underlying socket without sending any application data."""
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None


class ModbusRTUParser:
    """Stateful passive parser for raw Modbus RTU byte streams.

    Handles arbitrary TCP fragmentation (split frames, coalesced frames) and
    cleanly skips traffic for other slaves (e.g. Slaves 1 & 2 using FC 03)
    without losing frame alignment.
    """

    def __init__(
        self,
        target_slaves: Optional[Collection[int]],
        target_function_codes: Optional[Collection[int]] = (FC_READ_INPUT_REGISTERS,),
        request_ttl_sec: float = PENDING_REQUEST_TTL_SEC,
        capture_discarded_limit: int = 0,
    ) -> None:
        self._target_slaves: Optional[frozenset[int]] = (
            None if target_slaves is None else frozenset(target_slaves)
        )
        self._target_fcs: Optional[frozenset[int]] = (
            None if target_function_codes is None else frozenset(target_function_codes)
        )
        self._request_ttl_sec = request_ttl_sec
        self._capture_discarded_limit = max(0, capture_discarded_limit)
        self._buf = bytearray()
        self._pending: Optional[ModbusRequest] = None

        # Diagnostic counters
        self.frames_matched = 0
        self.frames_skipped = 0
        self.bytes_discarded = 0
        self.discarded_sample = bytearray()

    def _is_target(self, slave_id: int, function_code: int) -> bool:
        slave_ok = self._target_slaves is None or slave_id in self._target_slaves
        fc_ok = self._target_fcs is None or function_code in self._target_fcs
        return slave_ok and fc_ok

    def reset(self) -> None:
        """Clear buffered bytes and pending request state (e.g. after reconnect)."""
        self._buf.clear()
        self._pending = None

    @property
    def buffer_size(self) -> int:
        return len(self._buf)

    def feed(
        self,
        chunk: bytes | bytearray,
        now: Optional[float] = None,
    ) -> List[ModbusTransaction]:
        """Append raw bytes and return any completed target Modbus transactions."""
        if not chunk:
            return []

        ts = time.monotonic() if now is None else now
        self._buf.extend(chunk)

        # Prevent unbounded memory growth if the stream is pure noise
        if len(self._buf) > MAX_BUFFER_BYTES:
            drop = len(self._buf) - MAX_BUFFER_BYTES
            del self._buf[:drop]
            self.bytes_discarded += drop
            self._pending = None

        transactions: List[ModbusTransaction] = []

        while self._buf:
            # Expire stale pending requests
            if self._pending is not None and (ts - self._pending.timestamp) > self._request_ttl_sec:
                logger.debug(
                    "Expired pending request: slave=%d fc=0x%02x addr=%d qty=%d",
                    self._pending.slave_id,
                    self._pending.function_code,
                    self._pending.start_addr,
                    self._pending.quantity,
                )
                self._pending = None

            # 1. If we have a pending read request, check if the buffer starts with its response
            if self._pending is not None:
                status = self._try_match_pending_response(ts, transactions)
                if status == "matched":
                    continue
                if status == "need_more":
                    break
                # Otherwise "no_match": fall through to general frame scanning

            # 2. Try to parse a frame starting at buf[0]
            status = self._try_parse_general_frame(ts, transactions)
            if status == "matched":
                continue
            if status == "need_more":
                break

            # 3. No valid frame at buf[0]; drop 1 byte to resync
            dropped_byte = self._buf[0]
            del self._buf[0]
            self.bytes_discarded += 1
            if len(self.discarded_sample) < self._capture_discarded_limit:
                self.discarded_sample.append(dropped_byte)

        return transactions

    def _try_match_pending_response(
        self,
        ts: float,
        transactions: List[ModbusTransaction],
    ) -> str:
        """Attempt to match the slave response for `self._pending` at buf[0]."""
        pending = self._pending
        assert pending is not None

        buf = self._buf
        buf_len = len(buf)

        if buf[0] != pending.slave_id:
            return "no_match"

        if buf_len < 2:
            return "need_more"

        fc = buf[1]

        # Exception response: [slave][fc | 0x80][exc_code][crc_lo][crc_hi]
        if fc == (pending.function_code | 0x80):
            if buf_len < 5:
                return "need_more"
            if verify_crc16(memoryview(buf)[:5]):
                logger.debug(
                    "Modbus exception from slave=%d fc=0x%02x code=0x%02x",
                    pending.slave_id,
                    pending.function_code,
                    buf[2],
                )
                del buf[:5]
                self._pending = None
                self.frames_skipped += 1
                return "matched"
            return "no_match"

        if fc != pending.function_code:
            return "no_match"

        if buf_len < 3:
            return "need_more"

        byte_count = buf[2]
        if pending.function_code == FC_READ_WRITE_MULTIPLE_REGISTERS:
            # SolarEdge FC 23 responses may return fewer bytes than requested read_qty * 2
            if byte_count < 2 or (byte_count % 2 != 0) or byte_count > (MAX_MODBUS_READ_QTY * 2):
                return "no_match"
            expected_byte_count = byte_count
            reg_qty = byte_count // 2
        else:
            expected_byte_count = pending.quantity * 2
            if byte_count != expected_byte_count:
                # Could be a repeated master request (where buf[2] is start_addr_hi)
                return "no_match"
            reg_qty = pending.quantity

        frame_len = 3 + expected_byte_count + 2
        if buf_len < frame_len:
            return "need_more"

        if not verify_crc16(memoryview(buf)[:frame_len]):
            return "no_match"

        # Valid slave response matching pending request!
        if self._is_target(pending.slave_id, pending.function_code):
            regs = struct.unpack_from(f">{reg_qty}H", buf, 3)
            transactions.append(
                ModbusTransaction(
                    slave_id=pending.slave_id,
                    function_code=pending.function_code,
                    start_addr=pending.start_addr,
                    quantity=reg_qty,
                    registers=regs,
                    timestamp=ts,
                )
            )
            self.frames_matched += 1
        else:
            self.frames_skipped += 1

        del buf[:frame_len]
        self._pending = None
        return "matched"

    def _try_parse_general_frame(
        self,
        ts: float,
        transactions: List[ModbusTransaction],
    ) -> str:
        """Attempt to parse a request or other bus frame starting at buf[0]."""
        buf = self._buf
        buf_len = len(buf)

        slave = buf[0]
        if slave == 0 or slave > 247:
            return "no_match"

        if buf_len < 2:
            return "need_more"

        fc = buf[1]

        # Read Holding (0x03) or Read Input (0x04) Registers
        if fc in (FC_READ_HOLDING_REGISTERS, FC_READ_INPUT_REGISTERS):
            # Prefer matching an 8-byte master request first
            if buf_len < 8:
                return "need_more"

            start_addr, qty = struct.unpack_from(">HH", buf, 2)
            if 1 <= qty <= MAX_MODBUS_READ_QTY and verify_crc16(memoryview(buf)[:8]):
                del buf[:8]
                self._pending = ModbusRequest(
                    slave_id=slave,
                    function_code=fc,
                    start_addr=start_addr,
                    quantity=qty,
                    timestamp=ts,
                )
                return "matched"

            # Otherwise, check if this is an orphan response (e.g. we missed the request)
            byte_count = buf[2]
            if 2 <= byte_count <= (MAX_MODBUS_READ_QTY * 2) and (byte_count % 2 == 0):
                resp_len = 3 + byte_count + 2
                if buf_len >= resp_len and verify_crc16(memoryview(buf)[:resp_len]):
                    del buf[:resp_len]
                    self._pending = None
                    self.frames_skipped += 1
                    return "matched"

            return "no_match"

        # Write Single Register (0x06): always 8 bytes (request and echo response are identical)
        if fc == FC_WRITE_SINGLE_REGISTER:
            if buf_len < 8:
                return "need_more"
            if verify_crc16(memoryview(buf)[:8]):
                if self._is_target(slave, fc):
                    reg_addr, reg_val = struct.unpack_from(">HH", buf, 2)
                    transactions.append(
                        ModbusTransaction(
                            slave_id=slave,
                            function_code=fc,
                            start_addr=reg_addr,
                            quantity=1,
                            registers=(reg_val,),
                            timestamp=ts,
                        )
                    )
                    self.frames_matched += 1
                else:
                    self.frames_skipped += 1
                del buf[:8]
                self._pending = None
                return "matched"
            return "no_match"

        # Write Multiple Registers (0x10): request is 7 + byte_count + 2, response is 8 bytes
        if fc == FC_WRITE_MULTIPLE_REGISTERS:
            if buf_len < 8:
                return "need_more"
            # Check 8-byte response first
            if verify_crc16(memoryview(buf)[:8]):
                del buf[:8]
                self._pending = None
                self.frames_skipped += 1
                return "matched"
            if buf_len >= 9:
                start_addr, qty = struct.unpack_from(">HH", buf, 2)
                byte_count = buf[6]
                if 1 <= qty <= MAX_MODBUS_WRITE_QTY and byte_count == qty * 2:
                    req_len = 7 + byte_count + 2
                    if buf_len < req_len:
                        return "need_more"
                    if verify_crc16(memoryview(buf)[:req_len]):
                        if self._is_target(slave, fc):
                            regs = struct.unpack_from(f">{qty}H", buf, 7)
                            transactions.append(
                                ModbusTransaction(
                                    slave_id=slave,
                                    function_code=fc,
                                    start_addr=start_addr,
                                    quantity=qty,
                                    registers=regs,
                                    timestamp=ts,
                                )
                            )
                            self.frames_matched += 1
                        else:
                            self.frames_skipped += 1
                        del buf[:req_len]
                        self._pending = None
                        return "matched"
            return "no_match"

        # Read/Write Multiple Registers (0x17):
        # Request: [slave][0x17][r_addr:2][r_qty:2][w_addr:2][w_qty:2][w_bc:1][w_data:w_bc][crc:2]
        # Response: [slave][0x17][r_bc:1][r_data:r_bc][crc:2]
        if fc == FC_READ_WRITE_MULTIPLE_REGISTERS:
            if buf_len < 5:
                return "need_more"
            # Check master request first (min 11 + 2 = 13 bytes)
            if buf_len >= 11:
                r_addr, r_qty, _w_addr, w_qty, w_bc = struct.unpack_from(">HHHHB", buf, 2)
                if (
                    1 <= r_qty <= MAX_MODBUS_READ_QTY
                    and 1 <= w_qty <= MAX_MODBUS_WRITE_QTY
                    and w_bc == w_qty * 2
                ):
                    req_len = 11 + w_bc + 2
                    if buf_len < req_len:
                        return "need_more"
                    if verify_crc16(memoryview(buf)[:req_len]):
                        del buf[:req_len]
                        self._pending = ModbusRequest(
                            slave_id=slave,
                            function_code=fc,
                            start_addr=r_addr,
                            quantity=r_qty,
                            timestamp=ts,
                        )
                        return "matched"
            # Otherwise check for an orphan FC 23 response
            byte_count = buf[2]
            if 2 <= byte_count <= (MAX_MODBUS_READ_QTY * 2) and (byte_count % 2 == 0):
                resp_len = 3 + byte_count + 2
                if buf_len < resp_len:
                    return "need_more"
                if verify_crc16(memoryview(buf)[:resp_len]):
                    del buf[:resp_len]
                    self._pending = None
                    self.frames_skipped += 1
                    return "matched"
            return "no_match"

        # Any exception frame (0x81..0x97): 5 bytes
        if fc in (0x83, 0x84, 0x86, 0x90, 0x97):
            if buf_len < 5:
                return "need_more"
            if verify_crc16(memoryview(buf)[:5]):
                del buf[:5]
                self._pending = None
                self.frames_skipped += 1
                return "matched"
            return "no_match"

        # Unknown function code at buf[0]; wait until we have at least 8 bytes only if needed,
        # otherwise discard immediately.
        return "no_match"
