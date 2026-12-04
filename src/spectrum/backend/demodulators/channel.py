"""Select the receive mode and send a filtered channel to its demodulator."""
import math

import numpy as np

from .am import AmDemodulator
from .broadcast_fm import BroadcastFmDemodulator
from .dsp import FftDecimator, Resampler, lowpass, lowpass_resampler, signal
from .iq import IqDemodulator
from .modes import (
    BROADCAST_FM_MODES, BURST_FSK_MODES, DAB_FILTER, DAB_IQ_RATE, WIDE_IQ_RATE,
    iq_decimation, iq_output_rate,
)
from .nfm import NarrowFmDemodulator
from .pager import PagerDemodulator
from .ssb import SidebandDemodulator


def _baseband_demodulator(mode, rate, bandwidth, deemphasis, sideband_offset, rds_station):
    match mode:
        case "am":
            return AmDemodulator(rate)
        case "nfm":
            return NarrowFmDemodulator(rate, deemphasis)
        case "usb" | "lsb":
            return SidebandDemodulator(rate, sideband_offset)
        case "iq":
            return IqDemodulator(rate, bandwidth)
        case "wfm" | "wfm_stereo":
            return BroadcastFmDemodulator(rate, deemphasis, mode == "wfm_stereo", rds_station)
        case "pager":
            return PagerDemodulator(rate)
        case _:
            raise ValueError(f"Unsupported demodulator: {mode}")


class ChannelDemodulator:
    """Select an RF passband, measure it and stream the requested baseband."""

    def __init__(self, rate, offset, mode, bandwidth, deemphasis, rds_station=None):
        # Packet decoders consume the same AM audio or narrow IQ as these modes.
        if mode in ("telemetry", "vhf_qpsk", *BURST_FSK_MODES):
            mode = "iq"
        elif mode == "acars":
            mode = "am"
        self.mode = mode
        iq_rate = iq_output_rate(bandwidth) if mode == "iq" else None
        dab = mode == "dab" or iq_rate == DAB_IQ_RATE
        broadband_iq = mode == "iq" and bandwidth > DAB_FILTER
        sideband_offset = {"usb": bandwidth / 2, "lsb": -bandwidth / 2}.get(mode, 0)
        self.rotation = -2 * np.pi * (offset + sideband_offset) / rate
        self.phase = 0.0
        self.oscillator = None
        self.coarse = []
        intermediate = rate
        # At high rates the first stages only need to reject aliases near the
        # final channel. Their wide transition bands keep the full-rate FIR short.
        while not broadband_iq and intermediate >= 8_000_000:
            output_rate = intermediate / 4
            taps = lowpass(intermediate, 0.5 * output_rate, 0.8 * output_rate)
            self.coarse.append(Resampler(taps, 1, 4, np.complex64))
            intermediate = output_rate
        coarse = 1 if dab or broadband_iq else int(intermediate / 800_000)
        if coarse > 1:
            output_rate = intermediate / coarse
            taps = lowpass(intermediate, 0.40 * output_rate, 0.18 * output_rate)
            self.coarse.append(Resampler(taps, 1, coarse, np.complex64))
            intermediate = output_rate
        wide = mode in BROADCAST_FM_MODES
        wide_iq = iq_rate == WIDE_IQ_RATE
        target = WIDE_IQ_RATE if wide_iq else 360_000 if wide else 64_000
        channel_down = max(1, int(intermediate / target))
        channel_rate = intermediate / channel_down
        self.sideband_filter = None
        if broadband_iq:
            down = iq_decimation(bandwidth, rate)
            self.channel = None if rate - bandwidth <= 1 else FftDecimator(
                lowpass(rate, bandwidth / 2, bandwidth / 5), down)
        elif dab:
            self.channel = lowpass_resampler(intermediate, DAB_IQ_RATE, bandwidth / 2, 100_000, np.complex64)
        elif sideband_offset:
            # Select the sideband at the lower rate, where a sharp cutoff costs less.
            taps = lowpass(intermediate, 0.35 * channel_rate, 0.21 * channel_rate)
            self.sideband_filter = Resampler(lowpass(channel_rate, bandwidth / 2, 450), 1, 1, np.complex64)
        else:
            transition = 36_000 if wide_iq else 24_000 if wide else 6_000
            taps = lowpass(intermediate, bandwidth / 2, transition)
        if not dab and not broadband_iq:
            self.channel = Resampler(taps, 1, channel_down, np.complex64)
        noise_filter = self.sideband_filter or self.channel
        noise_filter_rate = channel_rate if sideband_offset else intermediate
        self.noise_bandwidth = (float(noise_filter_rate * np.sum(noise_filter.taps ** 2) / noise_filter.up)
                                if noise_filter is not None else rate)
        self.noise_rate = intermediate
        guard = bandwidth / 2 + max(3_000, bandwidth / 5)
        edge = min(guard + max(2_500, bandwidth / 2), 0.3 * intermediate)
        mixed_center = offset + sideband_offset
        self.noise_bands = tuple((low, high) for low, high in (
            (max(-edge, -rate / 2 - mixed_center), -guard), (guard, min(edge, rate / 2 - mixed_center))) if low < high)
        self.noise_power = None
        self.snr_db = None
        self.noise_samples = 0
        self.demodulator = None if dab or broadband_iq else _baseband_demodulator(
            mode, channel_rate, bandwidth, deemphasis, sideband_offset, rds_station)

    def measure_snr(self, mixed, total_power):
        self.noise_samples -= len(mixed)
        if not self.noise_bands or self.noise_samples > 0 or len(mixed) < 1024:
            return
        self.noise_samples = round(self.noise_rate / 10)
        frequency, density = signal.periodogram(mixed[-32768:], fs=self.noise_rate, window="hann",
                                               detrend=False, return_onesided=False)
        estimates = []
        for low, high in self.noise_bands:
            bins = density[(frequency >= low) & (frequency <= high)]
            if len(bins) >= 12:
                # The median limits narrow interferers. A noise-only periodogram's
                # exponential distribution has median equal to its mean times ln(2).
                estimates.append(float(np.median(bins)) / math.log(2))
        self.snr_db = None
        if not estimates:
            return
        noise = min(estimates) * self.noise_bandwidth
        if not math.isfinite(noise) or noise <= 0:
            return
        self.noise_power = noise if self.noise_power is None else 0.65 * self.noise_power + 0.35 * noise
        if math.isfinite(total_power) and total_power > self.noise_power:
            self.snr_db = 10 * math.log10((total_power - self.noise_power) / self.noise_power)

    def process(self, iq):
        mixed = iq
        if self.rotation:
            count = len(iq)
            if self.oscillator is None or len(self.oscillator) != count:
                self.oscillator = np.exp(1j * self.rotation * np.arange(count)).astype(np.complex64)
            mixed = iq * self.oscillator
            mixed *= np.complex64(np.exp(1j * self.phase))
            self.phase = (self.phase + self.rotation * count) % (2 * np.pi)
        for stage in self.coarse:
            mixed = stage.process(mixed)
        channel = self.channel.process(mixed) if self.channel is not None else mixed
        if self.sideband_filter is not None:
            channel = self.sideband_filter.process(channel)
        if not len(channel):
            return np.empty(0, dtype=np.float32), -160.0
        total_power = float(np.mean(np.abs(channel) ** 2))
        power = 10 * math.log10(max(1e-16, total_power))
        self.measure_snr(mixed, total_power)
        return (channel if self.demodulator is None else self.demodulator.process(channel)), power

    def snapshot(self):
        return self.demodulator.snapshot() if self.mode in BROADCAST_FM_MODES else None
