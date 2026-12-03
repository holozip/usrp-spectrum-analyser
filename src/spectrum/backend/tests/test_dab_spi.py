from base64 import b64decode
from binascii import crc_hqx
from hashlib import sha256
import unittest

from src.spectrum.backend.demodulators.dab.coding import eep
from src.spectrum.backend.demodulators.dab.fic import Ensemble
from src.spectrum.backend.demodulators.dab.spi import SpiChannel, spi_references


PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")
NAME = b"https://example.invalid/opaque-name"
BEARER = (0xce15, 0xc22b, 0)


def element(tag, payload):
    size = len(payload)
    length = bytes((size,)) if size < 254 else b"\xfe" + size.to_bytes(2, "big")
    return bytes((tag,)) + length + payload


def service_info(bearer=bytes.fromhex("40e1ce15c22b")):
    media = element(0x2b, element(0x82, NAME) + element(0x83, b"\x02"))
    service = element(0x28, element(0x29, element(0x80, bearer)) + element(0x13, media))
    return element(3, element(0x26, element(0x80, b"\xe1\xce\x15") + service + element(0x16, bytes(260))))


def entry(identity, name, body, kind, subtype):
    extension = bytes((0xcc, len(name) + 1, 0xf0)) + name
    core = len(body) << 28 | (7 + len(extension)) << 15 | kind << 9 | subtype
    return identity.to_bytes(2, "big") + core.to_bytes(7, "big") + extension


def directory(document_id, logo_id, document):
    entries = entry(document_id, b"si", document, 7, 0) + entry(logo_id, NAME, PNG, 2, 3)
    return (13 + len(entries)).to_bytes(4, "big") + b"\0\x02" + bytes(7) + entries


def checked(data):
    return data + (crc_hqx(data, 0xffff) ^ 0xffff).to_bytes(2, "big")


def group(kind, identity, data, number=0, last=True):
    return checked(bytes((0x70 + kind, 0)) + (number | (0x8000 if last else 0)).to_bytes(2, "big")
                   + b"\x12" + identity.to_bytes(2, "big") + len(data).to_bytes(2, "big") + data)


def packets(data):
    pieces = [data[index:index + 19] for index in range(0, len(data), 19)]
    for index, piece in enumerate(pieces):
        flags = ((index % 4) << 4) | (8 if index == 0 else 0) | (4 if index == len(pieces) - 1 else 0)
        yield checked(bytes((flags, 1, len(piece))) + piece.ljust(19, b"\0"))


class DabSpiTests(unittest.TestCase):
    def test_fic_points_to_the_packet_service_and_audio_bearer(self):
        ensemble = Ensemble()
        for fig in ("00ce150000", "01f800880c2c0c880c", "02c22b01002e", "22e1cce65e01c006",
                    "0300103cf801", "2de1cce65e0100e101"):
            data = bytes.fromhex(fig)
            ensemble.read_fib(bytes((len(data),)) + data + b"\xff")
        self.assertEqual(ensemble.station_bearer("C22B:11"), BEARER)
        channels = ensemble.spi_channels()
        self.assertEqual(list(channels), [(62, 1)])
        self.assertEqual(channels[(62, 1)].bitrate, 16)

    def test_logo_requires_directory_service_info_matching_bearer_and_complete_image(self):
        document = service_info()
        channel = SpiChannel(eep(0, 12, 0, 2), 1)
        listing = directory(0x10, 0x11, document)
        for part in (group(6, 0x20, listing[39:], number=1), group(6, 0x20, listing[:39], last=False)):
            for packet in packets(part):
                channel.read(packet)
        for packet in packets(group(4, 0x11, PNG)):
            channel.read(packet)
        self.assertIsNone(channel.carousel.logo(BEARER))
        for packet in packets(group(4, 0x10, document)):
            channel.read(packet)
        logo = channel.carousel.logo(BEARER)
        self.assertEqual((logo.id, logo.mime, logo.body), (sha256(PNG).hexdigest(), "image/png", PNG))
        self.assertIsNone(channel.carousel.logo((0xce16, 0xc22b, 0)))
        self.assertIsNone(channel.carousel.logo((0xce15, 0xc22b, 1)))
        self.assertIsNone(channel.carousel.logo((0xce15, 0xc221, 0)))

    def test_bad_packet_crc_does_not_publish_and_new_directory_expires_old_logo(self):
        document = service_info()
        channel = SpiChannel(eep(0, 12, 0, 2), 1)
        channel.carousel.push(group(6, 0x20, directory(0x10, 0x11, document)))
        channel.carousel.push(group(4, 0x10, document))
        block = list(packets(group(4, 0x11, PNG)))
        block[1] = block[1][:-1] + bytes((block[1][-1] ^ 1,))
        for packet in block:
            channel.read(packet)
        self.assertIsNone(channel.carousel.logo(BEARER))
        channel.carousel.push(group(4, 0x11, PNG))
        self.assertIsNotNone(channel.carousel.logo(BEARER))
        channel.carousel.push(group(6, 0x21, directory(0x10, 0x12, document)))
        self.assertIsNone(channel.carousel.logo(BEARER))

    def test_spi_uses_the_exact_content_name_not_a_url_or_filename_guess(self):
        self.assertEqual(spi_references(service_info()), {BEARER: [NAME.decode()]})
        self.assertEqual(spi_references(service_info(bytes.fromhex("50e1ce150000c22b"))), {})
