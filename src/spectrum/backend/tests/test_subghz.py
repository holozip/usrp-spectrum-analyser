"""CRC and channel-worker regressions using synthetic sub-GHz packets."""

import time
import unittest

import numpy as np

from src.spectrum.backend.demodulators.channel import ChannelDemodulator
from src.spectrum.backend.demodulators.dsp import signal
from src.spectrum.backend.demodulators.modes import SLOW_FSK_MODE, ZIGBEE_MODE
from src.spectrum.backend.demodulators.subghz import BurstFskDecoder, RATE, crc16_8005, decode_slow_fsk, decode_zigbee
from src.spectrum.backend.listening import ChannelTap, IQCapture, Listening, bookmark_tune

ZIGBEE_AIR = bytes.fromhex(
    "8D 61 23 98 3E 67 B7 AE BC 07 70 22 2C D4 A0 D5 76 E8 37 6D 60 BB E3 CD 75"
    " D2 0B FA 58 A6 B0 19 95 93 F6 92 6F 8B 90 AA 72 52 C1 5E E2 3F 09 0D 7B 84"
)
SLOW_FRAME = bytes.fromhex("0D 12 34 05 A1 B2 C3 D4 E5 F6 01 23 45 67 EC 0E")
ZIGBEE_TUNE = bookmark_tune(dict(modulation=ZIGBEE_MODE, frequency_hz=866_248_000, bandwidth_hz=200_000))
SLOW_TUNE = bookmark_tune(dict(modulation=SLOW_FSK_MODE, frequency_hz=866_265_000, bandwidth_hz=120_000))
CENTER = 866_250_000
WINDOW = (CENTER - RATE / 2, CENTER + RATE / 2)


def corrupt(frame):
    return frame[:-1] + bytes([frame[-1] ^ 1])


def with_crc(data):
    return data + crc16_8005(data).to_bytes(2, "big")


def burst(frame, tune, inverted=False):
    zigbee = tune.mode == ZIGBEE_MODE
    preamble = b"\xAA" * (8 if zigbee else 11)
    header = bytes.fromhex("904E 1832" if zigbee else "2DD4")
    bits = np.unpackbits(np.frombuffer(preamble + header + frame, dtype=np.uint8))
    baud = 100_000 if zigbee else 4_800
    clock = np.arange(round(len(bits) * RATE / baud)) * baud / RATE
    deviation = 35_000 if zigbee else 43_000
    tones = deviation * (2 * bits[clock.astype(int)].astype(float) - 1)
    if zigbee:
        shape = signal.windows.gaussian(13, std=1.3)
        tones = np.convolve(tones, shape / shape.sum(), mode="same")
    carrier = tune.frequency_hz - CENTER + 2_100
    phase = np.cumsum((carrier + (-tones if inverted else tones)) * (2 * np.pi / RATE))
    return .065 * np.exp(1j * phase)


class BurstFskTests(unittest.TestCase):
    def test_frames_require_a_valid_fcs(self):
        self.assertEqual(crc16_8005(b"123456789"), 0xFEE8)
        slow = decode_slow_fsk(SLOW_FRAME)
        self.assertEqual((slow["fcs"], slow["prefix"]), ("EC0E", "1234"))
        self.assertEqual(slow["payload_bytes"], 13)
        self.assertEqual(decode_slow_fsk(with_crc(b"\x01\xAB"))["prefix"], "AB")
        self.assertEqual(decode_slow_fsk(with_crc(b"\0"))["prefix"], "")
        self.assertIsNone(decode_slow_fsk(corrupt(SLOW_FRAME)))
        self.assertIsNone(decode_slow_fsk(SLOW_FRAME[:-1]))
        self.assertIsNone(decode_slow_fsk(with_crc(b"\x0c" + SLOW_FRAME[1:-2])))

        zigbee = decode_zigbee(0x1832, ZIGBEE_AIR)
        self.assertEqual((zigbee["fcs"], zigbee["pan"], zigbee["nwk_originator"]),
                         ("3DC3", "BEEF", "02:00:00:00:00:00:00:01"))
        self.assertIsNone(decode_zigbee(0x1832, corrupt(ZIGBEE_AIR)))
        self.assertIsNone(decode_zigbee(0x1833, ZIGBEE_AIR))
        self.assertIsNone(decode_zigbee(0x1032, ZIGBEE_AIR))

    def test_slow_fsk_annotates_observed_report_and_reply_layouts(self):
        cases = (
            ("0D 98 1C 04 42 BF 6D BF 8F 57 C3 F6 41 01 85 43",
             ("report", "04", "42 BF 6D BF 8F 57 C3 F6", "41", "01")),
            ("0D 49 ED 07 0B 3C DC 8A 5D 92 04 69 41 15 BB 9C",
             ("reply", "07", "0B 3C DC 8A 5D 92 04 69", "41", "15")),
            ("0C 02 4F 07 00 6E F0 CE 13 98 31 71 02 3E 18",
             ("reply", "07", "00 6E F0 CE 13 98 31 71", "02", None)),
        )
        for frame, expected in cases:
            with self.subTest(frame=frame):
                record = decode_slow_fsk(bytes.fromhex(frame))
                self.assertEqual(tuple(record.get(key) for key in
                                       ("packet_role", "message_type", "body_hex", "slot_byte", "extension_byte")),
                                 expected)
        self.assertNotIn("packet_role", decode_slow_fsk(SLOW_FRAME))

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_bookmark_modes_decode_across_worker_blocks(self):
        self.assertEqual((ZIGBEE_TUNE.mode, ZIGBEE_TUNE.filter_hz, ZIGBEE_TUNE.sample_size),
                         (ZIGBEE_MODE, 200_000, 0))
        self.assertEqual((SLOW_TUNE.mode, SLOW_TUNE.filter_hz, SLOW_TUNE.sample_size),
                         (SLOW_FSK_MODE, 120_000, 0))
        silence = np.zeros(round(RATE * .031))
        iq = np.concatenate((silence, burst(corrupt(ZIGBEE_AIR), ZIGBEE_TUNE),
                             silence, burst(ZIGBEE_AIR, ZIGBEE_TUNE, inverted=True),
                             silence, burst(corrupt(SLOW_FRAME), SLOW_TUNE),
                             silence, burst(SLOW_FRAME, SLOW_TUNE),
                             silence, burst(SLOW_FRAME, SLOW_TUNE), silence))
        rng = np.random.default_rng(7)
        iq += .0014 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
        listening = Listening()
        with ChannelTap(listening, IQCapture(CENTER, RATE, WINDOW, WINDOW)) as tap:
            listening.configure(ZIGBEE_TUNE, WINDOW)
            listening.configure_extra(None, SLOW_TUNE, WINDOW)
            deadline = time.monotonic() + 5
            for start in range(0, len(iq), tap.count):
                while tap.queue.full():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.001)
                tap.push(iq[start:start + tap.count])
                # Keep the producer below the workers' bounded queues.
                time.sleep(.008)
            while listening.snapshot()["burst_fsk_revision"] < 3:
                snapshot = listening.snapshot()
                self.assertIsNone(snapshot["error"])
                self.assertIsNone(snapshot["channels"][0]["error"])
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
        packets = listening.burst_fsk_log()["messages"]
        self.assertCountEqual(
            [(p["mode"], p["frequency_hz"], p["spectral_inversion"], p["fcs"]) for p in packets],
            [(ZIGBEE_MODE, ZIGBEE_TUNE.frequency_hz, True, "3DC3"),
             (SLOW_FSK_MODE, SLOW_TUNE.frequency_hz, False, "EC0E"),
             (SLOW_FSK_MODE, SLOW_TUNE.frequency_hz, False, "EC0E")],
        )
        self.assertTrue(all(p["fcs_ok"] for p in packets))

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_slow_fsk_variable_lengths_survive_stream_chunking(self):
        shorter = with_crc(b"\x0c" + SLOW_FRAME[1:13])
        empty = with_crc(b"\x00")
        one_byte = with_crc(b"\x01\xAB")
        longer = with_crc(bytes([255]) + bytes(range(255)))
        silence = np.zeros(round(RATE * .014))
        iq = np.concatenate((silence, burst(shorter, SLOW_TUNE), silence,
                             burst(empty, SLOW_TUNE), np.zeros(RATE // 1000),
                             burst(one_byte, SLOW_TUNE), silence,
                             burst(longer, SLOW_TUNE, inverted=True), silence))
        rng = np.random.default_rng(23)
        iq += .001 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
        dsp = ChannelDemodulator(RATE, SLOW_TUNE.frequency_hz - CENTER, SLOW_TUNE.mode, SLOW_TUNE.filter_hz, 50)
        decoder = BurstFskDecoder(SLOW_TUNE.mode)
        packets = []
        for start in range(0, len(iq), 8_173):
            packets.extend(decoder.process(dsp.process(iq[start:start + 8_173])[0]))
        self.assertEqual([(p["payload_bytes"], p["spectral_inversion"]) for p in packets],
                         [(12, False), (0, False), (1, False), (255, True)])
        self.assertEqual([bytes.fromhex(p["raw_hex"]) for p in packets], [shorter, empty, one_byte, longer])

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_slow_fsk_recovers_a_weak_off_center_frame(self):
        silence = np.zeros(round(RATE * .028))
        iq = np.concatenate((silence, burst(SLOW_FRAME, SLOW_TUNE), silence))
        target_offset = 18_000
        original_offset = SLOW_TUNE.frequency_hz - CENTER
        time_axis = np.arange(len(iq)) / RATE
        iq *= np.exp(2j * np.pi * (target_offset - original_offset) * time_axis)
        rng = np.random.default_rng(2)
        iq += .036 * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq)))
        band = signal.butter(5, 75_000, fs=RATE, output="sos")
        iq = signal.sosfiltfilt(band, iq).astype(np.complex64)

        decoder = BurstFskDecoder(SLOW_FSK_MODE)
        step = RATE // 50
        packets = []
        for start in range(0, len(iq), step):
            packets.extend(decoder.process(iq[start:start + step]))
        packets.extend(decoder.finish())
        self.assertEqual([bytes.fromhex(packet["raw_hex"]) for packet in packets], [SLOW_FRAME])
