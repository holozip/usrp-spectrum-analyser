"""Receive the RAMSES frames observed on the Honeywell 868 MHz link."""

from collections import deque

import numpy as np

from .dsp import signal
from .modes import WIDE_IQ_RATE
from .ramses_payloads import decode_clear_payload, message_name

RATE = WIDE_IQ_RATE
_AIR_HEADER = "33 55 53"
_ADDRESS_SLOTS = ((0, 1, 2), (2,), (0, 2), (0, 1))
_VERBS = ("RQ", "I", "W", "RP")
_VERB_NAMES = {"RQ": "Request", "I": "Inform", "W": "Write", "RP": "Reply"}
# Jasper captures and public DT4R/evohome RF3 captures share this four-byte prefix.
# Only label it for combinations seen in checksum-verified samples or reported RF3 logs.
_SEQUENCE_LAYOUTS = {
    ("I", "0008"): (13,), ("I", "1100"): (19,), ("I", "3EF0"): (20,),
    ("RQ", "3EF1"): (12,), ("RP", "3EF1"): (18,),
    ("I", "0009"): (14,), ("W", "0009"): (14,),
    ("I", "1060"): (14,), ("I", "30C9"): (14,), ("I", "2349"): (24,),
    ("RQ", "2309"): (12,), ("I", "2309"): (14,), ("RP", "2309"): (14,), ("W", "2309"): (14,),
    ("RQ", "0016"): (11, 12), ("RP", "0016"): (11,), ("RQ", "3220"): (16,),
}
_UART_HEADER = b"".join(("0" + f"{byte:08b}"[::-1] + "1").encode()
                        for byte in bytes.fromhex(_AIR_HEADER))
_MANCHESTER = {0x5: 3, 0x6: 2, 0x9: 1, 0xA: 0}
_INVERT_BITS = bytes.maketrans(b"01", b"10")
_UNAVAILABLE_TEMPERATURES = {0x31FF, 0x7EFF, 0x7FFF}


def decode_ramses(frame):
    """Read addresses and opcode, and decode known clear-text fields."""
    if len(frame) < 8 or frame[0] & 0x40:
        return None
    header = frame[0]
    opaque = bool(header & 0x80)
    # The observed high-header-bit Honeywell frames sum to one. Ordinary
    # RAMSES-II frames sum to zero with the check byte included.
    if (sum(frame) & 0xFF) != int(opaque):
        return None
    address_slots = _ADDRESS_SLOTS[(header >> 2) & 3]
    address_end = 1 + 3 * len(address_slots)
    code_start = address_end + (header & 3).bit_count()
    if len(frame) < code_start + 4 or len(frame) != code_start + 4 + frame[code_start + 2]:
        return None

    addresses = [None, None, None]
    for index, slot in enumerate(address_slots):
        start = 1 + 3 * index
        word = int.from_bytes(frame[start:start + 3], "big")
        addresses[slot] = f"{word >> 18:02}:{word & 0x3FFFF:06}"
    source = addresses[0] or addresses[2]
    destination = addresses[1] or (addresses[2] if addresses[2] != source else None)
    verb = _VERBS[(header >> 4) & 3]
    opcode = frame[code_start:code_start + 2].hex().upper()
    payload = frame[code_start + 3:-1]
    record = {
        "air_header": _AIR_HEADER, "ramses_variant": "Honeywell opaque" if opaque else "RAMSES-II",
        "frame_header": f"{header:02X}", "header_parameters_hex": frame[address_end:code_start].hex(" ").upper(),
        "verb": verb, "verb_name": _VERB_NAMES[verb], "opcode": opcode, "message_name": message_name(opcode, verb),
        "source": source, "destination": destination, "addresses": addresses,
        "payload_opaque": opaque, "payload_bytes": len(payload), "payload_hex": payload.hex(" ").upper(),
        "fcs": f"{frame[-1]:02X}", "fcs_kind": "checksum", "fcs_ok": True,
        "checksum_sum": int(opaque), "raw_hex": frame.hex(" ").upper(),
    }
    if opaque:
        record["payload_status"] = "protected"
        if len(payload) in _SEQUENCE_LAYOUTS.get((verb, opcode), ()) and payload[0] == 0:
            record["packet_counter"] = payload[3]
            record["packet_sequence"] = int.from_bytes(payload[2:4], "big")
            record["protected_prefix_hex"] = payload[:4].hex(" ").upper()
            record["protected_body_hex"] = payload[4:].hex(" ").upper()
        return record

    if opcode in ("2309", "30C9") and verb != "RQ" and payload and len(payload) % 3 == 0:
        readings = []
        for i in range(0, len(payload), 3):
            word = payload[i + 1:i + 3]
            if int.from_bytes(word, "big") not in _UNAVAILABLE_TEMPERATURES:
                readings.append({"zone": payload[i], "celsius": int.from_bytes(word, "big", signed=True) / 100})
        record["setpoints_c" if opcode == "2309" else "temperatures_c"] = readings
    elif opcode == "0008" and verb != "RQ" and len(payload) == 2 and payload[1] <= 200:
        record["relay_demand_percent"] = payload[1] / 2
    elif opcode == "10E0" and len(payload) > 18:
        model = payload[18:].split(b"\x00", 1)[0]
        if model and all(32 <= byte <= 126 for byte in model):
            record["device_model"] = model.decode("ascii")
    fields, decoder = decode_clear_payload(opcode, verb, addresses, payload)
    if fields:
        record.update(decoded_payload=fields, payload_decoder=decoder,
                      payload_status="decoded")
    elif any(key in record for key in ("setpoints_c", "temperatures_c", "relay_demand_percent", "device_model")):
        record["payload_status"] = "decoded"
    elif verb == "RQ" and record["message_name"] != "Unknown message" and payload in (b"\0", b"\0\0"):
        record["payload_status"] = "request"
    else:
        record["payload_status"] = "raw"
    return record


def _read_frame(bits, start):
    """Unwrap 8N1 UART characters and the two Manchester nibbles per byte."""
    frame = bytearray()
    first = None
    for index in range(start, len(bits) - 9, 10):
        if bits[index] != ord("0") or bits[index + 9] != ord("1"):
            return None
        char = int(bits[index + 1:index + 9][::-1], 2)
        if char == 0x35:
            return decode_ramses(frame) if first is None else None
        hi, lo = _MANCHESTER.get(char >> 4), _MANCHESTER.get(char & 0xF)
        if hi is None or lo is None:
            return None
        nibble = (hi << 2) | lo
        if first is None:
            first = nibble
        else:
            frame.append(first << 4 | nibble)
            first = None
    return None


class RamsesDecoder:
    """Find Honeywell packets in a stream of 480 kS/s complex channel samples."""

    def __init__(self):
        self.window = RATE // 1_000
        self.window_taper = np.hanning(self.window).astype(np.float32)
        bins = np.fft.fftfreq(self.window, 1 / RATE)
        # The lower FSK tone separates these bursts from the adjacent
        # 868.3665 MHz channel even when their upper tones overlap.
        self.gate_bins = (bins >= -76_000) & (bins <= -20_000)
        self.filters = [signal.butter(5, cutoff, fs=RATE, output="sos").astype(np.float32)
                        for cutoff in (76_000, 91_000, 63_000)]
        self.remainder = np.empty(0, dtype=np.complex64)
        self.preroll = deque(maxlen=5)
        self.burst = []
        self.floor = None
        self.quiet = 0

    def process(self, samples):
        samples = np.concatenate((self.remainder, samples))
        end = len(samples) // self.window * self.window
        self.remainder = samples[end:].copy()
        windows = samples[:end].reshape(-1, self.window)
        if not len(windows):
            return []
        spectrum = np.fft.fft(windows * self.window_taper, axis=1)[:, self.gate_bins]
        powers = np.mean(np.abs(spectrum) ** 2, axis=1)
        if self.floor is None:
            self.floor = max(float(np.percentile(powers, 20)), 1e-14)
        packets = []
        for window, power in zip(windows, powers):
            active = power > 3.8 * self.floor
            if self.burst or active:
                if not self.burst:
                    self.burst.extend(self.preroll)
                self.burst.append(window.copy())
                self.quiet = 0 if active else self.quiet + 1
                if self.quiet >= 3 or len(self.burst) >= 170:
                    packets.extend(self._flush())
                    if active:
                        self.floor = max(float(power), 1e-14)
            else:
                self.floor = max(.97 * self.floor + .03 * float(power), 1e-14)
            self.preroll.append(window.copy())
        return packets

    def finish(self):
        """Flush the buffered burst at the end of an IQ recording."""
        tail = self.remainder
        self.remainder = np.empty(0, dtype=np.complex64)
        return self._flush(tail)

    def _flush(self, tail=None):
        if self.burst and tail is not None:
            self.burst.append(tail)
        samples = np.concatenate(self.burst) if len(self.burst) >= 6 else None
        self.burst.clear()
        self.quiet = 0
        return self._decode(samples) if samples is not None else []

    def _decode(self, samples):
        found = []
        grid = np.arange(len(samples))
        for band in self.filters:
            wave = signal.sosfiltfilt(band, samples)
            phase = np.unwrap(np.angle(wave).astype(np.float64))
            for baud in (38_400, 38_700, 38_250, 38_550, 38_850):
                period = RATE / baud
                half = .34 * period
                for step in np.arange(0, period, period / 9):
                    centers = np.arange(12 + step, len(samples) - 12, period)
                    tones = (np.interp(centers + half, grid, phase) - np.interp(centers - half, grid, phase))
                    tones *= RATE / (4 * np.pi * half)
                    for offset in (0, -8_500, 8_500, -16_000, 16_000):
                        bits = ((tones > offset).astype(np.uint8) + ord("0")).tobytes()
                        for inverted, stream in ((False, bits), (True, bits.translate(_INVERT_BITS))):
                            start = stream.find(_UART_HEADER)
                            while start >= 0:
                                position = centers[start]
                                if all(abs(previous - position) > 20 * period for previous, _ in found):
                                    packet = _read_frame(stream, start + len(_UART_HEADER))
                                    if packet is not None:
                                        header_tones = tones[start:start + len(_UART_HEADER)]
                                        low, high = np.percentile(header_tones, (25, 75))
                                        packet.update(spectral_inversion=inverted,
                                                      carrier_offset_hz=round(float((low + high) / 2)))
                                        found.append((position, packet))
                                start = stream.find(_UART_HEADER, start + 1)
        return [packet for _, packet in sorted(found, key=lambda frame: frame[0])]
