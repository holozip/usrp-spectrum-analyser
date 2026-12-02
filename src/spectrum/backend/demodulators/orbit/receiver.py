"""Channelize a shared Orbit capture and timestamp every recovered frame."""
from datetime import timedelta

from ..channel import ChannelDemodulator
from ..dsp import FrequencyTranslatedDecimator
from .decoder import RATE as VHF_QPSK_RATE, VhfQpskDecoder


class OrbitReceiver:
    """Decode individually tuned Orbit channels on the same sample clock."""

    def __init__(self, capture, request, channels, clock_origin, sample_offset):
        self.clock_origin = clock_origin
        self.clock_start = clock_origin.isoformat()
        self.sample_offset = round(sample_offset * VHF_QPSK_RATE / capture.rate_hz)
        self.primary_frequency = request.frequency_hz
        self.bands = []
        # Share the expensive wideband decimation when nearby passbands fit
        # in the same RF slice. Every selected frequency has its own decoder.
        groups = [[]]
        for channel in sorted(channels, key=lambda channel: channel.frequency_hz):
            group = groups[-1]
            if capture.rate_hz >= 8_000_000 and group and channel.edges[1] - group[0].edges[0] > 320_000:
                group = []
                groups.append(group)
            group.append(channel)
        for group in groups:
            center, rate = capture.center_hz, capture.rate_hz
            translate = None
            if rate >= 8_000_000:
                center = (group[0].frequency_hz + group[-1].frequency_hz) / 2
                translate = FrequencyTranslatedDecimator(rate, center - capture.center_hz)
                rate = translate.rate
            decoders = [(channel.frequency_hz,
                         ChannelDemodulator(rate, channel.frequency_hz - center, channel.mode,
                                            channel.filter_hz, channel.deemphasis_us),
                         VhfQpskDecoder()) for channel in group]
            self.bands.append((translate, decoders))

    def process(self, samples):
        frames = []
        primary_power, primary_snr = None, None
        for translate, channels in self.bands:
            band = translate.process(samples) if translate is not None else samples
            if not len(band):
                continue
            for frequency, demodulator, decoder in channels:
                baseband, power = demodulator.process(band)
                if frequency == self.primary_frequency:
                    primary_power, primary_snr = power, demodulator.snr_db
                for frame in decoder.process(baseband):
                    frame = frame.copy()
                    frame["sync_sample"] += self.sample_offset
                    if "qam64_reference_sync_sample" in frame:
                        frame["qam64_reference_sync_sample"] += self.sample_offset
                    received = self.clock_origin + timedelta(seconds=frame["sync_sample"] / VHF_QPSK_RATE)
                    frames.append({**frame, "frequency_hz": frequency, "received_at": received.isoformat(),
                                   "sample_clock_start": self.clock_start})
        return sorted(frames, key=lambda frame: frame["sync_sample"]), primary_power, primary_snr
