"""Spectrum observations and physical LO image verification for a survey."""
from dataclasses import asdict, dataclass
import time

import numpy as np

from .demo_signals import DemoStereo, demo_iq
from .demodulators.acars import AcarsDecoder
from .demodulators.channel import ChannelDemodulator
from .demodulators.dab import DabReceiver
from .demodulators.dsp import signal
from .demodulators.modes import AUDIO_RATE, BURST_FSK_MODES, RAMSES_MODE, channel_filter_preset
from .demodulators.ramses import RamsesDecoder
from .demodulators.subghz import BurstFskDecoder
from .demodulators.telemetry import TelemetryDecoder
from .fpga_sweep import BandSweep
from .receiver import Demo
from .sweep_plan import FFT_SIZE, HIGH, LOW

SURVEY_DECODERS = ("wfm_stereo", "dab", "acars", "telemetry", *BURST_FSK_MODES)


@dataclass(frozen=True)
class Peak:
    frequency_hz: float
    width_hz: float
    power_dbfs: float
    snr_db: float


@dataclass(frozen=True)
class Observation:
    lo_hz: float
    dsp_hz: float
    center_hz: float
    rate_hz: float
    bin_hz: float
    inner_hz: float
    outer_hz: float
    overloaded: bool
    peaks: tuple[Peak, ...]

    def covers(self, frequency, width=0):
        half = width / 2
        rf_offset = abs(frequency - self.lo_hz)
        baseband_offset = abs(frequency - self.center_hz)
        return (not self.overloaded and LOW <= frequency - half <= frequency + half <= HIGH
                and self.inner_hz + half <= rf_offset <= self.outer_hz - half
                and baseband_offset + half <= 0.35 * self.rate_hz)

    def find(self, frequency, width):
        tolerance = max(3 * self.bin_hz, min(75_000, width * 0.16))
        return min((peak for peak in self.peaks if abs(peak.frequency_hz - frequency) <= tolerance
                    and 0.40 * width <= peak.width_hz <= 2.5 * width),
                   key=lambda peak: abs(peak.frequency_hz - frequency), default=None)

    def evidence(self, *signals):
        return {**{key: value for key, value in vars(self).items() if key != "peaks"},
                "signals": [asdict(peak) for peak in dict.fromkeys(signals) if peak is not None]}


def find_peaks(frequencies, power, usable, threshold_db):
    """Segment adjacent energy above a robust noise floor in linear-power FFT bins."""
    if not np.any(usable):
        return ()
    spacing = float(frequencies[1] - frequencies[0])
    level = 10 * np.log10(np.maximum(power, 1e-16))
    global_floor = float(np.quantile(level[usable], 0.25))
    # Local noise usually changes smoothly. Clamping the estimate also keeps a
    # wide transmission from raising its own floor enough to erase itself.
    indices = np.flatnonzero(usable)
    blocks = [block for block in np.array_split(indices, max(1, len(indices) // 160)) if len(block)]
    floor = np.interp(np.arange(len(level)), [block.mean() for block in blocks],
                      [np.median(level[block]) for block in blocks])
    floor = np.minimum(floor, global_floor + 8)
    mask = usable & (level >= floor + threshold_db)
    # Preserve single FFT-bin carriers while joining one-bin notches.
    mask[1:-1] |= mask[:-2] & mask[2:] & usable[1:-1]
    boundaries = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    peaks = []
    for start, end in boundaries.reshape(-1, 2):
        segment = level[start:end]
        strongest = segment.max()
        occupied = np.flatnonzero(segment >= strongest - 18)
        left, right = start + occupied[0], start + occupied[-1]
        center = float((frequencies[left] + frequencies[right]) / 2)
        peaks.append(Peak(center, (right - left + 1) * spacing, float(strongest),
                          float(np.max(segment - floor[start:end]))))

    # A wide digital channel can have dozens of narrow peaks on one FFT.
    # Detect sustained energy with short median blocks before counting those
    # peaks as individual candidates. Medians leave isolated carriers alone.
    block_size = max(8, round(65_000 / spacing))
    size = len(level) - len(level) % block_size
    broad_floor = np.median(level[:size].reshape(-1, block_size), axis=1)
    valid_blocks = np.all(usable[:size].reshape(-1, block_size), axis=1)
    broad_mask = valid_blocks & (broad_floor >= global_floor + max(5, threshold_db - 7))
    broad_mask[1:-1] |= broad_mask[:-2] & broad_mask[2:] & valid_blocks[1:-1]
    boundaries = np.flatnonzero(np.diff(np.r_[False, broad_mask, False]))
    for low, high in boundaries.reshape(-1, 2):
        width = (high - low) * block_size * spacing
        if width < 400_000 or low == 0 or high == len(valid_blocks) or not valid_blocks[[low - 1, high]].all():
            continue
        start, stop = low * block_size, high * block_size
        base = float(np.median(broad_floor[low:high]))
        left, right = frequencies[[start, stop - 1]]
        peaks = [peak for peak in peaks if not (
            left <= peak.frequency_hz <= right
            and (peak.width_hz >= width * 0.65 or peak.power_dbfs <= base + 12))]
        peaks.append(Peak(float((left + right) / 2), float(width), float(np.max(level[start:stop])),
                          base - global_floor))
    return tuple(peaks)


def choose_retunes(frequency, width, anchor):
    """Pick diverse RF centres and keep the candidate away from DC and roll-off."""
    spacing = max(width * 0.65, anchor.bin_hz * 12, anchor.outer_hz * 0.11)
    inner = anchor.inner_hz + width / 2 + anchor.bin_hz * 2
    outer = anchor.outer_hz - width / 2 - anchor.bin_hz * 2
    if outer <= inner:
        return ()
    offsets = np.linspace(inner, outer, 9)
    options = [frequency + sign * float(offset) for offset in offsets for sign in (-1, 1)
               if LOW <= frequency + sign * offset <= HIGH]
    selected = [anchor.lo_hz]
    while options and len(selected) < 4:
        # Small shifts help catch the original image before it leaves the band.
        target = (anchor.lo_hz + spacing if anchor.lo_hz <= frequency else anchor.lo_hz - spacing)
        if len(selected) == 1:
            center = min(options, key=lambda value: abs(value - target))
        else:
            center = max(options, key=lambda value: min(abs(value - used) for used in selected))
        options = [value for value in options if abs(value - center) >= spacing]
        if all(abs(center - used) >= spacing * 0.8 for used in selected):
            selected.append(center)
    return tuple(selected[1:])


def verify_peak(candidate, anchor, retunes):
    """Require two clean, distinct LO settings before confirming a fixed emitter."""
    frequency, width = candidate.frequency_hz, candidate.width_hz
    parent_frequency = 2 * anchor.lo_hz - frequency
    anchor_parent = anchor.find(parent_frequency, width) if anchor.covers(parent_frequency, width) else None
    spacing = max(8 * anchor.bin_hz, width * 0.7)
    clean = []
    if (anchor.covers(frequency, width) and (anchor_parent is None
            or anchor_parent.power_dbfs < candidate.power_dbfs + 6)):
        clean.append(candidate)
    used_centers = [anchor.lo_hz]
    moving = 0
    evidence = [anchor.evidence(candidate, anchor_parent)]
    for leg in retunes:
        fixed = leg.find(frequency, width) if leg.covers(frequency, width) else None
        predicted = 2 * leg.lo_hz - parent_frequency
        image = leg.find(predicted, width) if leg.covers(predicted, width) else None
        parent = leg.find(parent_frequency, width) if leg.covers(parent_frequency, width) else None
        other_frequency = 2 * leg.lo_hz - frequency
        other = leg.find(other_frequency, width) if leg.covers(other_frequency, width) else None
        evidence.append(leg.evidence(fixed, image, parent, other))
        if any(abs(leg.lo_hz - used) < spacing for used in used_centers):
            continue
        used_centers.append(leg.lo_hz)
        if (anchor_parent is not None and anchor_parent.power_dbfs >= candidate.power_dbfs + 6
                and image is not None and parent is not None and abs(predicted - frequency) >= spacing
                and parent.power_dbfs >= image.power_dbfs + 6):
            moving += 1
        overlaps = (anchor_parent is not None and anchor_parent.power_dbfs >= candidate.power_dbfs + 6
                     and abs(predicted - frequency) < spacing)
        if (fixed is not None and not overlaps
                and (other is None or other.power_dbfs < fixed.power_dbfs + 6)):
            clean.append(fixed)
    if len(clean) >= 2:
        return {"state": "verified", "frequency_hz": float(np.median([peak.frequency_hz for peak in clean])),
                "width_hz": float(np.median([peak.width_hz for peak in clean])),
                "clean_observations": len(clean), "observations": evidence}
    if moving and not clean:
        return {"state": "mirror", "parent_hz": anchor_parent.frequency_hz, "observations": evidence}
    return {"state": "unresolved", "clean_observations": len(clean), "observations": evidence}


def measure_spectrum(receiver, center, averages, threshold_db):
    radio = receiver.receiver if isinstance(receiver, BandSweep) else receiver
    rate = radio.rate
    bin_hz = rate / FFT_SIZE
    inner, outer = 0.01 * rate, 0.35 * min(rate, radio.bandwidth)
    offsets = np.fft.fftshift(np.fft.fftfreq(FFT_SIZE, 1 / rate))
    if isinstance(radio, Demo):
        actual, lo, dsp, overloaded = center, center, 0, False
        frequencies, power = radio.measure(center, offsets, survey=True)
    else:
        radio.set_fft_size(FFT_SIZE, averages)
        actual = receiver.tune_continuous(center) if isinstance(receiver, BandSweep) else radio.tune(center)
        lo, dsp = radio.tune_frequencies
        radio.wait_for_lo()
        radio.capture(actual)
        frequencies, power = actual + offsets, radio.spectrum()
        # Use this capture's local flags. The dashboard aggregates flags across hops.
        overloaded = bool((radio.overload is not None and radio.overload.capture_flags)
                          or np.max(np.abs(radio.samples.real)) >= 0.99
                          or np.max(np.abs(radio.samples.imag)) >= 0.99)
    usable = ((frequencies >= LOW) & (frequencies <= HIGH) & (np.abs(frequencies - lo) >= inner)
              & (np.abs(frequencies - lo) <= outer) & (np.abs(offsets) <= 0.35 * rate))
    return Observation(lo, dsp, actual, rate, bin_hz, inner, outer, overloaded,
                       find_peaks(frequencies, power, usable, threshold_db))


def _decoder(mode):
    if mode == "dab":
        return DabReceiver()
    if mode == "acars":
        return AcarsDecoder(AUDIO_RATE)
    if mode == "telemetry":
        return TelemetryDecoder()
    if mode == RAMSES_MODE:
        return RamsesDecoder()
    if mode in BURST_FSK_MODES:
        return BurstFskDecoder(mode)
    return None


def try_decoder(receiver, mode, frequency, cancelled):
    """Test an existing decoder using bounded, fresh IQ from a verified frequency."""
    if signal is None:
        return None
    radio = receiver.receiver if isinstance(receiver, BandSweep) else receiver
    demo = isinstance(radio, Demo)
    bandwidth = channel_filter_preset(mode)["default"]
    rate = 2.4e6 if demo else radio.rate
    if not demo and rate == 56e6:
        rate /= 8 if mode == "dab" else 16
    offset = max(rate * 0.12, bandwidth / 2 + rate * 0.015)
    if offset + bandwidth / 2 >= 0.45 * rate:
        return None
    center = frequency - offset if frequency - offset >= LOW else frequency + offset
    stereo = DemoStereo(center, rate) if demo else None
    first = 0
    started = False
    decoder = _decoder(mode)
    packets = 0
    try:
        if not demo:
            radio.set_stream_rate(rate)
            center = receiver.tune_continuous(center) if isinstance(receiver, BandSweep) else radio.tune(center)
            radio.wait_for_lo()
            radio.set_fft_size(FFT_SIZE, 4)
        demod = ChannelDemodulator(rate, frequency - center, mode, bandwidth, 50)
        if not demo and not cancelled():
            radio.start_continuous()
            started = True
        deadline = time.monotonic() + 5
        dwell = 1.5 if mode in ("wfm_stereo", "dab") else 2.5
        while first < dwell * rate and time.monotonic() < deadline and not cancelled():
            if demo:
                samples = demo_iq(center, rate, first, FFT_SIZE * 4, radio.random, stereo)
            else:
                if not radio.receive(center, continuous=True):
                    return None
                if (radio.overload is not None and radio.overload.capture_flags
                        or np.max(np.abs(radio.samples.real)) >= 0.99 or np.max(np.abs(radio.samples.imag)) >= 0.99):
                    return None
                samples = radio.samples[0]
            filtered, _ = demod.process(samples)
            first += len(samples)
            if decoder is not None:
                decoded = decoder.process(filtered)
                if mode == "dab":
                    dab = decoder.snapshot()
                    if dab["locked"] and dab["ensemble_id"] is not None and dab["valid_fibs"] >= 2:
                        return {"mode": mode, "ensemble_id": dab["ensemble_id"], "valid_fibs": dab["valid_fibs"]}
                else:
                    packets += len(decoded)
                    if packets >= 2:
                        return {"mode": mode, "valid_frames": packets}
                continue
            decoded = demod.snapshot()
            rds = decoded["rds"]
            if rds.get("locked") and rds.get("pi"):
                return {"mode": "wfm_stereo" if decoded["stereo_locked"] else "wfm", "rds_pi": rds["pi"],
                        "stereo_pilot": decoded["stereo_locked"]}
            if first >= rate * 0.45 and decoded["stereo_locked"]:
                return {"mode": "wfm_stereo", "stereo_pilot": True}
    finally:
        try:
            if started:
                radio.stop_continuous()
        finally:
            if not demo and radio.stream_rate != radio.rate:
                radio.set_stream_rate(radio.rate)
            if mode == "dab":
                decoder.close()
    return None
