"""CRC-verified ensemble and audio service discovery."""
from binascii import crc_hqx

from .coding import FIC_PROFILE, decode, eep, uep


EBU = (
    "áàéèíìóòúùÑÇŞß¡Ÿâäêëîïôöûüñçşğıÿ"
    "ĶŅ©ĢĞěňőŐ€£$ĀĒĪŪķņĻģļİńűŰ¿ľ°āēīū"
    "ÁÀÉÈÍÌÓÒÚÙŘČŠŽÐĿÂÄÊËÎÏÔÖÛÜřčšžđŀ"
    "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŤðãåæœŵýõøþŋŕćśźťħ"
)
EBU_LOW = "\x00ĘĮŲĂĖĎȘȚĊ\x00\x00ĠĹŻŃąęįųăėďșțċŇĚġĺż\x00"
EBU_ASCII = {0x24: "ł", 0x5c: "Ů", 0x5e: "Ł", 0x60: "Ą", 0x7b: "«",
             0x7c: "ů", 0x7d: "»", 0x7e: "Ľ", 0x7f: "Ħ"}


def crc_ok(block):
    return (crc_hqx(block[:-2], 0xffff) ^ 0xffff) == int.from_bytes(block[-2:], "big")


def decode_text(raw, charset, *, dynamic=False):
    if charset == 15:
        return raw.decode("utf-8", "replace")
    if charset == 6:
        return raw.decode("utf-16-be", "replace")
    if charset != 0:
        return ""
    controls = {10: "\n", 11: "\x0b", 31: "\x1f"} if dynamic else {}
    return "".join(controls.get(value, EBU[value - 128] if value >= 128 else
                                EBU_ASCII.get(value, chr(value)) if value >= 32 else EBU_LOW[value])
                   for value in raw)


def label(raw, charset):
    return decode_text(raw, charset).replace("\x00", "").strip()


class Ensemble:
    def __init__(self):
        self.id = None
        self.name = ""
        self.subchannels = {}
        self.components = {}
        self.labels = {}
        self.packet_services = {}
        self.packet_components = {}
        self.component_ids = {}
        self.spi_services = set()
        self.valid_fibs = 0

    def read(self, soft):
        valid = 0
        for codeword in soft.reshape(4, 2304):
            data = decode(codeword, FIC_PROFILE)
            for offset in (0, 32, 64):
                fib = data[offset:offset + 32]
                if crc_ok(fib):
                    self.read_fib(fib[:30])
                    valid += 1
        self.valid_fibs += valid
        return valid

    def read_fib(self, data):
        offset = 0
        while offset < len(data):
            header = data[offset]
            kind, length = header >> 5, header & 31
            stop = offset + 1 + length
            if header == 0xff or not length or stop > len(data):
                break
            fig = data[offset + 1:stop]
            if kind == 0 and not fig[0] & 0xc0:
                extension = fig[0] & 31
                if extension == 0 and len(fig) >= 5:
                    identity = int.from_bytes(fig[1:3], "big")
                    if self.id is not None and identity != self.id:
                        self.__init__()
                    self.id = identity
                elif extension == 1:
                    self.read_subchannels(fig[1:])
                elif extension == 2:
                    self.read_components(fig[1:], 4 if fig[0] & 32 else 2)
                elif extension == 3:
                    self.read_packet_components(fig[1:])
                elif extension in (8, 13):
                    id_size = 4 if fig[0] & 32 else 2
                    if extension == 8:
                        self.read_component_ids(fig[1:], id_size)
                    else:
                        self.read_applications(fig[1:], id_size)
            elif kind == 1 and len(fig) >= 21 and not fig[0] & 8:
                extension = fig[0] & 7
                identity = int.from_bytes(fig[1:3], "big")
                name = label(fig[3:19], fig[0] >> 4)
                if extension == 0 and (self.id is None or self.id == identity):
                    self.id = identity
                    self.name = name
                elif extension == 1:
                    self.labels[identity] = name
            offset = stop

    def read_subchannels(self, data):
        offset = 0
        while offset + 3 <= len(data):
            first, second, third = data[offset:offset + 3]
            identity = first >> 2
            start = ((first & 3) << 8) | second
            offset += 3
            if third & 128:
                if offset >= len(data):
                    break
                size = ((third & 3) << 8) | data[offset]
                subchannel = eep(start, size, (third >> 4) & 7, (third >> 2) & 3)
                offset += 1
            else:
                subchannel = None if third & 64 else uep(start, third & 63)
            if subchannel and subchannel.start + subchannel.size <= 864:
                self.subchannels[identity] = subchannel
            else:
                self.subchannels.pop(identity, None)

    def read_components(self, data, id_size):
        offset = 0
        while offset + id_size < len(data):
            service = int.from_bytes(data[offset:offset + id_size], "big")
            count = data[offset + id_size] & 15
            offset += id_size + 1
            if offset + 2 * count > len(data):
                break
            components = {}
            packets = {}
            for _ in range(count):
                first, second = data[offset:offset + 2]
                offset += 2
                if first in (0, 63) and not second & 1:
                    components[second >> 2] = ("dab+" if first == 63 else "dab", bool(second & 2))
                elif first >> 6 == 3 and not second & 1:
                    packets[((first & 63) << 6) | (second >> 2)] = bool(second & 2)
            self.components[service] = components
            self.packet_services[service] = packets

    def read_packet_components(self, data):
        offset = 0
        while offset + 5 <= len(data):
            descriptor = data[offset:offset + 5]
            component = int.from_bytes(descriptor[:2], "big") >> 4
            address = int.from_bytes(descriptor[3:5], "big")
            if descriptor[1] & 1 or descriptor[2] != 60 or not address & 1023:
                self.packet_components.pop(component, None)
            else:
                self.packet_components[component] = (address >> 10, address & 1023)
            offset += 7 if descriptor[1] & 1 else 5

    def read_component_ids(self, data, id_size):
        offset = 0
        while offset + id_size + 2 <= len(data):
            service = int.from_bytes(data[offset:offset + id_size], "big")
            flags, component = data[offset + id_size:offset + id_size + 2]
            offset += id_size + 2
            packet = bool(component & 128)
            if packet and offset >= len(data):
                return
            identity = ((component & 15) << 8) | data[offset] if packet else component & 63
            offset += packet + bool(flags & 128)
            if offset > len(data):
                return
            self.component_ids[(service, packet, identity)] = flags & 15

    def read_applications(self, data, id_size):
        offset = 0
        while offset + id_size < len(data):
            service = int.from_bytes(data[offset:offset + id_size], "big")
            component, count = divmod(data[offset + id_size], 16)
            offset += id_size + 1
            spi = False
            for _ in range(count):
                if offset + 2 > len(data):
                    return
                application, length = divmod(int.from_bytes(data[offset:offset + 2], "big"), 32)
                offset += 2 + length
                if offset > len(data):
                    return
                spi |= application == 7
            key = (service, component)
            if spi:
                self.spi_services.add(key)
            else:
                self.spi_services.discard(key)

    def spi_channels(self):
        channels = {}
        for service, packets in self.packet_services.items():
            for component, primary in packets.items():
                short_id = 0 if primary else self.component_ids.get((service, True, component))
                if (service, short_id) in self.spi_services and component in self.packet_components:
                    subchannel, address = self.packet_components[component]
                    tune = self.subchannels.get(subchannel)
                    if tune and tune.bitrate <= 128:
                        channels[(subchannel, address)] = tune
        return channels

    def station_bearer(self, station):
        if not station or self.id is None:
            return None
        service, subchannel = station.split(":")
        service, subchannel = int(service, 16), int(subchannel)
        component = self.components.get(service, {}).get(subchannel)
        if component is None:
            return None
        short_id = 0 if component[1] else self.component_ids.get((service, False, subchannel))
        return (self.id, service, short_id) if short_id is not None else None

    def stations(self):
        return sorted([
            {"id": f"{service:04X}:{subchannel}", "label": self.labels.get(service) or f"{service:04X}",
             "subchannel": subchannel, "codec": codec, "primary": primary,
             "bitrate_kbps": self.subchannels[subchannel].bitrate}
            for service, components in self.components.items()
            for subchannel, (codec, primary) in components.items() if subchannel in self.subchannels
        ], key=lambda station: (not station["primary"], station["label"].casefold(), station["id"]))
