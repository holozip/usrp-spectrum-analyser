"""AM envelope detection and carrier-based audio gain control."""
import numpy as np

from .dsp import AudioHighpass, lowpass_resampler, signal
from .modes import AUDIO_RATE


AM_CARRIER_TARGET = 0.25
AM_MAX_GAIN = 1_000


class AmDemodulator:
    def __init__(self, rate):
        self.output = lowpass_resampler(rate, AUDIO_RATE, 9_000, 2_000, np.float32)
        self.highpass = AudioHighpass(AUDIO_RATE, 35)
        carrier_pole = np.exp(-1 / (0.02 * AUDIO_RATE))
        self.carrier_filter = ([1 - carrier_pole], [1, -carrier_pole])
        # Start at unity gain while the channel filter fills.
        self.carrier_state = np.array([AM_CARRIER_TARGET * carrier_pole])

    def process(self, samples):
        envelope = self.output.process(np.abs(samples))
        if not len(envelope):
            return envelope
        audio = self.highpass.process(envelope)
        carrier, self.carrier_state = signal.lfilter(*self.carrier_filter, envelope, zi=self.carrier_state)
        # Scale the AC envelope by the carrier, capping gain at 60 dB.
        audio *= AM_CARRIER_TARGET / np.maximum(carrier, AM_CARRIER_TARGET / AM_MAX_GAIN)
        return audio
