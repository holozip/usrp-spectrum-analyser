from binascii import crc_hqx
from ctypes import c_void_p
import unittest

import numpy as np

from src.spectrum.backend.demodulators.dab import available
from src.spectrum.backend.demodulators.dab.audio import StereoPcm, Superframes, firecode, load, signature
from src.spectrum.backend.demodulators.dab.coding import (
    FIC_PROFILE, TIME_DELAYS, TimeDeinterleaver, decode, eep, puncture_mask, uep,
)
from src.spectrum.backend.demodulators.dab.fic import Ensemble, crc_ok, label
from src.spectrum.backend.listening import ChannelChanged, IQCapture, Listening, Tune


class DabCodingTests(unittest.TestCase):
    def test_independent_odr_fic_vector(self):
        coded = bytes.fromhex(
            "00003b346816a003c7a877f25d1e4aa8682a1e39be82d78cc22b6bf9d1a82169c0ef1ba6"
            "e068559057c797c85cfa92e6db92ad939dfd6229751e39b90b40cd1a7cefacb4c329fd0d"
            "3857b8eb278b55ec186102554085a703bc69fd0d7a22bc22ab5d30785b6c6e6e7e6db56d"
            "8dba79291c2bc1982d89ff2f8d5a81156983c2d595afe86ea43e3352151cfd6bdef9cfa9"
            "dc9ba1869df293ea77c9fcd3fd9bd670deb36a538df29f949c977297a00985a936303c52"
            "25bbe3b9b4f7efea4b86f5a07b18227b8eb5ef72166e81a93381e51d0d4673ebae85d193"
            "f9d04a477c98abc4b3a4d1dfcac81038b98d3fa1a821681e291c1790b82c69efd8b21a34"
            "f9df59360c3f25ed5dd37ecaf8ecdd66d4b5ecce0785b67f34fecdf51187cee12d2f2ec0"
        )
        expected = bytes.fromhex(
            "0500c101002008010c002310608824040900e101070a3bf05c80ef00ff008e890b02c234"
            "01000ec235013f120801106088240c00230508c2340003ff0000e2bf08010c0023106088"
            "240508c2350004040900e101070a3bf05c80ef00ff00d528"
        )
        soft = 1.0 - 2.0 * np.unpackbits(np.frombuffer(coded, dtype=np.uint8))
        self.assertEqual(decode(soft, FIC_PROFILE), expected)
        self.assertTrue(all(crc_ok(expected[start:start + 32]) for start in (0, 32, 64)))
        damaged = expected[:29] + bytes([expected[29] ^ 1]) + expected[30:32]
        self.assertFalse(crc_ok(damaged))

    def test_all_uep_and_eep_profiles_consume_exactly_the_signalled_size(self):
        profiles = [uep(0, index) for index in range(64)]
        for option, factors in enumerate(((12, 8, 6, 4), (27, 21, 18, 15))):
            for level, factor in enumerate(factors):
                profiles.extend(eep(0, factor * count, option, level) for count in (1, 2, 10))
        for subchannel in profiles:
            mask = puncture_mask(subchannel.profile)
            self.assertEqual(mask.sum() + subchannel.padding, subchannel.size * 64, subchannel)
            self.assertEqual(len(mask), 4 * (24 * subchannel.bitrate + 6), subchannel)

    def test_interleaver_recovers_logical_frames(self):
        decoder = TimeDeinterleaver(64)
        columns = np.arange(64)
        self.assertEqual(TIME_DELAYS.tolist(), [0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15])
        for frame in range(32):
            received = (frame - TIME_DELAYS[columns % 16]) * 64 + columns
            output = decoder.push(received)
            if frame < 15:
                self.assertIsNone(output)
            else:
                np.testing.assert_array_equal(output, (frame - 15) * 64 + columns)

    def test_fig_label_and_audio_service_discovery(self):
        ensemble = Ensemble()
        ensemble.read_fib(bytes.fromhex("0500c101001005010c0088240602c235013f0e") + b"\xff")
        ensemble.read_fib(bytes.fromhex("3501c235") + b"Test Plus       " + b"\xff\x00\xff")
        self.assertEqual(ensemble.id, 0xc101)
        self.assertEqual(ensemble.stations(), [
            {"id": "C235:3", "label": "Test Plus", "subchannel": 3, "codec": "dab+",
             "primary": True, "bitrate_kbps": 48},
        ])
        self.assertEqual(label(b"\x03\x82\x24\x00", 0), "Ųéł")

    @unittest.skipUnless(load("libfec.so.0"), "libfec required for DAB+ parity")
    def test_superframe_corrects_errors_and_checks_access_unit_crc(self):
        decoder = Superframes(16)
        self.addCleanup(decoder.close)
        encode = signature(load("libfec.so.0"), "encode_rs_char", None, c_void_p, c_void_p, c_void_p)
        superframe = bytearray(220)
        superframe[2:5] = bytes.fromhex("200640")
        first_unit, second_unit = bytes(range(93)), bytes(range(118))
        superframe[5:98] = first_unit
        superframe[98:100] = (crc_hqx(first_unit, 0xffff) ^ 0xffff).to_bytes(2, "big")
        superframe[100:218] = second_unit
        superframe[:2] = firecode(superframe[2:11]).to_bytes(2, "big")
        matrix = np.zeros((2, 120), dtype=np.uint8)
        matrix[:, :110] = np.frombuffer(bytes(superframe), dtype=np.uint8).reshape(-1, 2).T
        for word in matrix:
            encode(decoder.handle, word.ctypes.data, word[110:].ctypes.data)
            word[[1, 3, 12, 54, 119]] ^= 0x7a
        encoded = matrix.T.tobytes()
        for start in range(0, 240, 48):
            result = decoder.push(encoded[start:start + 48])
        self.assertEqual(result, ((False, True, False, False), [first_unit, None]))


@unittest.skipUnless(available(), "DAB requires SciPy and Numba")
class DabReceiverTests(unittest.TestCase):
    def test_pcm_accepts_16_khz_mono_aac_core_output(self):
        pcm = StereoPcm()
        time = np.arange(1920) / 16_000
        mono = (10_000 * np.sin(2 * np.pi * 1000 * time)).astype(np.int16).reshape(-1, 1)
        output = pcm.convert(mono[:960], 16_000) + pcm.convert(mono[960:], 16_000)
        stereo = np.frombuffer(output, dtype="<i2").reshape(-1, 2)
        self.assertEqual(stereo.shape, (5760, 2))
        np.testing.assert_array_equal(stereo[:, 0], stereo[:, 1])
        np.testing.assert_array_equal(stereo, np.frombuffer(StereoPcm().convert(mono, 16_000), "<i2").reshape(-1, 2))
        self.assertEqual(np.abs(np.fft.rfft(stereo[:, 0])).argmax() * 48_000 / len(stereo), 1000)

    def test_ofdm_acquisition_with_offset_multipath_and_uneven_reads(self):
        from scipy.fft import ifft
        from src.spectrum.backend.demodulators.dab.ofdm import CARRIERS, FFT_SIZE, GUARD, NULL, REFERENCE, ModeOne

        rng = np.random.default_rng(401)
        bits = rng.integers(0, 2, (75, 3072), dtype=np.int16)
        real, imag = np.split(1 - 2 * bits, 2, axis=1)
        spectra = np.zeros((76, FFT_SIZE), dtype=np.complex64)
        spectra[0] = REFERENCE
        spectra[1:, CARRIERS] = np.cumprod((real + 1j * imag) / np.sqrt(2), axis=0) * REFERENCE[CARRIERS]
        symbols = ifft(spectra, axis=1)
        signal = np.concatenate((np.zeros(NULL), np.concatenate((symbols[:, -GUARD:], symbols), axis=1).ravel()
                                 )).astype(np.complex64)
        samples = np.tile(signal, 3)
        samples[19:] += 0.28j * samples[:-19].copy()
        samples *= np.exp(2j * np.pi * 6.27 * np.arange(len(samples)) / FFT_SIZE)
        receiver = ModeOne()
        decoded = [frame for block in np.array_split(samples[8200:], 41) for frame in receiver.push(block)]
        self.assertGreaterEqual(len(decoded), 1)
        np.testing.assert_array_equal(decoded[0] < 0, bits)
        self.assertAlmostEqual(receiver.frequency_offset, 6270, delta=15)

    def test_station_switch_invalidates_old_pcm_and_keeps_the_tune(self):
        listening = Listening(None)
        capture = IQCapture(216_928_000, 4_000_000, (214_928_000, 218_928_000), (215_000_000, 219_000_000))
        listening.set_capture(capture)
        tune = Tune(216_928_000, "dab", 1_640_000, None, 50)
        revision = listening.configure(tune, capture.focus)["revision"]
        epoch = listening.epoch
        station = {"id": "C235:4", "codec": "dab+"}
        from src.spectrum.backend.demodulators.dab.spi import StationLogo

        info = {"stations": [station], "codecs": {"dab+": True}, "selected": None,
                "now_playing": {"text": "Previous station"}}
        logo = StationLogo("old-id", "image/png", b"image", 128, 128)
        listening.publish_dab(revision, epoch, None, b"", -40, None, info, logo)
        self.assertEqual(listening.station_logo("old-id"), logo)
        with self.assertRaises(ChannelChanged):
            listening.select_dab_station(station["id"], revision - 1)
        listening.select_dab_station(station["id"], revision)
        listening.publish_dab(revision, epoch, None, bytes(8192), -40, None, info, logo)
        self.assertEqual(len(listening.frames[-1][1]), 12)
        self.assertIsNone(listening.snapshot()["dab"]["now_playing"])
        self.assertIsNone(listening.snapshot()["dab"]["station_logo"])
        self.assertIsNone(listening.station_logo("old-id"))
        self.assertEqual(listening.request, tune)
        self.assertEqual(listening.epoch, epoch)
        self.assertEqual(listening.revision, revision)
