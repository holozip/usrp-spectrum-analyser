"""Synthetic RF and RDS signals for the receiver demo."""
from math import gcd

import numpy as np

from .demodulators.modes import AIRBAND_RANGE, AIRBAND_SPACING
from .demodulators.rds.coding import OFFSET_C_PRIME, OFFSETS, RDS_RATE, SAMPLES_PER_BIT, checkword


# RF offset, audio tone and peak deviation for the continuous demo stations.
DEMO_FM = ((98_100_000, 1_000, 42_000), (433_920_000, 700, 2_500))
DEMO_STEREO_HZ = 98_600_000


def demo_rds_symbols():
    pi = 0xCAFE
    station = b"DEMO FM "
    text = b"Stereo and RDS test signal\r"
    text += b" " * (-len(text) % 4)
    groups = []
    flags = (1 << 10) | (10 << 5)  # TP and European PTY Pop music
    af_words = (0xE36F, 0x6A84, 0xCDCD, 0xCDCD)
    for segment, frequencies in enumerate(af_words):
        groups.append((pi, flags | segment, frequencies, int.from_bytes(station[2 * segment:2 * segment + 2], "big")))
    for segment in range(len(text) // 4):
        first, second = text[4 * segment:4 * segment + 2], text[4 * segment + 2:4 * segment + 4]
        groups.append((pi, 0x2000 | flags | segment, int.from_bytes(first, "big"), int.from_bytes(second, "big")))
    words = []
    for group in groups:
        for index, block in enumerate(group):
            offset = OFFSET_C_PRIME if index == 2 and group[1] & 0x800 else OFFSETS[index]
            shifted = block << 10
            words.append(shifted | (checkword(shifted) ^ offset))
    data = [(word >> bit) & 1 for word in words for bit in range(25, -1, -1)]
    symbols = (-1.0) ** (np.cumsum(data) % 2)
    return symbols if symbols[-1] == 1 else np.r_[symbols, -symbols]


class DemoStereo:
    def __init__(self, center, rate):
        self.offset = DEMO_STEREO_HZ - center
        self.rate = rate
        self.phase = 0.0
        self.symbols = demo_rds_symbols() if abs(self.offset) + 130_000 < rate / 2 else None

    def add(self, samples, time):
        if self.symbols is None:
            return
        left = 0.54 * np.sin(2 * np.pi * 1_000 * time)
        right = 0.48 * np.sin(2 * np.pi * 1_700 * time)
        pilot = 2 * np.pi * 19_000 * time + 0.4
        bit = time * (RDS_RATE / SAMPLES_PER_BIT) + 0.23
        symbols = self.symbols[bit.astype(np.int64) % len(self.symbols)]
        rds = 0.048 * symbols * np.sin(2 * np.pi * bit) * np.cos(3 * pilot + 0.7)
        multiplex = 0.5 * (left + right) + 0.5 * (left - right) * np.sin(2 * pilot) + 0.09 * np.sin(pilot) + rds
        phase = self.phase + 2 * np.pi / self.rate * np.cumsum(self.offset + 75_000 * multiplex)
        self.phase = phase[-1] % (2 * np.pi)
        samples += 0.04 * np.exp(1j * phase)


def demo_iq(center, rate, start, count, rng, stereo=None):
    time = np.arange(start, start + count) / rate
    samples = (rng.standard_normal(count) + 1j * rng.standard_normal(count)) * 0.0005
    for frequency, tone, deviation in DEMO_FM:
        offset = frequency - center
        if abs(offset) + deviation + tone < rate / 2:
            phase = 2 * np.pi * offset * time - deviation / tone * np.cos(2 * np.pi * tone * time)
            samples += 0.035 * np.exp(1j * phase)
    if stereo is not None:
        stereo.add(samples, time)
    return samples.astype(np.complex64)


DEMO_AM = ((125_000_000, 650, 0.40, 1.72), (125_000_000 + AIRBAND_SPACING, 1_350, 0.92, 2.24))
DEMO_PERIOD = 8.0


class DemoAirband:
    """Repeat two independent, partially overlapping AM bursts on adjacent carriers."""

    def __init__(self, rate, count, rng):
        self.period = round(DEMO_PERIOD * rate)
        self.ramp = round(0.012 * rate)
        self.noise_length = max(count, 262_144)
        noise = rng.standard_normal(2 * self.noise_length, dtype=np.float32).view(np.complex64)
        self.noise = np.tile(noise * np.float32(0.002), 2)
        self.bursts = []
        center = sum(AIRBAND_RANGE) / 2
        for frequency, tone, begins, ends in DEMO_AM:
            # The demo LO and carriers are integer multiples of 25 kHz / 6 apart.
            steps = round((frequency - center) / (AIRBAND_SPACING / 2))
            carrier_period = round(rate * 6) // gcd(round(rate * 6), steps * 25_000)
            t = np.arange(carrier_period) / rate
            oscillator = np.exp(2j * np.pi * (frequency - center) * t).astype(np.complex64)
            carrier = np.resize(oscillator, carrier_period + count)
            tone_period = round(rate) // gcd(round(rate), tone)
            envelope = (1 + 0.58 * np.sin(2 * np.pi * tone * np.arange(tone_period) / rate)).astype(np.float32)
            audio = np.resize(envelope, tone_period + count)
            self.bursts.append((round(begins * rate), round(ends * rate), carrier_period, carrier, tone_period, audio))

    def samples(self, start, count):
        noise_start = start % self.noise_length
        iq = self.noise[noise_start:noise_start + count].copy()
        for begins, ends, carrier_period, carrier, tone_period, audio in self.bursts:
            cycle = (start - begins) // self.period * self.period
            for offset in (cycle, cycle + self.period):
                first = max(start, offset + begins)
                last = min(start + count, offset + ends)
                if last <= first:
                    continue
                length = last - first
                elapsed = first - offset - begins
                carrier_start = first % carrier_period
                audio_start = elapsed % tone_period
                waveform = carrier[carrier_start:carrier_start + length] * audio[audio_start:audio_start + length]
                if elapsed < self.ramp or offset + ends - last < self.ramp:
                    index = elapsed + np.arange(length)
                    waveform *= np.clip(np.minimum(index, ends - begins - index) / self.ramp, 0, 1)
                iq[first - start:last - start] += np.complex64(0.09) * waveform
        return iq
