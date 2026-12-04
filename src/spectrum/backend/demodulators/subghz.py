"""Receive the GB Smart Energy PHY and the observed 2DD4 FSK frames."""

from binascii import crc_hqx
from collections import deque
from functools import lru_cache

import numpy as np

from .dsp import signal
from .modes import FSK_2000_MODE, SLOW_FSK_MODE, WIDE_IQ_RATE, ZIGBEE_MODE

RATE = WIDE_IQ_RATE
BIT_REVERSE = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))
ZIGBEE_SYNC = b"1001000001001110"
SLOW_FSK_SYNC = b"0010110111010100"
FLIP_BITS = bytes.maketrans(b"01", b"10")
MAX_ZIGBEE_PSDU = 0x7FF
SLOW_FSK_OVERHEAD_BYTES = 3  # One length byte and the two-byte CRC.
MAX_SLOW_FSK_FRAME_BYTES = 0xFF + SLOW_FSK_OVERHEAD_BYTES
SLOW_FSK_PACKET_ROLES = {0x04: "report", 0x07: "reply", 0x08: "report"}
FSK_2000_FRAME_BYTES = 10
FSK_2000_PACKET_ROLES = {0x05: "report", 0x0A: "report", 0x65: "reply", 0x6A: "reply"}


@lru_cache(maxsize=1)
def _pn9_mask():
    result = bytearray()
    state = 0x1FF
    for _ in range(MAX_ZIGBEE_PSDU):
        byte = 0
        for _ in range(8):
            feedback = (state ^ (state >> 5)) & 1
            state = (state >> 1) | (feedback << 8)
            byte = (byte << 1) | feedback
        result.append(byte)
    return bytes(result)


def crc16_8005(data):
    """Non-reflected 0x8005 with zero initial and final XOR values."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) & 0xFFFF) ^ (0x8005 if crc & 0x8000 else 0)
    return crc


def _hex(data):
    return data.hex(" ").upper()


def decode_zigbee(phr, psdu):
    """Check the observed uncoded, whitened, 16-bit-FCS GB profile."""
    length = phr & MAX_ZIGBEE_PSDU
    if phr & 0xF800 != 0x1800 or length < 5 or len(psdu) != length:
        return None
    data = bytes(value ^ mask for value, mask in zip(psdu, _pn9_mask()))
    fcs = int.from_bytes(data[-2:], "big")
    if crc_hqx(data[:-2], 0) != fcs:
        return None
    mac = data.translate(BIT_REVERSE)
    control = int.from_bytes(mac[:2], "little")
    record = {
        "sync": "904E", "phr": f"{phr:04X}", "psdu_bytes": length,
        "fcs": f"{fcs:04X}", "fcs_ok": True, "raw_hex": _hex(mac),
        "mac_frame_control": f"{control:04X}", "frame_type": control & 7,
    }

    # This is the short-address, PAN-compressed data layout in the captures.
    if control == 0x8841 and length >= 11:
        record.update(mac_sequence=mac[2], pan=f"{int.from_bytes(mac[3:5], 'little'):04X}",
                      destination=f"{int.from_bytes(mac[5:7], 'little'):04X}",
                      source=f"{int.from_bytes(mac[7:9], 'little'):04X}")
        nwk = mac[9:-2]
        if len(nwk) >= 8 and nwk[0] & 0x3F == 0x09:
            record.update(nwk_destination=f"{int.from_bytes(nwk[2:4], 'little'):04X}",
                          nwk_source=f"{int.from_bytes(nwk[4:6], 'little'):04X}",
                          nwk_radius=nwk[6], nwk_sequence=nwk[7], nwk_secured=bool(nwk[1] & 2))
            if len(nwk) >= 16 and nwk[1] & 0x18 == 0x10:
                record["nwk_originator"] = nwk[8:16][::-1].hex(":")
    return record


def decode_slow_fsk(frame):
    """Check the length and CRC of an observed 2DD4 frame."""
    if len(frame) < SLOW_FSK_OVERHEAD_BYTES or len(frame) != frame[0] + SLOW_FSK_OVERHEAD_BYTES:
        return None
    fcs = int.from_bytes(frame[-2:], "big")
    if crc16_8005(frame[:-2]) != fcs:
        return None
    payload = frame[1:-2]
    record = {
        "sync": "2DD4", "fcs": f"{fcs:04X}", "fcs_ok": True, "raw_hex": _hex(frame),
        "payload_bytes": len(payload), "payload_hex": _hex(payload), "prefix": payload[:2].hex().upper(),
    }
    # Annotate the observed report/reply layout while accepting other CRC-valid frames.
    if len(payload) in (0x0C, 0x0D):
        message_type = payload[2]
        role = SLOW_FSK_PACKET_ROLES.get(message_type)
        if role is not None and (len(payload) == 0x0D or role == "reply"):
            record.update(packet_role=role, message_type=f"{message_type:02X}",
                          body_hex=_hex(payload[3:11]), slot_byte=f"{payload[11]:02X}")
            if len(payload) == 0x0D:
                record["extension_byte"] = f"{payload[12]:02X}"
    return record


def decode_fsk_2000(frame):
    """Check the fixed-size frame observed on 868.365 MHz."""
    if len(frame) != FSK_2000_FRAME_BYTES or frame[-1] != ((sum(frame[:-1]) & 0xFF) ^ 0xD3):
        return None
    payload = frame[:-1]
    record = {
        "sync": "2DD4", "fcs": f"{frame[-1]:02X}", "fcs_ok": True, "raw_hex": _hex(frame),
        "fcs_kind": "checksum",
        "payload_bytes": len(payload), "payload_hex": _hex(payload), "prefix": payload[:2].hex().upper(),
        "message_type": f"{payload[2]:02X}", "body_hex": _hex(payload[3:]),
    }
    role = FSK_2000_PACKET_ROLES.get(payload[2])
    if role is not None:
        record["packet_role"] = role
    # The units are inferred from the observed reports for this layout.
    if role == "report":
        record.update(
            estimated_battery_voltage_v=int.from_bytes(payload[3:5], "big") / 100,
            estimated_temperature_c=int.from_bytes(payload[5:7], "big") / 10,
        )
    return record


def _slice_frame(bits, begin, mode):
    start = begin + 16
    if mode == ZIGBEE_MODE:
        if len(bits) < start + 16:
            return None
        phr = int(bits[start:start + 16], 2)
        if phr & 0xF800 != 0x1800:
            return None
        start += 16
        length = phr & MAX_ZIGBEE_PSDU
    elif mode == FSK_2000_MODE:
        length = FSK_2000_FRAME_BYTES
    else:
        if len(bits) < start + 8:
            return None
        length = int(bits[start:start + 8], 2) + SLOW_FSK_OVERHEAD_BYTES
    end = start + 8 * length
    if end > len(bits) or length == 0:
        return None
    data = int(bits[start:end], 2).to_bytes(length, "big")
    if mode == ZIGBEE_MODE:
        return decode_zigbee(phr, data)
    return decode_fsk_2000(data) if mode == FSK_2000_MODE else decode_slow_fsk(data)


class BurstFskDecoder:
    """Find bursts in 480 kS/s channel IQ and return checksum-verified frames."""

    def __init__(self, mode):
        if mode not in (ZIGBEE_MODE, SLOW_FSK_MODE, FSK_2000_MODE):
            raise ValueError(f"Unsupported burst FSK mode: {mode}")
        self.mode = mode
        self.zigbee = mode == ZIGBEE_MODE
        self.sync = ZIGBEE_SYNC if self.zigbee else SLOW_FSK_SYNC
        baud, preamble_symbols, bandwidths, phase_bandwidth, min_seconds, max_seconds, self.max_bytes = {
            ZIGBEE_MODE: (100_000, 44, (68_000, 97_000, 53_500, 110_000), None, .001, .19, MAX_ZIGBEE_PSDU),
            SLOW_FSK_MODE: (4_800, 65, (62_000, 74_000, 55_000), 8_160, .021, .50, MAX_SLOW_FSK_FRAME_BYTES),
            FSK_2000_MODE: (2_000, 54, (32_000, 38_500, 28_500), 3_900, .052, .30, FSK_2000_FRAME_BYTES),
        }[mode]
        self.baud = baud
        self.period = RATE / self.baud
        self.window = RATE // (4_000 if self.zigbee else 1_000)
        self.quiet_needed = 5 if self.zigbee else 4
        self.preroll = deque(maxlen=8)
        self.burst = []
        self.remainder = np.empty(0, dtype=np.complex64)
        self.quiet = 0
        self.floor = None
        # A full 255-byte slow FSK payload takes 430 ms before sync and preamble.
        self.max_windows = int(max_seconds * RATE / self.window)
        self.min_windows = int(min_seconds * RATE / self.window)
        self.channel_filters = [signal.butter(5, width, fs=RATE, output="sos") for width in bandwidths]
        self.phase_filter = signal.butter(3, phase_bandwidth, fs=RATE, output="sos") if phase_bandwidth else None
        width = round(preamble_symbols * self.period)
        window = np.hanning(width)
        wave = np.exp(-1j * np.pi / self.period * np.arange(width))
        self.preamble = (window * wave / window.sum())[::-1]
        self.preamble_power = window / window.sum()

    def _preambles(self, frequency):
        tone = np.abs(signal.fftconvolve(frequency, self.preamble, mode="valid"))
        mean = signal.fftconvolve(frequency, self.preamble_power, mode="valid")
        square = signal.fftconvolve(frequency ** 2, self.preamble_power, mode="valid")
        score = tone / np.sqrt(np.maximum(square - mean ** 2, 1))
        minimum = 0.38 if self.zigbee else 0.52
        minimum_tone = {ZIGBEE_MODE: 9_000, SLOW_FSK_MODE: 12_000, FSK_2000_MODE: 8_500}[self.mode]
        score[(tone < minimum_tone) | (score < minimum)] = 0
        # An alternating preamble can give several nearby peaks for a single frame.
        peaks = signal.find_peaks(np.r_[0, score, 0], height=minimum,
                                  distance=round((36 if self.zigbee else 70) * self.period))[0] - 1
        return peaks

    def _extract(self, phase, frequency, candidate):
        period = self.period
        width = len(self.preamble)
        trace = frequency[candidate:candidate + width]
        offset = np.mean(trace)
        if not self.zigbee:
            low, high = np.percentile(trace, (10, 90))
            offset = (low + high) / 2
        # Position the symbol centers relative to the alternating preamble.
        phasor = np.dot(trace - offset, self.preamble[::-1])
        anchor = (-np.angle(phasor) * period / np.pi) % period
        start = max(period, candidate - round(30 * period))
        sync_search = 96 if self.zigbee else 135
        header_bits = 32 if self.zigbee else 16
        # A correlation peak can occur early in the preamble. Allow a complete
        # frame even when the sync word is near the end of its search range.
        stop = min(len(frequency) - period, candidate + round(
            (sync_search + header_bits + self.max_bytes * 8 + 1) * period))
        times = np.arange(start, stop, period)
        if len(times) < 48:
            return None
        grid = np.arange(len(phase))
        preamble_bits = 48 if self.zigbee else 50
        steps = (0, -.10, .10, -.20, .20, -.32, .32, -.44, .44)
        integrations = (.32, .46, .22) if self.zigbee else (0,)
        # An unequal tone response shifts the discriminator midpoint on weak
        # frames, especially near the edge of a recorded receiver passband.
        offset_steps = {ZIGBEE_MODE: (0, -4_000, 4_000), SLOW_FSK_MODE: (0,),
                        FSK_2000_MODE: (0, -1_800, 1_800, -3_600, 3_600)}[self.mode]
        offsets = tuple(offset + step for step in offset_steps)
        for window in integrations:
            for step in steps:
                aligned = times + anchor + step * period
                if self.zigbee:
                    size = window * period
                    values = (np.interp(aligned + size, grid, phase)
                              - np.interp(aligned - size, grid, phase)) * RATE / (4 * np.pi * size)
                else:
                    values = np.interp(aligned, grid[:-1], frequency)
                for center in offsets:
                    data = ((values > center).astype(np.uint8) + ord("0")).tobytes()
                    for inverted, bits in ((False, data), (True, data.translate(FLIP_BITS))):
                        # A valid word must follow the same alternating preamble
                        # that produced the detection, never a later payload.
                        begin = bits.find(self.sync, preamble_bits, round((candidate - start) / period)
                                          + sync_search)
                        if begin < 0:
                            continue
                        preamble = bits[begin - preamble_bits:begin]
                        if sum(a == b for a, b in zip(preamble, preamble[1:])) > 5:
                            continue
                        record = _slice_frame(bits, begin, self.mode)
                        if record is not None:
                            record.update(spectral_inversion=inverted, carrier_offset_hz=round(float(offset)))
                            return round(aligned[begin]), record
        return None

    def _decode(self, samples):
        found = []
        for index, band in enumerate(self.channel_filters):
            iq = signal.sosfiltfilt(band, samples)
            phase = np.unwrap(np.angle(iq))
            frequency = np.diff(phase) * RATE / (2 * np.pi)
            if self.phase_filter is not None:
                frequency = signal.sosfiltfilt(self.phase_filter, frequency)
            if index == 0:
                candidates = self._preambles(frequency)
            retry = []
            for candidate in candidates:
                if any(0 <= sync - candidate < self.period * (76 if self.zigbee else 135) for sync, _ in found):
                    continue
                result = self._extract(phase, frequency, candidate)
                if result is None:
                    retry.append(candidate)
                elif all(abs(result[0] - sync) > self.period * 5 for sync, _ in found):
                    found.append(result)
            if not self.zigbee:
                # Reuse the detected preambles. A wider passband can recover
                # an outer tone, while a narrower one can reject interference.
                if not retry:
                    break
                candidates = retry
        return [packet for _, packet in sorted(found)]

    def process(self, samples):
        samples = np.concatenate((self.remainder, samples))
        end = len(samples) // self.window * self.window
        self.remainder = samples[end:].copy()
        windows = samples[:end].reshape(-1, self.window)
        if not len(windows):
            return []
        powers = np.mean(np.abs(windows) ** 2, axis=1)
        if self.floor is None:
            self.floor = max(float(np.percentile(powers, 18)), 1e-18)
        packets = []
        gate = {ZIGBEE_MODE: 2.5, SLOW_FSK_MODE: 2.3, FSK_2000_MODE: 1.8}[self.mode]
        for samples, power in zip(windows, powers):
            loud = power > gate * self.floor
            if self.burst or loud:
                if not self.burst:
                    self.burst.extend(self.preroll)
                self.burst.append(samples.copy())
                self.quiet = 0 if loud else self.quiet + 1
                if self.quiet >= self.quiet_needed or len(self.burst) >= self.max_windows:
                    if len(self.burst) >= self.min_windows:
                        packets.extend(self._decode(np.concatenate(self.burst)))
                    if self.quiet < self.quiet_needed:
                        self.floor = max(float(power), 1e-18)
                    self.burst.clear()
                    self.quiet = 0
            else:
                self.floor = max(self.floor * .97 + float(power) * .03, 1e-18)
            self.preroll.append(samples.copy())
        return packets

    def finish(self):
        """Drain a saved IQ stream, whose final burst may end before the quiet tail."""
        if len(self.burst) < self.min_windows:
            self.burst.clear()
            return []
        result = self._decode(np.concatenate((*self.burst, self.remainder)))
        self.burst.clear()
        return result
