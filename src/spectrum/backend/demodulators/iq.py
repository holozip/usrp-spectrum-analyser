"""Filtered complex baseband for IQ streams and digital decoders."""
import numpy as np

from .dsp import lowpass_resampler
from .modes import AUDIO_RATE, WIDE_IQ_RATE


class IqDemodulator:
    def __init__(self, rate, bandwidth, *, wide):
        output_rate = WIDE_IQ_RATE if wide else AUDIO_RATE
        cutoff = bandwidth / 2 + 15_000 if wide else min(20_500, bandwidth / 2 + 1_000)
        transition = 40_000 if wide else 2_000
        self.output = lowpass_resampler(rate, output_rate, cutoff, transition, np.complex64)

    def process(self, samples):
        return self.output.process(samples)
