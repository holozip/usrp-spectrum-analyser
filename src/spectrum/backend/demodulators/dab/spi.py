"""Packet-mode MOT and SPI service logos (EN 301 234 and TS 102 371)."""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256

from .coding import TimeDeinterleaver
from .fic import crc_ok


DIRECTORY_LIMIT = 8192
SI_LIMIT = 16_384
IMAGE_LIMIT = 256 * 1024
CACHE_LIMIT = 2 * 1024 * 1024
GROUP_LIMIT = 8224


@dataclass(frozen=True)
class StationLogo:
    id: str
    mime: str
    body: bytes
    width: int
    height: int

    def snapshot(self):
        return {"id": self.id, "width": self.width, "height": self.height}


def image_dimensions(body, mime):
    if mime == "image/png":
        if body.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR") and len(body) >= 45:
            return int.from_bytes(body[16:20], "big"), int.from_bytes(body[20:24], "big")
    elif body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9"):
        offset = 2
        while offset + 4 <= len(body) and body[offset] == 255:
            marker = body[offset + 1]
            if marker == 255:
                offset += 1
                continue
            size = int.from_bytes(body[offset + 2:offset + 4], "big")
            if size < 2 or offset + size + 2 > len(body) or marker in (0xd9, 0xda):
                break
            if marker in (0xc0, 0xc1, 0xc2) and size >= 8:
                return int.from_bytes(body[offset + 7:offset + 9], "big"), int.from_bytes(body[offset + 5:offset + 7], "big")
            offset += 2 + size
    return 0, 0


def tlv(data):
    offset = 0
    while offset + 2 <= len(data):
        tag, size = data[offset:offset + 2]
        offset += 2
        if size >= 254:
            width = size - 252
            if offset + width > len(data):
                return
            size = int.from_bytes(data[offset:offset + width], "big")
            offset += width
        if offset + size > len(data):
            return
        yield tag, data[offset:offset + size]
        offset += size


def spi_references(data):
    references = {}
    for tag, document in tlv(data):
        if tag != 3:
            continue
        services = []
        for kind, field in tlv(document):
            if kind == 0x26:
                services.extend(value for child, value in tlv(field) if child == 0x28)
            elif kind == 0x28:
                services.append(field)
        for service in services:
            bearers, names = [], []
            for kind, field in tlv(service):
                if kind == 0x29:
                    for attr, value in tlv(field):
                        if attr == 0x80 and len(value) == 6 and value[0] & 0x70 == 0x40:
                            bearers.append((int.from_bytes(value[2:4], "big"), int.from_bytes(value[4:6], "big"),
                                            value[0] & 15))
                elif kind == 0x13:
                    for child, media in tlv(field):
                        if child != 0x2b:
                            continue
                        fields = dict(tlv(media))
                        if fields.get(0x83) not in (b"\x02", b"\x04", b"\x06"):
                            continue
                        try:
                            filename = fields.get(0x82, b"").decode("utf-8")
                        except UnicodeDecodeError:
                            continue
                        if filename:
                            names.append(filename)
            for bearer in bearers:
                references.setdefault(bearer, []).extend(names)
    return references


def content_name(header):
    offset = 7
    while offset < len(header):
        tag = header[offset]
        offset += 1
        indicator, parameter = divmod(tag, 64)
        if indicator == 3:
            if offset == len(header):
                return None
            size = header[offset]
            offset += 1
            if size & 128:
                if offset == len(header):
                    return None
                size = ((size & 127) << 8) | header[offset]
                offset += 1
        else:
            size = (0, 1, 4)[indicator]
        if offset + size > len(header):
            return None
        if parameter == 12 and size > 1:
            try:
                return header[offset + 1:offset + size].decode("utf-8")
            except UnicodeDecodeError:
                return None
        offset += size
    return None


def mot_directory(data):
    if len(data) < 13 or int.from_bytes(data[:4], "big") != len(data):
        return None
    count = int.from_bytes(data[4:6], "big")
    offset = 13 + int.from_bytes(data[11:13], "big")
    entries = {}
    for _ in range(count):
        if offset + 9 > len(data):
            return None
        identity = int.from_bytes(data[offset:offset + 2], "big")
        offset += 2
        core = int.from_bytes(data[offset:offset + 7], "big")
        size, header_size = core >> 28, (core >> 15) & 8191
        kind, subtype = (core >> 9) & 63, core & 511
        end = offset + header_size
        if header_size < 7 or end > len(data):
            return None
        if (kind == 7 and subtype == 0 and 0 < size <= SI_LIMIT
                or kind == 2 and subtype in (1, 3) and 0 < size <= IMAGE_LIMIT):
            name = content_name(data[offset:end])
            if name:
                entries[identity] = (name, size, kind, subtype)
        offset = end
    return entries if offset == len(data) else None


class Segments:
    def __init__(self, size):
        self.size = size
        self.parts = {}
        self.total = 0
        self.last = None

    def push(self, number, last, payload):
        if (number >= self.size or (self.last is not None and number > self.last)
                or number in self.parts):
            return None
        self.total += len(payload)
        if self.total > self.size:
            self.parts.clear()
            return None
        self.parts[number] = payload
        if last:
            self.last = number
        if self.last is not None and len(self.parts) == self.last + 1:
            if all(index in self.parts for index in range(self.last + 1)):
                return b"".join(self.parts[index] for index in range(self.last + 1))
        return None


class MotCarousel:
    def __init__(self):
        self.directory_id = None
        self.directory = {}
        self.directory_parts = None
        self.partial = OrderedDict()
        self.documents = {}
        self.images = OrderedDict()
        self.image_bytes = 0
        self.references = {}

    def push(self, group):
        if len(group) < 11 or group[0] & 0x70 != 0x70 or not crc_ok(group):
            return
        kind = group[0] & 15
        if kind not in (4, 6):
            return
        offset = 4 if group[0] & 128 else 2
        if len(group) < offset + 9:
            return
        segment = int.from_bytes(group[offset:offset + 2], "big")
        access = group[offset + 2]
        identity = int.from_bytes(group[offset + 3:offset + 5], "big")
        offset += 3 + (access & 15)
        if access & 31 < 18 or offset + 4 > len(group):
            return
        size = int.from_bytes(group[offset:offset + 2], "big") & 8191
        if not size or offset + size + 4 != len(group):
            return
        number, last = segment & 32767, bool(segment & 32768)
        payload = group[offset + 2:-2]
        if kind == 6:
            if identity == self.directory_id:
                return
            if self.directory_parts is None or self.directory_parts[0] != identity:
                self.directory_parts = (identity, Segments(DIRECTORY_LIMIT))
            directory = self.directory_parts[1].push(number, last, payload)
            if directory is not None:
                self.directory_parts = None
                entries = mot_directory(directory)
                if entries is not None:
                    self.update_directory(identity, entries)
        elif identity in self.directory and identity not in self.documents and identity not in self.images:
            entry = self.directory[identity]
            if identity not in self.partial:
                if len(self.partial) >= 8:
                    self.partial.popitem(last=False)
                self.partial[identity] = Segments(entry[1])
            body = self.partial[identity].push(number, last, payload)
            if body is not None:
                del self.partial[identity]
                if len(body) == entry[1]:
                    self.save(identity, entry, body)

    def update_directory(self, identity, entries):
        self.directory_id = identity
        for key in self.directory.keys() - entries.keys() | {
                key for key in entries if entries[key] != self.directory.get(key)}:
            self.partial.pop(key, None)
            self.documents.pop(key, None)
            logo = self.images.pop(key, None)
            if logo:
                self.image_bytes -= len(logo.body)
        self.directory = entries
        self.update_references()

    def update_references(self):
        self.references = {}
        for document in self.documents.values():
            for bearer, names in document.items():
                self.references.setdefault(bearer, set()).update(names)

    def save(self, identity, entry, body):
        _, _, kind, subtype = entry
        if kind == 7:
            self.documents[identity] = spi_references(body)
            self.update_references()
            return
        mime = "image/png" if subtype == 3 else "image/jpeg"
        width, height = image_dimensions(body, mime)
        if not 0 < width <= 2048 or not 0 < height <= 2048:
            return
        while self.image_bytes + len(body) > CACHE_LIMIT:
            _, old = self.images.popitem(last=False)
            self.image_bytes -= len(old.body)
        self.images[identity] = StationLogo(sha256(body).hexdigest(), mime, body, width, height)
        self.image_bytes += len(body)

    def logo(self, bearer):
        names = self.references.get(bearer)
        if not names:
            return None
        candidates = [logo for key, logo in self.images.items() if self.directory[key][0] in names]
        return max(candidates, key=lambda logo: (logo.width == logo.height and logo.width >= 96,
                                                 min(logo.width, logo.height)), default=None)


class SpiChannel:
    def __init__(self, tune, address):
        self.tune, self.address = tune, address
        self.interleaver = TimeDeinterleaver(tune.size * 64)
        self.carousel = MotCarousel()
        self.pending = None
        self.sequence = None

    def push(self, cif):
        start, stop = self.tune.start * 64, (self.tune.start + self.tune.size) * 64
        soft = self.interleaver.push(cif[start:stop])
        if soft is not None:
            self.read(self.tune.decode(soft))

    def read(self, frame):
        offset = 0
        while offset + 24 <= len(frame):
            flags, low, length = frame[offset:offset + 3]
            size = 24 * (1 + (flags >> 6))
            packet = frame[offset:offset + size]
            offset += size
            if len(packet) != size:
                self.pending = None
                break
            if (flags & 3) * 256 + low != self.address:
                continue
            if length > size - 5 or not crc_ok(packet):
                self.pending = None
                continue
            sequence = (flags >> 4) & 3
            if flags & 8:
                self.pending = bytearray()
            elif self.sequence is None or sequence != (self.sequence + 1) % 4:
                self.pending = None
            self.sequence = sequence
            if self.pending is not None:
                self.pending.extend(packet[3:3 + length])
                if len(self.pending) > GROUP_LIMIT:
                    self.pending = None
                elif flags & 4:
                    self.carousel.push(self.pending)
                    self.pending = None
