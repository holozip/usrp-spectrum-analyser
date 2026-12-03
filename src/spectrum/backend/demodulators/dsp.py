"""Shared streaming filters, frequency translation and audio DSP."""
from fractions import Fraction

import numpy as np

try:
    from scipy import signal
except ImportError:
    signal = None


class Resampler:
    """Causal polyphase FIR with sample phase and history carried across reads."""

    def __init__(self, taps, up, down, dtype):
        self.taps = (taps * up).astype(np.complex64 if np.iscomplexobj(taps) else np.float32)
        self.up = up
        self.down = down
        self.keep = ((len(taps) - 1 + up * down - 1) // (up * down)) * down
        self.history = np.zeros(self.keep, dtype=dtype)

    def process(self, samples):
        start = len(self.history)
        buffer = np.concatenate((self.history, samples))
        first = (start * self.up + self.down - 1) // self.down
        end = (len(buffer) * self.up + self.down - 1) // self.down
        keep = self.keep + len(buffer) % self.down
        self.history = buffer[-keep:].copy() if keep else buffer[:0].copy()
        return self._filter(buffer)[first:end]

    def _filter(self, buffer):
        return signal.upfirdn(self.taps, buffer, self.up, self.down)


class FftDecimator(Resampler):
    """Overlap-add filtering for large IQ blocks, with the same streaming phase."""

    def __init__(self, taps, down):
        super().__init__(taps, 1, down, np.complex64)

    def _filter(self, buffer):
        return signal.oaconvolve(buffer, self.taps)[::self.down]


def lowpass(rate, cutoff, transition):
    size, beta = signal.kaiserord(60, transition / (rate / 2))
    return signal.firwin(size | 1, cutoff, fs=rate, window=("kaiser", beta))


class FrequencyTranslatedDecimator:
    """Translate a narrow slice of RF before decimating without a full-rate oscillator."""

    def __init__(self, rate, offset, minimum_rate=2_000_000):
        down = max(1, int(rate / minimum_rate))
        self.rate = rate / down
        rotation = -2 * np.pi * offset / rate
        taps = lowpass(rate, self.rate / 2, .8 * self.rate)
        # Embed the tap-dependent phase in the filter. Apply the remaining
        # output phase only at the retained sample indices.
        self.filter = Resampler(taps * np.exp(-1j * rotation * np.arange(len(taps))), 1, down, np.complex64)
        self.rotation = rotation * down
        self.phase = 0.0
        self.oscillator = None

    def process(self, samples):
        output = self.filter.process(samples)
        length = len(output)
        if self.oscillator is None or len(self.oscillator) != length:
            self.oscillator = np.exp(1j * self.rotation * np.arange(length)).astype(np.complex64)
        output *= self.oscillator * np.complex64(np.exp(1j * self.phase))
        self.phase = (self.phase + self.rotation * length) % (2 * np.pi)
        return output


def lowpass_resampler(rate, output_rate, cutoff, transition, dtype):
    ratio = Fraction(output_rate / rate).limit_denominator(8192)
    return Resampler(lowpass(rate * ratio.numerator, cutoff, transition),
                     ratio.numerator, ratio.denominator, dtype)


class FmDiscriminator:
    """Recover instantaneous frequency while retaining the last input sample."""

    def __init__(self, rate, deviation):
        self.scale = rate / (2 * np.pi * deviation)
        self.previous = np.zeros(1, dtype=np.complex64)

    def process(self, samples):
        previous = np.concatenate((self.previous, samples[:-1]))
        self.previous = samples[-1:].copy()
        return np.angle(samples * previous.conj()) * np.float32(self.scale)


class AudioHighpass:
    def __init__(self, rate, cutoff):
        self.filter = signal.butter(1, cutoff, fs=rate, btype="highpass")
        self.state = np.zeros(1)

    def process(self, samples):
        audio, self.state = signal.lfilter(*self.filter, samples, zi=self.state)
        return audio
