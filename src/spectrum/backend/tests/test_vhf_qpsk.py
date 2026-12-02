from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

import numpy as np

from scripts.orbit_link_timing import read_capture
from src.spectrum.backend.demodulation import signal
from src.spectrum.backend.listening import CaptureUnavailable, ChannelTap, IQCapture, Listening, validate_tune
from src.spectrum.backend.vhf_qpsk import (
    ALTERNATE_SYNC, POINTS, QAM64_POINTS, VhfQpskDecoder, decode_alternate_64qam, decode_ethernet, decode_frame,
    decode_long_body,
    decode_orbit_mac, encode_qam64_blocks, encode_qam64_header, fit_alternate_64qam, lzo_decoder, orbit_crc8,
    orbit_peer, pilot_pairs,
)


FREQUENCY = 154_907_300
CENTER = FREQUENCY - 22_000
RATE = 240_000
FOCUS = (CENTER - 100_000, CENTER + 100_000)
SHORT = "0123012301230123012301230101210103030103010303230111113313111020110311003013111322110202"
LONG = (
    "012301230123012301230123010121010303010301030323011122122012131111030030131111311110"
    "0231120021130000001002"
)


@unittest.skipIf(signal is None, "Channel DSP requires SciPy")
class VhfQpskTests(unittest.TestCase):
    def test_channel_tap_reports_verified_frames_and_rejects_a_bad_pilot(self):
        silence = np.zeros(RATE // 40, dtype=np.complex64)
        points = np.array([1, 1j, -1, -1j])

        def burst(labels):
            return np.repeat(points[[int(label) for label in labels]], RATE // 10_000)

        bad_pilot = SHORT[:48] + "3" + SHORT[49:]
        waveform = np.concatenate((
            silence, burst(bad_pilot), silence, burst(SHORT), silence, burst(LONG),
            np.zeros(RATE * 282 // 10_000), burst(SHORT),
            np.zeros(RATE * 212 // 10_000), burst(SHORT), silence,
        ))
        phase = 1.3 + (2 * np.pi * (FREQUENCY - CENTER - 460) / RATE) * np.arange(len(waveform))
        rng = np.random.default_rng(15392)
        noisy = 0.03 * waveform * np.exp(1j * phase)
        noisy += 0.0006 * (rng.normal(size=len(noisy)) + 1j * rng.normal(size=len(noisy)))
        listening = Listening()
        tune = validate_tune({"frequency_hz": FREQUENCY, "mode": "vhf_qpsk"}, *FOCUS)
        self.assertEqual((tune.filter_hz, tune.audio_channels, tune.sample_size), (12_500, 0, 0))
        with ChannelTap(listening, IQCapture(CENTER, RATE, FOCUS, FOCUS)) as tap:
            listening.configure(tune, FOCUS)
            deadline = time.monotonic() + 4
            for start in range(0, len(noisy), tap.count):
                while tap.queue.full():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.001)
                tap.push(noisy[start:start + tap.count].astype(np.complex64))
            while listening.snapshot()["vhf_qpsk_revision"] < 4:
                self.assertIsNone(listening.snapshot()["error"])
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)
        repeated, flipped, long, short = listening.vhf_qpsk_log()["messages"]
        self.assertEqual((short["id"], long["id"]), (1, 2))
        self.assertEqual((short["marker_hex"], long["marker_hex"]), ("5F75", "A686"))
        self.assertEqual((short["symbol_count"], long["symbol_count"]), (88, 106))
        self.assertEqual((short["header_field"], long["header_field"]), (1, 0))
        self.assertEqual(short["frequency_hz"], FREQUENCY)
        self.assertTrue(short["body_code_verified"])
        self.assertEqual((short["body_block_bytes"], long["body_block_bytes"]), (2, 4))
        self.assertEqual(short["host_descriptor"], {"length_bytes": 2, "block_index": 4, "block_bytes": 2})
        self.assertEqual(long["host_descriptor"], {"length_bytes": 4, "block_index": 6, "block_bytes": 4})
        self.assertEqual(short["host_payload_hex"], "1620")
        self.assertEqual(long["host_payload_hex"], "B10182C2")
        self.assertTrue(short["mac_crc_verified"])
        self.assertEqual(short["orbit_mac"]["frame_type"], 0)
        self.assertEqual(short["orbit_peer"], {
            "carrier_frequency_hz": FREQUENCY, "peer_frequency_hz": 143_907_300, "role": "downlink",
            "peer_role": "uplink", "evidence": "observed_exchange",
        })
        self.assertEqual(long["orbit_mac"]["link_address_hex"], "82C2")
        self.assertTrue(long["mac_crc_verified"])
        self.assertEqual(long["decoded_sections"], [{"bit_count": 33, "hex": "0C802A8C7"}])
        self.assertEqual(long["long_body"], {"word_hex": "0C894", "flag": 1})
        self.assertNotIn("previous_frame_interval_ms", short)
        self.assertNotIn("header_field_relation", long)
        self.assertAlmostEqual(flipped["previous_frame_interval_ms"], 38.8, delta=0.12)
        self.assertEqual(flipped["header_field_relation"], "low_bit_flipped")
        self.assertAlmostEqual(repeated["previous_frame_interval_ms"], 30.0, delta=0.12)
        self.assertEqual(repeated["header_field_relation"], "repeated")

    def test_orbit_peer_uses_an_observed_carrier_inside_the_passband(self):
        hint = orbit_peer(143_907_800, 12_500)
        self.assertEqual((hint["role"], hint["peer_frequency_hz"]), ("uplink", FREQUENCY))
        self.assertIsNone(orbit_peer(143_919_000, 12_500))
        self.assertIsNone(orbit_peer(451_000_000, 12_500))

        listening = Listening()
        listening.set_capture(IQCapture(CENTER, RATE, FOCUS, FOCUS))
        tune = validate_tune({"frequency_hz": FREQUENCY, "mode": "vhf_qpsk"}, *FOCUS)
        listening.configure(tune, FOCUS)
        with self.assertRaises(CaptureUnavailable):
            listening.add_orbit_peer(FREQUENCY, FOCUS, 2_000_000)
        self.assertEqual(listening.snapshot()["channels"], [])

    def test_individual_orbit_channels_decode_overlaps_on_the_same_sample_clock(self):
        rate = 480_000
        center = 154_782_300
        focus = (center - 160_000, center + 160_000)
        frequencies = (center - 125_000, center, center + 125_000)
        lower, tune, upper = (validate_tune({"frequency_hz": frequency, "mode": "vhf_qpsk"}, *focus)
                              for frequency in frequencies)
        narrow = (center - 130_000, center + 160_000)
        listening = Listening()
        listening.set_capture(IQCapture(center, rate, narrow, focus))
        state = listening.configure(tune, focus)
        self.assertEqual([item["frequency_hz"] for item in state["orbit_activity"]], [center])
        with self.assertRaises(CaptureUnavailable):
            listening.configure(tune, focus, additional_channels=(lower, upper))

        rng = np.random.default_rng(2470)
        noise = rng.normal(size=(2, rate // 10))
        iq = (0.0003 * (noise[0] + 1j * noise[1])).astype(np.complex64)
        starts = (int(0.014 * rate), int(0.014 * rate) + 98, int(0.0168 * rate))
        pulse = signal.firwin(281, 10_200, fs=rate)
        for offset, start, labels in zip((-125_000, 0, 125_000), starts, (LONG, SHORT, LONG)):
            waveform = np.repeat(POINTS[[int(label) for label in labels]], rate // 10_000)
            waveform = signal.convolve(waveform, pulse, mode="same")
            phase = (2 * np.pi * (offset - 460) / rate) * np.arange(len(waveform))
            iq[start:start + len(waveform)] += 0.03 * waveform * np.exp(1j * phase)
        with ChannelTap(listening, IQCapture(center, rate, focus, focus)) as tap:
            listening.configure(tune, focus, additional_channels=(lower, upper))
            deadline = time.monotonic() + 3
            for start in range(0, len(iq), tap.count):
                while tap.queue.full():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.001)
                tap.push(iq[start:start + tap.count])
            while listening.snapshot()["vhf_qpsk_revision"] < 3:
                self.assertIsNone(listening.snapshot()["error"])
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)

        frames = sorted(listening.vhf_qpsk_log()["messages"], key=lambda frame: frame["frequency_hz"])
        self.assertEqual(tuple(frame["frequency_hz"] for frame in frames), frequencies)
        self.assertTrue(all(frame["mac_crc_verified"] for frame in frames))
        self.assertEqual(len({frame["sample_clock_start"] for frame in frames}), 1)
        times = [datetime.fromisoformat(frame["received_at"]) for frame in frames]
        for time_index in (1, 2):
            measured = (times[time_index] - times[0]).total_seconds()
            expected = (starts[time_index] - starts[0]) / rate
            self.assertAlmostEqual(measured, expected, delta=0.000065)

    def test_six_orbit_channels_use_one_clock_across_two_bands(self):
        upper_center = 154_782_300
        lower_center = upper_center - 11_000_000
        rf_center = (upper_center + lower_center) / 2 + 32_000_000 / 32_768
        rate = 32_000_000
        focus = (143_400_000, 155_200_000)
        capture = IQCapture(rf_center, rate, (rf_center - rate / 2, rf_center + rate / 2), focus)
        base_rate = 480_000
        pulse = signal.firwin(281, 10_200, fs=base_rate)
        samples = np.repeat(POINTS[[int(label) for label in LONG]], base_rate // 10_000)
        burst = signal.resample_poly(signal.convolve(samples, pulse, mode="same"), 200, 3)
        frequencies = [center + offset for center in (lower_center, upper_center) for offset in (-125_000, 0, 125_000)]
        tunes = [validate_tune({"frequency_hz": frequency, "mode": "vhf_qpsk"}, *focus)
                 for frequency in frequencies]
        tune = tunes.pop(frequencies.index(upper_center))
        self.assertEqual(tune.edges, (154_776_050, 154_788_550))
        delays = [rate * 13 // 1000 + 1770 * i for i in range(len(frequencies))]
        rng = np.random.default_rng(1925)
        iq = (0.0005 * (rng.standard_normal(rate // 20, dtype=np.float32)
                       + 1j * rng.standard_normal(rate // 20, dtype=np.float32))).astype(np.complex64)
        axis = np.arange(len(burst))
        for index, (frequency, delay) in enumerate(zip(frequencies, delays)):
            phase = 2 * np.pi * (frequency - rf_center - 460) / rate * axis
            gain = 0.005 if index < 3 else 0.009
            iq[delay:delay + len(burst)] += gain * burst * np.exp(1j * phase)

        with TemporaryDirectory() as directory:
            listening = Listening(orbit_capture_dir=Path(directory))
            with ChannelTap(listening, capture) as tap:
                am = validate_tune({"frequency_hz": 144_200_000, "mode": "am"}, *focus)
                listening.configure(am, focus)
                for carrier in (tune, *tunes):
                    state = listening.configure_extra(None, carrier, focus)
                started = listening.start_orbit_capture(state["revision"], state["orbit_generation"])
                self.assertEqual(started["orbit_capture"]["channels"], [
                    {"frequency_hz": frequency, "records": 0} for frequency in frequencies])
                for start in range(0, 2 * tap.count, tap.count):
                    tap.push(iq[start:start + tap.count])
                deadline = time.monotonic() + 4
                while True:
                    state = listening.snapshot()
                    if state["vhf_qpsk_revision"] >= 6 and state["applied_revision"] == state["revision"]:
                        break
                    self.assertIsNone(state["error"])
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.005)
            listening.orbit_recording.stop(wait=True)
            recorded = listening.snapshot()["orbit_capture"]
            self.assertEqual(recorded["channels"], [{"frequency_hz": frequency, "records": 1} for frequency in frequencies])
            self.assertEqual(recorded["records"], 6)
            self.assertEqual(sorted(record[0] for record in read_capture(listening.orbit_recording.saved_path())), frequencies)
        frames = sorted(listening.vhf_qpsk_log()["messages"], key=lambda frame: frame["frequency_hz"])
        self.assertEqual([frame["frequency_hz"] for frame in frames], frequencies)
        self.assertTrue(all(frame.get("mac_crc_verified") and frame["host_payload_hex"] == "B10182C2" for frame in frames))
        self.assertEqual(len({frame["sample_clock_start"] for frame in frames}), 1)
        times = [datetime.fromisoformat(frame["received_at"]) for frame in frames]
        for index, timestamp in enumerate(times):
            self.assertAlmostEqual((timestamp - times[0]).total_seconds(), (delays[index] - delays[0]) / rate, delta=0.000065)

    def test_long_body_checks_allow_the_independent_flag(self):
        self.assertEqual(decode_long_body(0x14C41ED8D), {"word_hex": "14C76", "flag": 0})
        self.assertEqual(decode_long_body(0x14C41ED8F), {"word_hex": "14C76", "flag": 1})
        self.assertIsNone(decode_long_body(0x14C41ED8D ^ 1))
        self.assertIsNone(decode_long_body(0x14C41ED8D ^ (1 << 20)))

    def test_alternate_sync_requires_the_observed_pilots(self):
        labels = np.concatenate((np.tile(np.arange(4), 6), ALTERNATE_SYNC, np.zeros(90, dtype=int)))
        positions = 48 + 18 * np.arange(5)[:, None] + [0, 1]
        labels[positions] = (pilot_pairs(5) + 2) % 4
        bad = labels.copy()
        bad[positions[1, 0]] = (bad[positions[1, 0]] + 1) % 4
        silence = np.zeros(4800, dtype=np.complex64)
        burst = lambda codes: signal.resample_poly(np.repeat(POINTS[codes], 24), 1, 5) * 0.03
        drifting = burst(labels)
        phase = np.maximum(np.arange(len(drifting)) * (5 / 24) - 61, 0) * 0.013
        drifting *= np.exp(1j * phase)
        samples = np.concatenate((silence, burst(bad), silence, drifting, silence))
        frames = VhfQpskDecoder().process(samples)
        self.assertEqual(len(frames), 1)
        self.assertEqual((frames[0]["phy_variant"], frames[0]["pilot_pairs"]), ("alternate_sync", 5))
        self.assertNotIn("mac_crc_verified", frames[0])
        samples = np.asarray(frames[0]["data_symbol_samples"])
        self.assertEqual(samples.shape, (64, 2))
        np.testing.assert_allclose(np.median(samples, axis=0), [-1, 0], atol=0.12)

    def test_alternate_pilot_extension_bridges_one_internal_pair(self):
        positions = 48 + 18 * np.arange(12)[:, None] + [0, 1]
        labels = np.zeros(int(positions[-1, -1]) + 3, dtype=int)
        labels[:24] = np.tile(np.arange(4), 6)
        labels[24:48] = ALTERNATE_SYNC
        labels[positions] = (pilot_pairs(12) + 2) % 4
        labels[positions[-1, 1] + 1:positions[-1, 1] + 3] = [2, 0]
        waveform = POINTS[labels]
        silence = np.zeros(4800, dtype=np.complex64)

        def receive(erased, reversed_marker=False):
            damaged = waveform.copy()
            damaged[positions[erased]] *= 0.05
            if reversed_marker:
                damaged[positions[-1, 1] + 1:positions[-1, 1] + 3] *= -1
            burst = signal.resample_poly(np.repeat(damaged, 24), 1, 5) * 0.03
            frames = VhfQpskDecoder().process(np.concatenate((silence, burst, silence)))
            self.assertEqual(len(frames), 1)
            return frames[0]

        frame = receive([3])
        self.assertEqual(frame["pilot_pairs"], 11)
        self.assertEqual(frame["unverified_pilot_pair"], 4)
        self.assertTrue(frame["end_marker_verified"])
        self.assertEqual(len(frame["data_symbol_samples"]), 176)
        self.assertNotIn("constellation_fit", frame)
        np.testing.assert_allclose(np.median(frame["data_symbol_samples"], axis=0), [-1, 0], atol=0.12)

        for erased in ([3, 7], [3, 11]):
            frame = receive(erased)
            self.assertEqual(frame["pilot_pairs"], 3)
            self.assertNotIn("unverified_pilot_pair", frame)
        frame = receive([3], reversed_marker=True)
        self.assertEqual(frame["pilot_pairs"], 3)
        self.assertNotIn("end_marker_verified", frame)

    def test_alternate_constellation_requires_eight_levels_on_each_axis(self):
        rng = np.random.default_rng(2813)
        levels = np.arange(-7, 8, 2)
        grid = (levels[:, None] + 1j * levels).ravel() / np.sqrt(98)
        sequence = rng.permutation(np.tile(grid, 3))
        sequence[-12] = grid[0]
        sequence[-11:] = grid[25]
        noise = 0.02 * (rng.normal(size=len(sequence)) + 1j * rng.normal(size=len(sequence)))
        phase = np.exp(1j * np.pi / 4)
        fit = fit_alternate_64qam((sequence + noise) * phase)
        self.assertEqual(fit["modulation"], "64-QAM")
        self.assertEqual(fit["grid_points"], 64)
        self.assertEqual(fit["trailing_equal_symbols"], 11)
        self.assertLess(fit["rms_symbol_error_pct"], 6)

        shorter_axis = np.array([-7, -3, 3, 7])
        grid16 = (shorter_axis[:, None] + 1j * shorter_axis).ravel() / np.sqrt(98)
        self.assertIsNone(fit_alternate_64qam((rng.choice(grid16, len(sequence)) + noise) * phase))

    def test_alternate_uplink_recovers_the_host_descriptor_and_mac_checksum(self):
        # Hard decisions from the independently timed uplink after one trellis correction.
        labels = bytes.fromhex(
            "2428153F3C3F27262E3536143913111703122B3E2A3D3D3D3D3D3D323D34350025041230"
            "330701291008190123200E1704070F013D033E352D1C0304161B2E23010D0C2C2F2E182B"
            "2802263A13233D363F090A3F162A021D1F000A30342A22333D122237260D0F033D353A2B"
            "29390238280D1B07001B283E3D1237091F0A11101534353C0B3C273A1D38151627352C1F"
            "1F1B2C31110515080B173C3F2E22350E38171E03371219073218202B0E08162C3B081536"
            "3F1313131313131313131313"
        )
        symbols = QAM64_POINTS[np.frombuffer(labels, dtype=np.uint8)] * np.exp(1j * np.pi / 4)
        frame = decode_alternate_64qam(symbols)
        self.assertEqual(frame["header_hex"], "62700")
        self.assertEqual(frame["host_descriptor"], {"length_bytes": 98, "block_index": 14, "block_bytes": 14})
        self.assertEqual(frame["padding_symbols"], 11)
        self.assertEqual(frame["orbit_mac"]["source_hex"], "21E4")
        self.assertEqual(frame["orbit_mac"]["next_hop_hex"], "FFFE")
        self.assertEqual(frame["orbit_mac"]["wrapper_counter"], 4235)
        self.assertTrue(frame["mac_crc_verified"])
        self.assertIsNone(decode_alternate_64qam(np.zeros_like(symbols)))

    def test_alternate_management_recovers_one_runner_up_block(self):
        # A re-encoded Device Information Update with a weak sixth body block.
        labels = bytes.fromhex(
            "220218283F3F39011F2D13130C0F12033D3F3F3D3F3F153C0E013C0C23183D3D363F3F17"
            "1200333B371F3F3C3503153C293D3F3E053821193407251A34352E280F013F3F3D3F3F3D"
            "3F3F3D3F3F3D3F3F3D3F3F3D3F3F3D3F3C3F3F3F3F3F3F3F3F3F3F3F3F3F3F3F3F3F3F35"
            "21132B3D3D3F3D3D363F3F3F3F3F3F3F2B353F3D3F3F233F3D3D3F3D3E2A2E3D3F3F3D3F"
            "3C3F3F39043424350E153F3D3D3F3D3D22123A3D3123321E090017173F3F1313"
        )
        expected = (
            "3C34FFFE95F400000000C06900D15C00063D129C5A00450C0500006E6574776F726B0000"
            "000000000000000000000000000000000000000000000095F40000000000000102000005"
            "000000029700000001EC360A98000000017E300A"
        )
        symbols = QAM64_POINTS[np.frombuffer(labels, dtype=np.uint8)]
        phase = np.exp(1j * np.pi / 4)
        clean = decode_alternate_64qam(symbols * phase)
        self.assertEqual(clean["host_payload_hex"], expected)
        self.assertNotIn("body_recovered_block", clean)

        positions = [147, 148, 150]
        symbols[positions] = 0.48 * symbols[positions] + 0.52 * QAM64_POINTS[[58, 6, 39]]
        recovered = decode_alternate_64qam(symbols * phase)
        self.assertEqual(recovered["host_payload_hex"], expected)
        self.assertEqual(recovered["body_recovered_block"], 6)
        self.assertTrue(recovered["mac_crc_verified"])
        self.assertEqual(recovered["orbit_ethernet"]["network_message_type_hex"], "05")

        symbols[62:64] = 0.46 * symbols[62:64] + 0.54 * QAM64_POINTS[36]
        self.assertIsNone(decode_alternate_64qam(symbols * phase))

    def test_alternate_protected_recovery_requires_a_recent_matching_waveform(self):
        rng = np.random.default_rng(2983)
        body = bytes.fromhex("0CFFFE1234FFFE04200000010203") + rng.bytes(93)
        packet = bytes([orbit_crc8(body)]) + body
        descriptor = int.from_bytes((16 << 11 | len(packet)).to_bytes(2, "little"), "big") << 4
        blocks = encode_qam64_blocks(np.frombuffer(packet, np.uint8).reshape(6, 18))
        labels = np.concatenate((encode_qam64_header(descriptor), blocks.ravel()))
        noise = rng.normal(size=(2, len(labels)))
        z = QAM64_POINTS[labels] * np.exp(1j * np.pi / 4) + 0.08 * (noise[0] + 1j * noise[1])
        alternate = {"phy_variant": "alternate_sync", "sync_sample": 8000, "pilot_pairs": 13,
                     "end_marker_verified": True, "data_symbol_samples": np.column_stack((z.real, z.imag)).tolist()}

        def ordinary(wire, sync):
            return {"sync_sample": sync, "mac_crc_verified": True, "host_payload_hex": wire.hex(),
                    "orbit_mac": decode_orbit_mac(wire)}

        decoder = VhfQpskDecoder()
        self.assertIsNone(decoder._recover_recent_qam64(alternate))
        changed = body[:-1] + bytes([body[-1] ^ 1])
        self.assertIsNone(decoder._recover_recent_qam64(ordinary(bytes([orbit_crc8(changed)]) + changed, 19_000)))
        recovered = decoder._recover_recent_qam64(ordinary(packet, 21_000))
        self.assertEqual(bytes.fromhex(recovered["host_payload_hex"]), packet)
        self.assertEqual(recovered["sync_sample"], 8000)
        self.assertEqual(recovered["qam64_reference_sync_sample"], 21_000)
        self.assertTrue(recovered["mac_crc_verified"])
        self.assertIsNone(decoder._recover_recent_qam64(ordinary(packet, 22_000)))

        decoder = VhfQpskDecoder()
        decoder._recover_recent_qam64(alternate)
        self.assertIsNone(decoder._recover_recent_qam64(ordinary(packet, 32_001)))

    def test_repairs_one_weak_body_symbol(self):
        symbols = np.array([int(phase) for phase in SHORT[24:]])
        original = decode_frame(symbols, 88)
        soft = POINTS[symbols].copy()
        soft[44] *= np.exp(1j * (np.pi / 4 + 0.04))
        symbols[44] = (symbols[44] + 1) % 4
        recovered = decode_frame(symbols, 88, soft)
        self.assertEqual(recovered["body_corrected_symbols"], 1)
        self.assertEqual(recovered["decoded_sections"], original["decoded_sections"])
        self.assertNotEqual(recovered["coded_body_hex"], original["coded_body_hex"])
        self.assertFalse(decode_frame(symbols, 88, POINTS[symbols])["body_code_verified"])

    def test_header_repair_requires_an_independently_verified_body(self):
        symbols = np.array([int(phase) for phase in SHORT[24:]])
        original = decode_frame(symbols, 88)
        soft = POINTS[symbols].copy()
        soft[30] *= np.exp(1j * (np.pi / 4 + 0.04))
        symbols[30] = (symbols[30] + 1) % 4
        self.assertIsNone(decode_frame(symbols, 88))
        repaired = decode_frame(symbols, 88, soft)
        self.assertEqual(repaired["header_corrected_symbols"], 1)
        self.assertEqual(repaired["host_descriptor"], original["host_descriptor"])
        self.assertEqual(repaired["host_payload_hex"], original["host_payload_hex"])
        self.assertTrue(repaired["mac_crc_verified"])
        soft[44] *= np.exp(1j * (np.pi / 4 + 0.04))
        symbols[44] = (symbols[44] + 1) % 4
        self.assertIsNone(decode_frame(symbols, 88, soft))

    def test_plain_ethernet_checks_the_802_3_length(self):
        frame = bytes.fromhex("00063D00000100063D0000020020") + bytes(32)
        self.assertEqual(decode_ethernet(bytes(9) + frame),
                         {"compression": "None", "frame_bytes": 46, "format": "IEEE 802.3",
                          "destination_mac": "00:06:3D:00:00:01", "source_mac": "00:06:3D:00:00:02"})
        self.assertIsNone(decode_ethernet(bytes(9) + frame[:-1]))
        data = bytes.fromhex("0C050000") + b"test-net".ljust(32, b"\x00") + bytes.fromhex("1234")
        frame = bytes.fromhex("00C06900D15C00063D0000020026") + data
        wrapper = bytes(4) + bytes.fromhex("1234") + bytes(3)
        network = decode_ethernet(wrapper + frame)
        self.assertEqual(network["network_name"], "test-net")
        self.assertEqual(network["network_message"], "Device information update")
        self.assertNotIn("network_name", decode_ethernet(bytes(9) + frame))

    def test_management_addresses_and_capabilities_require_complete_fields(self):
        body = bytes.fromhex("0C050000") + b"test-net".ljust(32, b"\x00")
        body += bytes.fromhex("12340000010200C00102000005000000")
        addresses = bytes.fromhex("0207000000070200C0") + bytes.fromhex("08000000086433C6")
        wrapper = bytes(4) + bytes.fromhex("1234") + bytes(3)

        def message(payload):
            return decode_ethernet(wrapper + bytes.fromhex("00C06900D15C00063D000002")
                                   + len(payload).to_bytes(2, "big") + payload)

        network = message(body + addresses)
        self.assertEqual(network["network_primary_ipv4"], "192.0.2.1")
        self.assertEqual(network["network_security_capabilities_hex"], "00000201")
        self.assertEqual(network["network_authentication"], "PSK")
        self.assertEqual(network["network_psk_mode"], "On-demand")
        self.assertEqual(network["network_rohc_contexts"], 5)
        self.assertEqual(network["network_ipv4_entries"], [
            {"vlan_id": 7, "address": "192.0.2.7"}, {"vlan_id": 8, "address": "198.51.100.8"},
        ])
        self.assertNotIn("network_ipv4_entries", message(body))
        self.assertNotIn("network_ipv4_entries", message(body + addresses[:-1]))

        subtype = body[:1] + b"\x03" + body[2:]
        seconds = 0x100000001
        reference = b"\x01\x0c\x00" + seconds.to_bytes(8, "little") + (-18000).to_bytes(4, "little", signed=True)
        network = message(subtype + addresses + reference)
        self.assertEqual(network["network_message"], "IP information update")
        self.assertEqual(network["network_time_reference"], {"unix_seconds": str(seconds), "utc_offset_seconds": -18000})
        self.assertNotIn("network_time_reference", message(subtype + addresses + reference[:-1]))
        self.assertNotIn("network_time_reference", message(body + addresses + reference))
        associated_update = body[:1] + b"\x04" + body[2:]
        self.assertEqual(message(associated_update + addresses)["network_message"], "Associated device update")
        request = message(b"\x0b\x00" + body[2:] + addresses)
        self.assertEqual(request["network_version"], 11)
        self.assertEqual(request["network_message"], "Connection request")
        self.assertNotIn("network_name", message(b"\x0b" + body[1:] + addresses))

    def test_lzo_ethernet_recovers_complete_eapol_metadata(self):
        if lzo_decoder() is None:
            self.skipTest("Ethernet decompression requires liblzo2")
        frame = (bytes.fromhex("00063D00000100063D000002888E0203007502008A00208000000000000001") + bytes(80)
                 + bytes.fromhex("0016DD14000FAC04") + bytes(16))
        # A literal LZO run followed by the end marker, with no real authentication data.
        compressed = bytes([17 + len(frame)]) + frame + bytes.fromhex("110000")
        wrapper = bytes(8) + b"\x25"
        self.assertEqual(decode_ethernet(wrapper + compressed), {
            "compression": "LZO", "frame_bytes": 135, "format": "Ethernet II", "ethertype_hex": "888E",
            "destination_mac": "00:06:3D:00:00:01", "source_mac": "00:06:3D:00:00:02",
            "eapol_key": {"version": 2, "body_bytes": 117, "pairwise_message": 1, "replay_counter": "9223372036854775809",
                          "descriptor_version": 2, "key_information_hex": "008A", "key_length_bytes": 32,
                          "key_ack": True, "key_mic": False, "key_data_encrypted": False, "key_data_bytes": 22,
                          "key_data_element": "PMKID", "mic_populated": False},
        })
        self.assertIsNone(decode_ethernet(wrapper + compressed[:-1]))
        # Encrypted data must not be interpreted as an element, even if the bytes match its prefix.
        encrypted = frame[:19] + b"\x13\xca" + frame[21:]
        key = decode_ethernet(bytes(9) + encrypted)["eapol_key"]
        self.assertTrue(key["key_mic"])
        self.assertTrue(key["key_data_encrypted"])
        self.assertEqual(key["pairwise_message"], 3)
        self.assertNotIn("key_data_element", key)
        bad_length = frame[:111] + b"\x00\x15" + frame[113:]
        key = decode_ethernet(bytes(9) + bad_length)["eapol_key"]
        self.assertNotIn("key_data_bytes", key)
        self.assertNotIn("key_data_element", key)
        message4 = (frame[:14] + bytes.fromhex("0203005F02028A00000000000000000003") + bytes(64)
                    + b"\x11" * 16 + b"\x00\x00")
        key = decode_ethernet(bytes(9) + message4)["eapol_key"]
        self.assertEqual(key["pairwise_message"], 4)
        self.assertTrue(key["mic_populated"])
        self.assertFalse(key["key_mic"])
        self.assertEqual(key["key_data_bytes"], 0)
        empty_mic = message4[:95] + bytes(18)
        self.assertNotIn("pairwise_message", decode_ethernet(bytes(9) + empty_mic)["eapol_key"])

    def test_orbit_mac_rejects_a_corrupted_byte(self):
        self.assertIsNotNone(decode_orbit_mac(bytes.fromhex("B10182C2")))
        self.assertIsNone(decode_orbit_mac(bytes.fromhex("B10182C3")))
        request = bytes.fromhex("021234")
        self.assertEqual(decode_orbit_mac(bytes([orbit_crc8(request)]) + request),
                         {"frame_type": 2, "control_hex": "02", "kind": "Remote transmit request",
                          "link_address_hex": "1234"})
        for control, parity in ((0x20, False), (0x60, True)):
            body = bytes([control])
            self.assertEqual(decode_orbit_mac(bytes([orbit_crc8(body)]) + body)["poll_cycle_bit"], parity)

    def test_orbit_data_reports_a_counter_in_the_observed_wrapper(self):
        body = bytes.fromhex("0CFFFE1234FFFE04200000010203") + bytes(19)
        mac = decode_orbit_mac(bytes([orbit_crc8(body)]) + body)
        self.assertEqual(mac["wrapper_type_hex"], "04")
        self.assertEqual(mac["payload_protection"], "AES-CCM")
        self.assertEqual(mac["wrapper_counter"], 0x10203)
        self.assertEqual(mac["ciphertext_bytes"], 11)
        self.assertEqual(mac["authentication_tag_bytes"], 8)
        self.assertEqual((mac["source_hex"], mac["next_hop_hex"]), ("FFFE", "1234"))
        self.assertEqual(mac["direction"], "AP origin")

        body = bytes.fromhex("0C1234FFFE123405200000000008") + bytes(22)
        mac = decode_orbit_mac(bytes([orbit_crc8(body)]) + body)
        self.assertEqual(mac["direction"], "Remote to AP")
        self.assertEqual(mac["payload_protection"], "AES-CCM")
        self.assertEqual(mac["payload_compression"], "LZO")
        self.assertEqual(mac["wrapper_counter"], 8)
        self.assertEqual(mac["ciphertext_bytes"], 14)
        changed = body[:7] + b"\x45" + body[8:]
        mac = decode_orbit_mac(bytes([orbit_crc8(changed)]) + changed)
        self.assertEqual(mac["wrapper_type_hex"], "45")
        self.assertEqual(mac["payload_protection"], "AES-CCM")
        self.assertEqual(mac["payload_compression"], "LZO")

    def test_orbit_aggregate_reports_each_child_when_the_lengths_match(self):
        first = bytes.fromhex("FFFE04200000000001") + bytes(22)
        second = bytes.fromhex("FFFE05800000000002") + bytes(29)
        body = bytes.fromhex("0CFFFE1234FFFE02010400")
        body += len(first).to_bytes(2, "little") + len(second).to_bytes(2, "little") + first + second

        def decode(frame):
            return decode_orbit_mac(bytes([orbit_crc8(frame)]) + frame)

        mac = decode(body)
        self.assertEqual(mac["wrapper_type_hex"], "02")
        self.assertEqual(mac["aggregate_children"], [
            {"size_bytes": 31, "wrapper_type_hex": "04", "payload_protection": "AES-CCM",
             "wrapper_counter": 1, "ciphertext_bytes": 14, "authentication_tag_bytes": 8},
            {"size_bytes": 38, "wrapper_type_hex": "05", "payload_protection": "AES-CCM", "payload_compression": "LZO",
             "wrapper_counter": 2, "ciphertext_bytes": 21, "authentication_tag_bytes": 8},
        ])
        self.assertNotIn("payload_protection", mac)
        self.assertNotIn("aggregate_children", decode(body[:-1]))
        self.assertNotIn("aggregate_children", decode(body + b"\x00"))
        self.assertNotIn("aggregate_children", decode(body[:9] + b"\x05" + body[10:]))
