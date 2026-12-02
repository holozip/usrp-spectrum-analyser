"""Receive the 12-byte VHF telemetry frames observed on 153.100 MHz."""
from collections import deque

import numpy as np

from .dsp import signal
from .modes import AUDIO_RATE


CHIP_RATES = np.arange(2_360, 2_393)
FRAME_PREFIX = b"\x50\x08"
FRAME_BYTES = 12
UART_BITS = 10
BYTE_WEIGHTS = 1 << np.arange(8)
WINDOW = AUDIO_RATE // 500  # 2 ms
QUIET_WINDOWS = 6
MIN_BURST_WINDOWS = 110
MAX_BURST_WINDOWS = 220
BURST_POWER_RATIO = 10  # 10 dB above the quiet channel


def crc16_modbus(data):
    crc = 0xFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def _uart_frames(bits):
    words = np.lib.stride_tricks.sliding_window_view(bits, UART_BITS)
    starts = (words[:, 0] == 0) & (words[:, -1] == 1)
    values = words[:, 1:9] @ BYTE_WEIGHTS
    prefixes = np.flatnonzero((values[:-UART_BITS] == FRAME_PREFIX[0])
                              & (values[UART_BITS:] == FRAME_PREFIX[1]))
    for begin in prefixes:
        end = begin + FRAME_BYTES * UART_BITS
        if end <= len(bits) and np.all(starts[begin:end:UART_BITS]):
            frame = bytes(values[begin:end:UART_BITS].astype(np.uint8))
            if crc16_modbus(frame[1:-2]) == int.from_bytes(frame[-2:], "little"):
                yield frame


class TelemetryDecoder:
    """Find burst boundaries in channel IQ and decode valid packets once per burst."""

    def __init__(self):
        self.channel_filter = signal.butter(5, 5_000, fs=AUDIO_RATE, output="sos")
        self.channel_state = np.zeros((len(self.channel_filter), 2), dtype=complex)
        self.discriminator_filter = signal.butter(3, 3_400, fs=AUDIO_RATE, output="sos")
        self.remainder = np.empty(0, dtype=np.complex64)
        self.preroll = deque(maxlen=QUIET_WINDOWS)
        self.burst = []
        self.floor = None
        self.quiet = 0

    def _decode(self, samples):
        phase = np.angle(samples[1:] * samples[:-1].conj())
        discriminator = signal.sosfiltfilt(self.discriminator_filter, phase)
        padding = QUIET_WINDOWS * WINDOW
        low, high = np.percentile(discriminator[padding:-padding], [10, 90])
        centered = discriminator - (low + high) / 2

        # FSK transitions fall close to chip boundaries, including through the
        # repeated preamble. Fit the clock from those edges for each burst.
        middle = centered[padding:-padding]
        edges = np.flatnonzero(np.diff(np.signbit(middle))) + padding
        if len(edges) < 100:
            return []
        crossings = edges - centered[edges] / (centered[edges + 1] - centered[edges])
        clocks = np.exp(2j * np.pi / AUDIO_RATE * CHIP_RATES[:, None] * crossings).mean(axis=1)
        best = np.argmax(np.abs(clocks))
        if abs(clocks[best]) < 0.5:
            return []
        period = AUDIO_RATE / CHIP_RATES[best]
        first = (np.angle(clocks[best]) / (2 * np.pi) + 0.5) * period % period
        chips = np.interp(np.arange(first, len(centered) - 1, period), np.arange(len(centered)), centered)

        # The burst can start on either half of a Manchester bit. Try both
        # pairings and polarities, then require UART framing and a valid CRC.
        frames = set()
        packets = []
        for alignment in (0, 1):
            aligned = chips[alignment:]
            pairs = aligned[:len(aligned) // 2 * 2].reshape(-1, 2)
            bits = pairs[:, 0] > pairs[:, 1]
            for polarity in (bits, ~bits):
                for frame in _uart_frames(polarity):
                    if frame in frames:
                        continue
                    frames.add(frame)
                    packets.append({
                        "transmitter_id": int.from_bytes(frame[2:5], "big"),
                        # The receiver manual describes this layout for pulse telemetry.
                        "pulse_count": int.from_bytes(frame[6:9], "big"),
                        "raw_hex": frame.hex(" ").upper(),
                    })
        return packets

    def process(self, samples):
        if not len(samples):
            return []
        filtered, self.channel_state = signal.sosfilt(self.channel_filter, samples, zi=self.channel_state)
        samples = np.concatenate((self.remainder, filtered))
        end = len(samples) // WINDOW * WINDOW
        self.remainder = samples[end:].copy()
        windows = samples[:end].reshape(-1, WINDOW)
        powers = np.mean(np.abs(windows) ** 2, axis=1)
        packets = []
        for window, power in zip(windows, powers):
            window = window.copy()
            if self.floor is None:
                self.floor = max(power, 1e-16)
            loud = power > BURST_POWER_RATIO * self.floor
            if self.burst or loud:
                if not self.burst:
                    self.burst.extend(self.preroll)
                self.burst.append(window)
                self.quiet = 0 if loud else self.quiet + 1
                if self.quiet >= QUIET_WINDOWS or len(self.burst) >= MAX_BURST_WINDOWS:
                    if self.quiet >= QUIET_WINDOWS:
                        if len(self.burst) >= MIN_BURST_WINDOWS:
                            packets.extend(self._decode(np.concatenate(self.burst)))
                    else:
                        # Reacquire the floor after sustained interference.
                        self.floor = None
                    self.burst.clear()
                    self.quiet = 0
            else:
                self.floor = max(self.floor * 0.98 + power * 0.02, 1e-16)
            self.preroll.append(window)
        return packets
