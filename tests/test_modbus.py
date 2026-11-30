"""Unit tests for Modbus RTU CRC-16, stream parser, and read-only TCP wrapper."""

from __future__ import annotations

import struct
import unittest

from se_modbus.modbus import (
    FC_READ_HOLDING_REGISTERS,
    FC_READ_INPUT_REGISTERS,
    FC_WRITE_MULTIPLE_REGISTERS,
    FC_WRITE_SINGLE_REGISTER,
    ModbusRTUParser,
    ReadOnlyTcpStream,
    append_crc16,
    modbus_crc16,
    verify_crc16,
)


def make_read_req(slave: int, fc: int, start_addr: int, qty: int) -> bytes:
    return append_crc16(struct.pack(">BBHH", slave, fc, start_addr, qty))


def make_read_resp(slave: int, fc: int, registers: list[int]) -> bytes:
    header = struct.pack(">BBB", slave, fc, len(registers) * 2)
    body = struct.pack(f">{len(registers)}H", *registers)
    return append_crc16(header + body)


class TestModbusCRC16(unittest.TestCase):
    def test_known_vectors(self) -> None:
        # Standard Modbus RTU CRC-16 test vector: 01 03 00 00 00 0A -> CRC C5 CD (wire: C5 CD -> 0xCDC5)
        frame = bytes.fromhex("01030000000ac5cd")
        self.assertEqual(modbus_crc16(frame[:-2]), 0xCDC5)
        self.assertTrue(verify_crc16(frame))

        # Slave 15 (0x0f), FC 04, addr 201 (0x00c9), qty 29 (0x001d)
        req = make_read_req(0x0F, 0x04, 201, 29)
        self.assertEqual(len(req), 8)
        self.assertTrue(verify_crc16(req))

    def test_corrupted_crc_rejected(self) -> None:
        req = bytearray(make_read_req(0x0F, 0x04, 201, 29))
        req[-1] ^= 0x01
        self.assertFalse(verify_crc16(req))
        self.assertFalse(verify_crc16(b"\x01\x02"))


class TestModbusRTUParser(unittest.TestCase):
    def test_glued_frames_with_other_slaves_skipped(self) -> None:
        parser = ModbusRTUParser(target_slaves=(14, 15))

        # Slave 1 FC 03 (e.g. inverter/meter) - should be skipped
        s1_req = make_read_req(1, FC_READ_HOLDING_REGISTERS, 40000, 4)
        s1_resp = make_read_resp(1, FC_READ_HOLDING_REGISTERS, [100, 200, 300, 400])

        # Slave 2 FC 03 - should be skipped
        s2_req = make_read_req(2, FC_READ_HOLDING_REGISTERS, 40069, 2)
        s2_resp = make_read_resp(2, FC_READ_HOLDING_REGISTERS, [500, 600])

        # Slave 15 FC 04 Block 201 - target!
        regs_15 = list(range(29))
        s15_req = make_read_req(15, FC_READ_INPUT_REGISTERS, 201, 29)
        s15_resp = make_read_resp(15, FC_READ_INPUT_REGISTERS, regs_15)

        # Slave 14 FC 04 Block 2001 - target!
        regs_14 = [0] * 10
        regs_14[0] = 0x0004
        s14_req = make_read_req(14, FC_READ_INPUT_REGISTERS, 2001, 10)
        s14_resp = make_read_resp(14, FC_READ_INPUT_REGISTERS, regs_14)

        glued = s1_req + s1_resp + s15_req + s15_resp + s2_req + s2_resp + s14_req + s14_resp
        txs = parser.feed(glued, now=100.0)

        self.assertEqual(len(txs), 2)
        self.assertEqual(txs[0].slave_id, 15)
        self.assertEqual(txs[0].start_addr, 201)
        self.assertEqual(list(txs[0].registers), regs_15)
        self.assertEqual(txs[1].slave_id, 14)
        self.assertEqual(txs[1].start_addr, 2001)
        self.assertEqual(list(txs[1].registers), regs_14)
        self.assertEqual(parser.bytes_discarded, 0)
        self.assertEqual(parser.buffer_size, 0)

    def test_split_chunks_byte_by_byte_and_leading_garbage(self) -> None:
        parser = ModbusRTUParser(target_slaves=(14, 15))
        regs = [3, 4012, 2500] + [0] * 26
        stream = (
            b"\xde\xad\xbe\xef\x00\xff\x12"
            + make_read_req(15, FC_READ_INPUT_REGISTERS, 201, 29)
            + make_read_resp(15, FC_READ_INPUT_REGISTERS, regs)
        )

        collected = []
        # Feed 1 byte at a time to simulate worst-case TCP fragmentation
        for i in range(len(stream)):
            collected.extend(parser.feed(stream[i : i + 1], now=200.0))

        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0].slave_id, 15)
        self.assertEqual(collected[0].start_addr, 201)
        self.assertEqual(list(collected[0].registers), regs)
        self.assertEqual(parser.bytes_discarded, 7)

    def test_resync_after_unanswered_request_and_corrupted_response(self) -> None:
        parser = ModbusRTUParser(target_slaves=(14, 15))

        # Master polls slave 15, slave 15 doesn't answer, master retries slave 15
        req_retry_1 = make_read_req(15, FC_READ_INPUT_REGISTERS, 2001, 10)
        req_retry_2 = make_read_req(15, FC_READ_INPUT_REGISTERS, 2001, 10)
        resp_good = make_read_resp(15, FC_READ_INPUT_REGISTERS, [0] * 10)

        # Corrupted response followed by valid slave 14 transaction
        req_14 = make_read_req(14, FC_READ_INPUT_REGISTERS, 2001, 10)
        bad_resp = bytearray(make_read_resp(14, FC_READ_INPUT_REGISTERS, [1] * 10))
        bad_resp[-1] ^= 0xFF
        req_14_ok = make_read_req(14, FC_READ_INPUT_REGISTERS, 2001, 10)
        resp_14_ok = make_read_resp(14, FC_READ_INPUT_REGISTERS, [0, 0, 0x0010] + [0] * 7)

        raw = req_retry_1 + req_retry_2 + resp_good + req_14 + bytes(bad_resp) + req_14_ok + resp_14_ok
        txs = parser.feed(raw, now=300.0)

        self.assertEqual(len(txs), 2)
        self.assertEqual(txs[0].slave_id, 15)
        self.assertEqual(list(txs[0].registers), [0] * 10)
        self.assertEqual(txs[1].slave_id, 14)
        self.assertEqual(txs[1].registers[2], 0x0010)

    def test_exception_response_handled_cleanly(self) -> None:
        parser = ModbusRTUParser(target_slaves=(14, 15))
        req = make_read_req(15, FC_READ_INPUT_REGISTERS, 201, 29)
        exc_resp = append_crc16(bytes([15, 0x84, 0x02]))  # Illegal data address
        req2 = make_read_req(14, FC_READ_INPUT_REGISTERS, 2001, 10)
        resp2 = make_read_resp(14, FC_READ_INPUT_REGISTERS, [0] * 10)

        txs = parser.feed(req + exc_resp + req2 + resp2, now=400.0)
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0].slave_id, 14)
        self.assertEqual(parser.bytes_discarded, 0)

    def test_discover_all_slaves_and_write_fcs(self) -> None:
        parser = ModbusRTUParser(
            target_slaves=None,
            target_function_codes=None,
            capture_discarded_limit=16,
        )

        # Leading noise
        noise = b"\xde\xad\xbe"
        # Slave 2 FC 03 Read Holding
        s2_req = make_read_req(2, FC_READ_HOLDING_REGISTERS, 40069, 2)
        s2_resp = make_read_resp(2, FC_READ_HOLDING_REGISTERS, [0x5375, 0x6E53])
        # Slave 15 FC 06 Write Single Register (request)
        s15_w1 = append_crc16(struct.pack(">BBHH", 15, FC_WRITE_SINGLE_REGISTER, 100, 0x0123))
        # Slave 15 FC 10 Write Multiple Registers (request + 8-byte response)
        s15_wN_req = append_crc16(
            struct.pack(">BBHHBHH", 15, FC_WRITE_MULTIPLE_REGISTERS, 300, 2, 4, 0x1111, 0x2222)
        )
        s15_wN_resp = append_crc16(
            struct.pack(">BBHH", 15, FC_WRITE_MULTIPLE_REGISTERS, 300, 2)
        )

        txs = parser.feed(noise + s2_req + s2_resp + s15_w1 + s15_wN_req + s15_wN_resp, now=500.0)
        self.assertEqual(len(txs), 3)

        self.assertEqual(txs[0].slave_id, 2)
        self.assertEqual(txs[0].function_code, FC_READ_HOLDING_REGISTERS)
        self.assertEqual(txs[0].registers, (0x5375, 0x6E53))

        self.assertEqual(txs[1].slave_id, 15)
        self.assertEqual(txs[1].function_code, FC_WRITE_SINGLE_REGISTER)
        self.assertEqual(txs[1].start_addr, 100)
        self.assertEqual(txs[1].registers, (0x0123,))

        self.assertEqual(txs[2].slave_id, 15)
        self.assertEqual(txs[2].function_code, FC_WRITE_MULTIPLE_REGISTERS)
        self.assertEqual(txs[2].start_addr, 300)
        self.assertEqual(txs[2].registers, (0x1111, 0x2222))

        self.assertEqual(parser.bytes_discarded, 3)
        self.assertEqual(bytes(parser.discarded_sample), noise)

    def test_read_only_tcp_stream_exposes_no_write_methods(self) -> None:
        stream = ReadOnlyTcpStream("127.0.0.1", 4196)
        for forbidden in ("send", "sendall", "sendto", "sendmsg", "write"):
            self.assertFalse(hasattr(stream, forbidden))


if __name__ == "__main__":
    unittest.main()
