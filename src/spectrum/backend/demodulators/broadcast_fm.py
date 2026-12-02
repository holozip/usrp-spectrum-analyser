"""Mono and stereo broadcast FM, pilot recovery and RDS downconversion."""
from fractions import Fraction

import numpy as np

from .dsp import FmDiscriminator, Resampler, lowpass, signal
from .modes import AUDIO_RATE
from .rds.coding import RDS_RATE
from .rds.decoder import RdsDecoder


class RdsClock:
    """Use the received pilot for both the 57 kHz carrier and RDS bit clock."""

    def __init__(self):
        self.filter = signal.butter(2, 12, fs=RDS_RATE, output="sos")
        self.filter_state = np.zeros((len(self.filter), 2), dtype=np.complex128)
        self.reference = 0j
        self.locked = False
        self.phase = 0.0
        self.next_sample = 1.0
        self.previous = 0j

    def process(self, samples, pilot):
        pilot, self.filter_state = signal.sosfilt(self.filter, pilot, zi=self.filter_state)
        count = len(pilot)
        threshold = 0.008 if self.locked else 0.012
        phase_change = 0.0
        locked = bool(abs(pilot[-1]) > threshold)
        if locked and self.locked:
            change = np.angle(pilot[-1] * self.reference.conjugate()) / (2 * np.pi)
            # Suppress spurious phase jumps during pilot fades.
            if abs(change) <= 6 * count / RDS_RATE:
                phase_change = change
        self.reference, self.locked = pilot[-1], locked
        grid = np.arange(1, count + 1)
        phases = self.phase + grid * phase_change / count
        self.phase = (self.phase + phase_change) % 1
        rotated = samples * np.exp(-6j * np.pi * phases)
        span = count + phase_change
        # Interpolate onto evenly spaced cycles of the received pilot. The
        # fractional sample and prior endpoint carry through block boundaries.
        positions = np.arange(self.next_sample, span + 1e-9)
        self.next_sample += len(positions) - span
        result = np.interp(positions * count / span, np.arange(count + 1), np.r_[self.previous, rotated])
        self.previous = rotated[-1]
        return result.astype(np.complex64)


class BroadcastFM:
    """Recover broadcast audio and RDS from the FM multiplex before de-emphasis."""

    def __init__(self, rate, deemphasis, stereo, rds_station=None):
        self.stereo = stereo
        self.stereo_locked = False
        self.stereo_blend_percent = 0.0
        self.rotation = 2 * np.pi * 19_000 / rate
        self.phase = 0.0
        self.oscillator = None
        if stereo:
            self.pilot_filter = signal.butter(2, 120, fs=rate, output="sos")
            self.pilot_state = np.zeros((len(self.pilot_filter), 2), dtype=np.complex128)
            blend_pole = np.exp(-1 / (0.045 * rate))
            self.blend_filter = ([1 - blend_pole], [1, -blend_pole])
            self.blend_state = np.zeros(1)
        audio_dtype = np.complex64 if stereo else np.float32
        ratio = Fraction(AUDIO_RATE / rate).limit_denominator(8192)
        self.audio = Resampler(lowpass(rate * ratio.numerator, 16_900, 3_600),
                               ratio.numerator, ratio.denominator, audio_dtype)
        pole = np.exp(-1 / (rate * deemphasis * 1e-6))
        self.deemphasis = ([1 - pole], [1, -pole])
        self.deemphasis_state = np.zeros(1, dtype=audio_dtype)
        self.highpass = signal.butter(1, 20, fs=AUDIO_RATE, btype="highpass")
        self.highpass_state = np.zeros(1, dtype=audio_dtype)
        rds_ratio = Fraction(RDS_RATE / rate).limit_denominator(8192)
        rds_taps = lowpass(rate * rds_ratio.numerator, 2_500, 2_000)
        self.rds_baseband = Resampler(rds_taps, rds_ratio.numerator, rds_ratio.denominator, np.complex64)
        self.rds_pilot = Resampler(rds_taps, rds_ratio.numerator, rds_ratio.denominator, np.complex64)
        self.rds_clock = RdsClock()
        self.rds = RdsDecoder(rds_station)

    def process(self, multiplex):
        count = len(multiplex)
        if self.oscillator is None or len(self.oscillator) != count:
            self.oscillator = np.exp(1j * self.rotation * np.arange(count)).astype(np.complex64)
        carrier = self.oscillator * np.complex64(np.exp(1j * self.phase))
        self.phase = (self.phase + self.rotation * count) % (2 * np.pi)
        down = carrier.conj()
        shifted = multiplex * down
        rds_baseband = self.rds_baseband.process(shifted * down * down)
        rds_pilot = self.rds_pilot.process(shifted)
        step = RDS_RATE // 50
        for start in range(0, len(rds_baseband), step):
            samples = self.rds_clock.process(rds_baseband[start:start + step], rds_pilot[start:start + step])
            self.rds.process(samples, self.rds_clock.locked)
        audio = multiplex
        if self.stereo:
            pilot, self.pilot_state = signal.sosfilt(self.pilot_filter, shifted, zi=self.pilot_state)
            envelope = np.abs(pilot)
            mean_level = float(envelope.mean())
            threshold = 0.011 if self.stereo_locked else 0.018
            self.stereo_locked = bool(mean_level >= threshold and abs(pilot.mean()) >= 0.85 * mean_level)
            blend, self.blend_state = signal.lfilter(*self.blend_filter, np.full(count, float(self.stereo_locked)),
                                                    zi=self.blend_state)
            self.stereo_blend_percent = round(float(blend[-1]) * 100, 1)
            phase_reference = carrier * pilot / np.maximum(envelope, 1e-9)
            # The 38 kHz carrier has positive slope at the pilot zero crossings.
            difference = -2 * (phase_reference * phase_reference).imag * multiplex * blend
            audio = multiplex + 1j * difference
        audio, self.deemphasis_state = signal.lfilter(*self.deemphasis, audio, zi=self.deemphasis_state)
        audio = self.audio.process(audio.astype(np.complex64 if self.stereo else np.float32))
        if len(audio):
            audio, self.highpass_state = signal.lfilter(*self.highpass, audio, zi=self.highpass_state)
        if self.stereo:
            return np.column_stack((audio.real + audio.imag, audio.real - audio.imag))
        return audio

    def snapshot(self):
        # The complex pilot mixer retains half the real signal's amplitude.
        pilot_level_percent = round(200 * float(abs(self.rds_clock.reference)), 1)
        return {"stereo_locked": self.stereo_locked, "pilot_detected": self.rds_clock.locked,
                "pilot_level_percent": pilot_level_percent, "stereo_blend_percent": self.stereo_blend_percent,
                "rds": self.rds.snapshot()}


class BroadcastFmDemodulator:
    def __init__(self, rate, deemphasis, stereo, rds_station):
        self.discriminator = FmDiscriminator(rate, 75_000)
        self.broadcast = BroadcastFM(rate, deemphasis, stereo, rds_station)

    def process(self, samples):
        return self.broadcast.process(self.discriminator.process(samples))

    def snapshot(self):
        return self.broadcast.snapshot()
