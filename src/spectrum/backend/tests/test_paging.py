import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

import numpy as np

from src.spectrum.backend.demodulation import signal
from src.spectrum.backend.listening import ChannelTap, IQCapture, Listening, PagingUnavailable, bookmark_tune
from src.spectrum.backend.paging import PAGING_RATE, find_multimon, parse_page


PAGING_BIN = Path(__file__).resolve().parents[4] / "build/paging/bin"
FREQUENCY = 153_350_000
CENTER = FREQUENCY - 23_000
FOCUS = (CENTER - 50_000, CENTER + 50_000)
RATE = 192_000


def pager_tune():
    return bookmark_tune({"modulation": "POCSAG / FLEX", "frequency_hz": FREQUENCY, "bandwidth_hz": None})


class PagingTests(unittest.TestCase):
    def test_normalizes_pages_and_ignores_decoder_statistics(self):
        self.assertEqual(parse_page(b'{"demod_name":"POCSAG512","address":4,"function":0,"numeric":"00123"}'),
                         {"protocol": "POCSAG", "baud": 512, "address": 4, "function": 0,
                          "kind": "numeric", "text": "00123"})
        self.assertEqual(parse_page(b'{"baud":1600,"capcode":23456,"msg_type":"tone_only"}'),
                         {"protocol": "FLEX", "baud": 1600, "address": 23456, "kind": "tone_only", "text": ""})
        self.assertIsNone(parse_page(b'{"baud":1600,"msg_type":"bch_stats","bch_uncorr":0}'))
        self.assertIsNone(parse_page(b"invalid JSON"))

    def test_missing_dependency_and_stale_page(self):
        capture = IQCapture(CENTER, RATE, FOCUS, FOCUS)
        listening = Listening()
        listening.set_capture(capture)
        with self.assertRaises(PagingUnavailable):
            listening.configure(pager_tune(), FOCUS)
        self.assertIsNone(listening.snapshot()["settings"])

        listening = Listening("multimon-ng")
        listening.set_capture(capture)
        state = listening.configure(pager_tune(), FOCUS)
        self.assertEqual(state["audio_channels"], 0)
        session = state["revision"], state["audio_epoch"]
        listening.publish_pages(*session, [{"text": str(n)} for n in range(102)])
        listening.configure(None, FOCUS)
        listening.publish_pages(*session, [{"text": "stale"}])
        messages = listening.paging_log()["messages"]
        self.assertEqual([page["id"] for page in messages], list(range(102, 2, -1)))

    @unittest.skipIf(signal is None, "Channel DSP requires SciPy")
    def test_streams_generated_pocsag_and_flex_through_fm_channel(self):
        decoder = find_multimon(PAGING_BIN / "multimon-ng")
        generator = PAGING_BIN / "gen-ng"
        if not (decoder and generator.is_file()):
            self.skipTest("Run make paging-setup to build the decoder and signal generator")
        cases = [
            ("POCSAG", baud, 12344, ["-P", f"Pager test {baud}", "-A", "12344", "-B", str(baud)])
            for baud in (512, 1200, 2400)
        ] + [("FLEX", 1600, 23456, ["-f", "Pager test 1600", "-F", "23456"])]
        for protocol, baud, address, args in cases:
            with self.subTest(protocol=protocol, baud=baud), TemporaryDirectory() as directory:
                raw = Path(directory) / "page.raw"
                subprocess.run([generator, "-t", "raw", *args, raw], check=True, capture_output=True)
                audio = np.fromfile(raw, dtype=np.int16).astype(np.float32) / 32768
                audio = np.pad(audio, (PAGING_RATE // 10, PAGING_RATE // 4))
                # Turn the synthetic discriminator samples into an offset RF carrier.
                grid = np.arange(int(len(audio) * RATE / PAGING_RATE)) * (PAGING_RATE / RATE)
                deviations = np.interp(grid, np.arange(len(audio)), audio) * 9000
                offset = FREQUENCY - CENTER
                phase = np.cumsum((2 * np.pi / RATE) * (offset + deviations))
                iq = (0.06 * np.exp(1j * phase)).astype(np.complex64)
                listening = Listening(decoder)
                with ChannelTap(listening, IQCapture(CENTER, RATE, FOCUS, FOCUS)) as tap:
                    listening.configure(pager_tune(), FOCUS)
                    deadline = time.monotonic() + 4
                    for start in range(0, len(iq) - tap.count + 1, tap.count):
                        while tap.queue.full():
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(0.001)
                        tap.push(iq[start:start + tap.count])
                        time.sleep(0.005)
                    deadline = time.monotonic() + 3
                    while not listening.paging_log()["messages"]:
                        self.assertIsNone(listening.snapshot()["error"])
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                message, = listening.paging_log()["messages"]
                self.assertEqual((message["protocol"], message["baud"], message["address"]), (protocol, baud, address))
                self.assertEqual(message["frequency_hz"], FREQUENCY)
                self.assertTrue(message["text"].startswith(f"Pager test {baud}"), message["text"])
