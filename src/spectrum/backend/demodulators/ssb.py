"""Upper and lower sideband audio recovery from a centered passband."""
import numpy as np

from .dsp import AudioHighpass, lowpass_resampler
from .modes import AUDIO_RATE


class SidebandDemodulator:
    def __init__(self, rate, offset):
        self.rotation = 2 * np.pi * offset / rate
        self.phase = 0.0
        self.output = lowpass_resampler(rate, AUDIO_RATE, 4_000, 2_000, np.float32)
        self.highpass = AudioHighpass(AUDIO_RATE, 180)

    def process(self, samples):
        phase = self.phase + self.rotation * np.arange(len(samples))
        baseband = (samples * np.exp(1j * phase).astype(np.complex64)).real * np.float32(5)
        self.phase = (self.phase + self.rotation * len(samples)) % (2 * np.pi)
        audio = self.output.process(baseband)
        return self.highpass.process(audio) if len(audio) else audio
