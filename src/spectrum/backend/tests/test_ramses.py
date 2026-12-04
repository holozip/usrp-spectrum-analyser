"""RAMSES integrity and receiver-path tests using representative frame layouts."""

import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np

from src.spectrum.backend.demodulators.dsp import signal
from src.spectrum.backend.demodulators.modes import RAMSES_MODE, WIDE_IQ_RATE
from src.spectrum.backend.demodulators.ramses import decode_ramses
from src.spectrum.backend.listening import ChannelTap, IQCapture, Listening, bookmark_tune
from src.spectrum.backend.ramses_activity import RamsesActivity

# Synthetic device addresses and opaque data in the observed Jasper layouts.
DEMAND = bytes.fromhex("9C 7C 30 39 20 5B A0 00 08 0D 00 09 A1 E0 15 27 39 4B 5D 6F 81 93 A5 81")
ACTUATOR = bytes.fromhex("9C 20 5B A0 7C 30 39 3E F0 14 00 0C B2 2B 57 32 09 18 21 1A A7 BC 84 2C 00 9D 51 D6 E8 79 1D")
CLEAR_MODEL = bytes.fromhex(
    "1C 7C 30 39 FF FF FE 10 E0 26 00 00 02 FF 1F 02 FF FF FF FF FF FF FF FF 04 08 07 E0"
    " 4A 61 73 70 65 72 20 53 74 61 74 20 54 58 58 58 00 00 00 00 43"
)
MIXER = bytes.fromhex("14 30 87 07 10 30 10 01 C8 01 37 C9 01 0F CA 01 96 CB 01 0F CC 01 01 FA")
CLOCK = bytes.fromhex("14 30 87 07 31 3F 09 00 38 02 0A 12 02 01 07 EA 6B")
CLEAR_ACTUATOR = bytes.fromhex("18 34 B2 6E 34 B2 6E 3E F0 03 00 C8 FF 48")
# Received RF3 example published at ramses-rf/ramses_rf#332, comment 3476615439.
RF3_SETPOINT = bytes.fromhex("9C 07 75 1A 58 38 67 23 09 0E 00 07 03 7E 45 71 9A F9 40 C5 BD 5D FF 9D 12")


def iq_fixture(frame, offset):
    manchester = bytes.fromhex("AA A9 A6 A5 9A 99 96 95 6A 69 66 65 5A 59 56 55")
    encoded = bytes(manchester[nibble] for value in frame for nibble in (value >> 4, value & 0xF))
    serial = b"\x55" * 12 + b"\xFF\x00\x33\x55\x53" + encoded + b"\x35"
    uart = ["0" + f"{byte:08b}"[::-1] + "1" for byte in serial]
    bits = np.array([int(bit) for word in uart for bit in word])
    clock = np.arange(round(len(bits) * WIDE_IQ_RATE / 38_400)) * 38_400 / WIDE_IQ_RATE
    tones = offset + 55_000 * (2 * bits[clock.astype(int)] - 1)
    phase = np.cumsum(tones * (2 * np.pi / WIDE_IQ_RATE))
    return 0.065 * np.exp(1j * phase)


class RamsesTests(unittest.TestCase):
    def test_length_checksum_and_payload_visibility(self):
        packet = decode_ramses(DEMAND)
        self.assertEqual((packet["source"], packet["destination"], packet["verb"], packet["opcode"]),
                         ("31:012345", "08:023456", "I", "0008"))
        self.assertTrue(packet["payload_opaque"])
        self.assertEqual(packet["packet_counter"], 0xE0)
        self.assertEqual(decode_ramses(ACTUATOR)["packet_counter"], 0x2B)
        self.assertNotIn("relay_demand_percent", packet)
        self.assertIsNone(decode_ramses(DEMAND[:-1] + bytes([DEMAND[-1] ^ 1])))
        short_frame = DEMAND[:-2] + bytes([sum(DEMAND[-2:]) & 0xFF])
        self.assertIsNone(decode_ramses(short_frame))  # Valid sum, wrong length.
        model = decode_ramses(CLEAR_MODEL)
        self.assertEqual(model["device_model"], "Jasper Stat TXXX")
        self.assertNotIn("packet_counter", model)
        clear = bytes.fromhex("18 34 B2 6E 34 B2 6E 23 09 03 00 07 D0")
        packet = decode_ramses(clear + bytes([-sum(clear) & 0xFF]))
        self.assertEqual(packet["setpoints_c"], [{"zone": 0, "celsius": 20.0}])

    def test_counter_zero_and_unrecognized_opaque_layout(self):
        frame = bytearray(DEMAND)
        frame[13] = 0
        frame[-1] = (1 - sum(frame[:-1])) & 0xFF
        self.assertEqual(decode_ramses(frame)["packet_counter"], 0)
        frame[9] -= 1
        del frame[-2]
        frame[-1] = (1 - sum(frame[:-1])) & 0xFF
        self.assertNotIn("packet_counter", decode_ramses(frame))

    def test_captured_clear_and_protected_fields(self):
        mixing = decode_ramses(MIXER)
        self.assertEqual(mixing["message_name"], "Mixing valve parameters")
        self.assertEqual(mixing["decoded_payload"]["max_flow_setpoint"], 55)
        self.assertEqual(mixing["decoded_payload"]["valve_run_time"], 150)
        self.assertEqual(decode_ramses(CLOCK)["decoded_payload"]["datetime"], "2026-01-02T18:10:02")
        self.assertEqual(decode_ramses(CLEAR_ACTUATOR)["decoded_payload"]["modulation_level"], 1)
        protected = decode_ramses(RF3_SETPOINT)
        self.assertEqual((protected["payload_status"], protected["packet_sequence"], protected["packet_counter"]),
                         ("protected", 0x037E, 0x7E))
        self.assertEqual(protected["protected_prefix_hex"], "00 07 03 7E")
        self.assertNotIn("decoded_payload", protected)
        self.assertNotIn("setpoints_c", protected)

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_device_map_outlasts_burst_log_and_stays_with_its_passband(self):
        tune = bookmark_tune(dict(modulation=RAMSES_MODE, frequency_hz=868_301_000, bandwidth_hz=180_000))
        center = tune.frequency_hz
        window = (center - WIDE_IQ_RATE / 2, center + WIDE_IQ_RATE / 2)
        receiver = Listening()
        receiver.set_capture(IQCapture(center, WIDE_IQ_RATE, window, window))
        receiver.configure(tune, window)
        added = replace(tune, frequency_hz=center + 40_000)
        receiver.configure_extra(None, added, window)
        packet = decode_ramses(DEMAND)
        for _ in range(110):
            receiver.publish(receiver.revision, receiver.epoch, b"", None, False, burst_fsk=[packet])
        self.assertEqual(len(receiver.burst_fsk_log()["messages"]), 100)
        activity = receiver.ramses_map()
        devices = {row["address"]: row for row in activity["devices"]}
        self.assertEqual((activity["packet_count"], activity["links"][0]["packets"]), (110, 110))
        self.assertEqual(devices["31:012345"]["device_type"], "Jasper thermostat")
        self.assertEqual(devices["31:012345"]["transmitted"], 110)
        self.assertEqual(devices["08:023456"]["addressed"], 110)
        self.assertIsNone(devices["08:023456"]["last_transmitted_at"])
        self.assertEqual(receiver.channel(1).ramses_map()["devices"], [])
        receiver.configure(added, window)
        self.assertEqual(receiver.ramses_map()["packet_count"], 0)

    def test_device_map_expires_minutes_and_ignores_all_device_address(self):
        start = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
        activity = RamsesActivity(868_301_000, 180_000, start.isoformat())
        activity.observe({**decode_ramses(CLEAR_MODEL), "received_at": start.isoformat()}, start)
        device, = activity.snapshot(start)["devices"]
        self.assertEqual(device["device_model"], "Jasper Stat TXXX")
        self.assertEqual(device["recent_minutes"], [(int(start.timestamp()) // 60, 1)])
        future = activity.snapshot(start + timedelta(minutes=60))
        self.assertEqual(future["links"], [])
        self.assertEqual(future["devices"][0]["recent_minutes"], [])
        self.assertEqual(future["devices"][0]["first_seen"], start.isoformat())

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_bookmark_worker_receives_both_directions(self):
        center = 868_366_500
        window = (center - WIDE_IQ_RATE / 2, center + WIDE_IQ_RATE / 2)
        tune = bookmark_tune(dict(modulation=RAMSES_MODE, frequency_hz=868_301_000, bandwidth_hz=180_000))
        self.assertEqual((tune.mode, tune.filter_hz, tune.sample_size), (RAMSES_MODE, 180_000, 0))
        offset = tune.frequency_hz - center
        silence = np.zeros(round(WIDE_IQ_RATE * .04))
        iq = np.concatenate((silence, iq_fixture(DEMAND, offset), silence,
                             iq_fixture(ACTUATOR, offset), silence))
        rng = np.random.default_rng(7)
        iq += .002 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
        listening = Listening()
        with ChannelTap(listening, IQCapture(center, WIDE_IQ_RATE, window, window)) as tap:
            listening.configure(tune, window)
            deadline = time.monotonic() + 5
            for start in range(0, len(iq), tap.count):
                while tap.queue.full():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.001)
                tap.push(iq[start:start + tap.count])
                time.sleep(.008)
            while listening.snapshot()["burst_fsk_revision"] < 2:
                self.assertIsNone(listening.snapshot()["error"])
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
        packets = listening.burst_fsk_log()["messages"]
        self.assertEqual([p["opcode"] for p in packets], ["3EF0", "0008"])
        self.assertEqual(packets[0]["destination"], packets[1]["source"])
        self.assertTrue(all(p["fcs_ok"] and p["mode"] == RAMSES_MODE for p in packets))
