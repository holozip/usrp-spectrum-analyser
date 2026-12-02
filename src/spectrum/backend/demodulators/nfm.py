"""Narrowband FM audio with de-emphasis."""
import numpy as np

from .dsp import AudioHighpass, FmDiscriminator, lowpass_resampler, signal
from .modes import AUDIO_RATE


class NarrowFmDemodulator:
    def __init__(self, rate, deemphasis):
        self.discriminator = FmDiscriminator(rate, 5_000)
        self.output = lowpass_resampler(rate, AUDIO_RATE, 4_000, 2_000, np.float32)
        self.highpass = AudioHighpass(AUDIO_RATE, 180)
        pole = np.exp(-1 / (AUDIO_RATE * deemphasis * 1e-6))
        self.deemphasis = ([1 - pole], [1, -pole])
        self.deemphasis_state = np.zeros(1)

    def process(self, samples):
        audio = self.output.process(self.discriminator.process(samples))
        if not len(audio):
            return audio
        audio = self.highpass.process(audio)
        audio, self.deemphasis_state = signal.lfilter(*self.deemphasis, audio, zi=self.deemphasis_state)
        return audio
