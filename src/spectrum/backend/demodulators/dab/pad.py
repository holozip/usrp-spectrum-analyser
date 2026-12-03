"""Programme Associated Data framing for DAB MP2 and DAB+ AAC."""
from .fic import crc_ok, decode_text


XPAD_LENGTHS = (4, 6, 8, 12, 16, 24, 32, 48)
MP2_BITRATES = {
    3: (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
}
ITEM_TITLE = 1
ITEM_ARTIST = 4


def aac_pad(unit):
    if unit is None or len(unit) < 2 or unit[0] >> 5 != 4:
        return None
    size = unit[1]
    if not 2 <= size <= 198 or 2 + size > len(unit):
        return None
    return unit[size:size + 2], unit[2:size], True


class Mp2Pad:
    def __init__(self, bitrate):
        self.bitrate = bitrate
        self.pending = b""

    def push(self, block):
        self.pending += block
        while len(self.pending) >= 4:
            sync, header, config, mode = self.pending[:4]
            version = (header >> 3) & 3
            if (sync != 255 or header & 0xe6 != 0xe4 or version not in MP2_BITRATES
                    or config & 0x0e != 4 or MP2_BITRATES[version][config >> 4] != self.bitrate):
                self.pending = self.pending[1:]
                continue
            size = self.bitrate * (3 if version == 3 else 6)
            if len(self.pending) < size:
                return
            frame, self.pending = self.pending[:size], self.pending[size:]
            channels = 1 if mode >> 6 == 3 else 2
            parity = 4 if version == 2 or self.bitrate >= 56 * channels else 2
            yield frame[-2:], frame[4:-2 - parity], False


def display_text(text):
    return " ".join(text.replace("\x00", "").replace("\x1f", "").replace("\x0b", " ").split())


class Segments:
    def __init__(self):
        self.clear()

    def clear(self):
        self.parts = None

    def push(self, toggle, first, last, index, attribute, payload):
        if first:
            self.parts = [payload]
            self.toggle, self.attribute = toggle, attribute
        elif self.parts is not None and toggle == self.toggle and len(self.parts) == index and index < 8:
            self.parts.append(payload)
        else:
            self.clear()
        if last and self.parts is not None:
            data = b"".join(self.parts)
            self.clear()
            return self.attribute, data
        return None


class NowPlaying:
    def __init__(self):
        self.text = Segments()
        self.command = Segments()
        self.label = None
        self.toggle = None
        self.title = self.artist = None
        self.dl_plus_seen = False
        self.item_toggle = None
        self.group = None
        self.follow = None

    def gap(self):
        self.group = self.follow = None
        self.text.clear()
        self.command.clear()

    def push(self, pad):
        previous, self.follow = self.follow, None
        if pad is None:
            return
        fixed, extended, exact = pad
        mode = fixed[0] >> 4
        if mode not in (1, 2) or not extended:
            return
        extended = extended[-196:][::-1]
        offset = 0
        indicators = []
        if fixed[1] & 2:
            for _ in range(1 if mode == 1 else 4):
                if offset >= len(extended):
                    return
                indicator = extended[offset]
                offset += 1
                application = indicator & 31
                if not application:
                    break
                indicators.append((application, 3 if mode == 1 else XPAD_LENGTHS[indicator >> 5]))
        elif previous and previous[0] == mode:
            indicators = [(3, previous[1])]
        stop = offset + sum(size for _, size in indicators)
        if not indicators or stop > len(extended) or (exact and stop != len(extended)):
            return
        if indicators[-1][0] in (2, 3):
            self.follow = (mode, 4 if mode == 1 else stop)
        for application, size in indicators:
            if application in (2, 3):
                self.read_group(application == 2, extended[offset:offset + size])
            offset += size

    def read_group(self, first, data):
        if first:
            self.group = bytearray()
        if self.group is None:
            return
        self.group.extend(data)
        if len(self.group) < 2:
            return
        prefix, control = self.group[:2]
        is_command = bool(prefix & 16)
        value = prefix & 15
        if is_command and value not in (1, 2):
            self.group = None
            return
        size = (0 if value == 1 else (control & 15) + 1) if is_command else value + 1
        if len(self.group) < size + 4:
            return
        group, self.group = self.group[:size + 4], None
        if not crc_ok(group):
            return
        toggle, first, last = bool(prefix & 128), bool(prefix & 64), bool(prefix & 32)
        index = (control >> 4) & 7
        payload = group[2:-2]
        if not is_command:
            if first and toggle != self.toggle:
                self.title = self.artist = None
                self.command.clear()
            message = self.text.push(toggle, first, last, index, control >> 4, payload)
            if message is not None:
                charset, raw = message
                label = decode_text(raw, charset, dynamic=True)
                if (toggle, label) != (self.toggle, self.label):
                    self.title = self.artist = None
                    self.command.clear()
                self.label, self.toggle = label, toggle
            return
        if value == 1:
            self.label = self.toggle = self.title = self.artist = None
            self.text.clear()
            self.command.clear()
            return
        link = bool(control & 128)
        if self.label is None or link != self.toggle or self.text.parts is not None:
            self.command.clear()
            return
        command = self.command.push(toggle, first, last, index, link, payload)
        if command is not None:
            self.read_tags(command[1])

    def read_tags(self, data):
        flags = data[0]
        count = (flags & 3) + 1
        if flags >> 4 or len(data) < 1 + 3 * count:
            return
        self.dl_plus_seen = True
        item_toggle = bool(flags & 8)
        if item_toggle != self.item_toggle or not flags & 4:
            self.title = self.artist = None
        self.item_toggle = item_toggle
        if not flags & 4:
            return
        for offset in range(1, 1 + 3 * count, 3):
            kind, start, length = data[offset:offset + 3]
            end = start + length + 1
            if end > len(self.label):
                continue
            value = display_text(self.label[start:end]) or None
            if kind == ITEM_TITLE:
                self.title = value
            elif kind == ITEM_ARTIST:
                self.artist = value

    def snapshot(self):
        return {"text": display_text(self.label or ""), "title": self.title, "artist": self.artist,
                "dl_plus_seen": self.dl_plus_seen}
