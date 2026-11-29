import time
import unittest

import numpy as np

from src.spectrum.backend.demodulation import signal
from src.spectrum.backend.listening import ChannelTap, IQCapture, Listening, validate_tune
from src.spectrum.backend.telemetry import crc16_modbus


FREQUENCY = 153_100_000
CENTER = FREQUENCY - 23_000
FOCUS = (CENTER - 50_000, CENTER + 50_000)
RATE = 192_000
PACKET = bytes.fromhex("50 08 00 12 34 05 00 12 34 97 60 2E")


def burst(frame, inverted=False):
    # Test signal for the measured on-air layout, with asynchronous UART bytes.
    bits = [0, 0, 1] * 78
    for byte in frame:
        bits.extend([0, *[(byte >> i) & 1 for i in range(8)], 1])
    chips = np.column_stack((bits, 1 - np.asarray(bits))).ravel()
    clock = np.arange(round(len(chips) * RATE / 2376.1)) * 2376.1 / RATE
    levels = 2 * chips[clock.astype(int)] - 1
    deviation = (-1184 if inverted else 1184) * levels
    phase = np.cumsum((2 * np.pi / RATE) * (FREQUENCY - CENTER + 1100 + deviation))
    return 0.06 * np.exp(1j * phase)


class TelemetryTests(unittest.TestCase):
    def test_modbus_checksum(self):
        self.assertEqual(crc16_modbus(b"123456789"), 0x4B37)
        self.assertEqual(crc16_modbus(PACKET[1:-2]), 0x2E60)

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_channel_tap_logs_both_polarities_and_rejects_bad_crc(self):
        corrupt = PACKET[:-1] + bytes([PACKET[-1] ^ 1])
        silence = np.zeros(RATE // 5)
        iq = np.concatenate((silence, burst(corrupt), silence, burst(PACKET), silence,
                             burst(PACKET, inverted=True), silence))
        rng = np.random.default_rng(0)
        iq += 0.003 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
        listening = Listening()
        tune = validate_tune({"mode": "telemetry", "frequency_hz": FREQUENCY}, *FOCUS)
        self.assertEqual((tune.filter_hz, tune.sample_size), (20_000, 0))
        with ChannelTap(listening, IQCapture(CENTER, RATE, FOCUS, FOCUS)) as tap:
            listening.configure(tune, FOCUS)
            deadline = time.monotonic() + 4
            for start in range(0, len(iq), tap.count):
                while tap.queue.full():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.001)
                tap.push(iq[start:start + tap.count])
            while listening.snapshot()["telemetry_revision"] < 2:
                self.assertIsNone(listening.snapshot()["error"])
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)
        packets = listening.telemetry_log()["messages"]
        self.assertEqual([packet["id"] for packet in packets], [2, 1])
        for packet in packets:
            self.assertEqual(packet["frequency_hz"], FREQUENCY)
            self.assertEqual(packet["transmitter_id"], 0x001234)
            self.assertEqual(packet["pulse_count"], 4660)
            self.assertEqual(packet["raw_hex"], PACKET.hex(" ").upper())
