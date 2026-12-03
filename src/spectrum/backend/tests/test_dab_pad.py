from binascii import crc_hqx
import unittest

from src.spectrum.backend.demodulators.dab.pad import Mp2Pad, NowPlaying, XPAD_LENGTHS, aac_pad


def group(prefix, control, payload=b""):
    data = bytes((prefix, control)) + payload
    return data + (crc_hqx(data, 0xffff) ^ 0xffff).to_bytes(2, "big")


def variable(data, application=2):
    index = next(index for index, size in enumerate(XPAD_LENGTHS) if size >= len(data))
    xpad = bytes((index << 5 | application, 0)) + data.ljust(XPAD_LENGTHS[index], b"\x00")
    return b"\x20\x02", xpad[::-1], True


class DabPadTests(unittest.TestCase):
    def test_plain_fallback_then_tags_using_unicode_character_positions(self):
        decoder = NowPlaying()
        first, last = "  Zoë: ".encode(), "Café".encode()
        decoder.push(variable(group(0x40 | (len(first) - 1), 0xf0, first)))
        self.assertEqual(decoder.snapshot()["text"], "")
        decoder.push(variable(group(0x20 | (len(last) - 1), 0x10, last)))
        self.assertEqual(decoder.snapshot()["text"], "Zoë: Café")
        tags = bytes((5, 4, 2, 2, 1, 7, 3))
        decoder.push(variable(group(0x72, 0x86, tags)))
        self.assertIsNone(decoder.snapshot()["title"])
        decoder.push(variable(group(0x72, 0x06, tags)))
        self.assertEqual(decoder.snapshot(), {"text": "Zoë: Café", "title": "Café", "artist": "Zoë",
                                             "dl_plus_seen": True})
        decoder.push(variable(group(0x72, 0x03, bytes((0, 0, 0, 0)))))
        self.assertIsNone(decoder.snapshot()["title"])
        self.assertEqual(decoder.snapshot()["text"], "Zoë: Café")

    def test_short_pad_continuation_checks_crc_and_clear_display(self):
        decoder = NowPlaying()
        encoded = group(0x64, 0, b"Hello")
        decoder.push((b"\x10\x02", (b"\x02" + encoded[:3])[::-1], True))
        decoder.push((b"\x10\x00", encoded[3:7][::-1], True))
        decoder.push((b"\x10\x00", b"\0\0" + encoded[7:][::-1], True))
        self.assertEqual(decoder.snapshot()["text"], "Hello")
        broken = group(0xe4, 0, b"Wrong")[:-1] + b"\0"
        decoder.push(variable(broken))
        self.assertEqual(decoder.snapshot()["text"], "Hello")
        decoder.push(variable(group(0x71, 0)))
        self.assertEqual(decoder.snapshot()["text"], "")

    def test_variable_continuation_without_indicator_keeps_xpad_width(self):
        decoder = NowPlaying()
        encoded = group(0x6b, 0, b"Twelve bytes")
        fixed, first, _ = variable(encoded[:8])
        decoder.push((fixed, first, True))
        decoder.push((b"\x20\x00", (encoded[8:] + b"\0\0")[::-1], True))
        self.assertEqual(decoder.snapshot()["text"], "Twelve bytes")

    def test_extracts_equivalent_aac_and_mp2_pad(self):
        fixed, extended, _ = variable(group(0x63, 0, b"Jazz"))
        unit = bytes((0x81, len(extended) + 2)) + extended + fixed + b"\x02"
        self.assertIsNone(aac_pad(unit[:-2]))
        self.assertIsNone(aac_pad(b"\x01\x02\x00\x00"))
        decoder = NowPlaying()
        decoder.push(aac_pad(unit))
        self.assertEqual(decoder.snapshot()["text"], "Jazz")

        for header, size, parity in ((b"\xff\xfc\x54\x00", 240, 2), (b"\xff\xf4\x94\x00", 480, 4)):
            with self.subTest(header=header):
                extractor = Mp2Pad(80)
                packet = header + bytes(size - 6 - len(extended) - parity) + extended + bytes(parity) + fixed
                self.assertEqual(list(extractor.push(packet[:240] if size == 480 else packet[:100])), [])
                decoded = NowPlaying()
                remaining = 240 if size == 480 else 100
                for pad in extractor.push(packet[remaining:]):
                    decoded.push(pad)
                self.assertEqual(decoded.snapshot()["text"], "Jazz")
