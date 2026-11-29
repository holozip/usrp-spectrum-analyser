"""Frequency grids and capture plans for swept and continuous acquisition."""
from dataclasses import dataclass

import numpy as np

LOW, HIGH = 70e6, 6e9
DISPLAY_BINS = 4096
BINS_PER_OVERVIEW = 384
DETAIL_BINS = DISPLAY_BINS * BINS_PER_OVERVIEW
OVERVIEW_WIDTH = (HIGH - LOW) / DISPLAY_BINS
DETAIL_WIDTH = (HIGH - LOW) / DETAIL_BINS
FFT_SIZE = 16384
FIXED_TUNING_RATE = 56e6
# Increasing span, with an even decimation ratio to retain a half-band filter.
FIXED_TUNING_STEPS = (
    (1_000_000, 16), (1_100_000, 14), (1_300_000, 12), (1_600_000, 10),
    (2_000_000, 8), (2_600_000, 6), (4_000_000, 4), (8_000_000, 2),
)
ZOOM_CLOCK_STEPS = ((22_000_000, 32e6), (28_000_000, 40e6), (32_000_000, 48e6), (36_000_000, 52e6))
SPAN_TOLERANCE_HZ = 1e-5  # Allow for subtracting fractional endpoints near 6 GHz.


@dataclass(frozen=True)
class ContinuousPlan:
    center: float
    rate: float
    master_clock: float
    fft_size: int = FFT_SIZE
    grid: tuple[float, float, int, int] | None = None
    full_window: bool = False


def captures(rate, bandwidth, paired=False):
    # Keep clear of both filter edges and discard the immediate LO/DC region.
    edge = 0.35 * min(rate, bandwidth)
    size = FFT_SIZE
    dc_gap = 0.01 * rate
    offsets = np.fft.fftshift(np.fft.fftfreq(size, 1 / rate))
    usable = (np.abs(offsets) <= edge) & (np.abs(offsets) >= dc_gap)
    # Put the first and last display bins inside the retained FFT band.
    margin = edge - rate / size
    # The neighboring hop must cover the entire DC gap, including its far end.
    step = margin - dc_gap
    span = HIGH - LOW - 2 * margin
    if paired:
        # The close neighbor covers each DC gap. Across pairs, keep the
        # shared passband wider than the FFT spacing and allow for filter roll-off.
        wide = 2 * (margin - dc_gap)
        pairs = int(np.ceil((span + wide) / (step + wide)))
        increments = np.resize([step, wide], 2 * pairs - 1)
        positions = np.r_[0, np.cumsum(increments)]
        centers = LOW + margin + positions * (span / positions[-1])
    else:
        count = int(np.ceil(span / step)) + 1
        centers = np.linspace(LOW + margin, HIGH - margin, count)
    return centers, offsets, usable


def offset_hop_plan(centers, shift=5e6):
    # Move both hops in each pair together and pin the pairs at the band edges.
    pair = np.arange(len(centers) // 2)
    taper = np.minimum(1, np.minimum(pair, pair[-1] - pair) / 6)
    return centers + np.repeat(shift * taper, 2)


def scan_range(centers, focus, paired=False):
    if focus is None:
        return LOW, HIGH, 0, DISPLAY_BINS, centers
    start, stop = focus
    # Align focused sweeps to the full-sweep display grid.
    first = max(0, min(DISPLAY_BINS - 1, int(np.floor((start - LOW) / OVERVIEW_WIDTH))))
    end = min(DISPLAY_BINS, max(first + 1, int(np.ceil((stop - LOW) / OVERVIEW_WIDTH))))
    low, high = LOW + first * OVERVIEW_WIDTH, LOW + end * OVERVIEW_WIDTH
    # Bracket the visible span with adjacent centers so they fill one another's DC gaps.
    left = max(0, min(len(centers) - 2, int(centers.searchsorted(low)) - 1))
    right = min(len(centers), max(left + 2, int(centers.searchsorted(high, side="right")) + 1))
    if paired:
        # Keep the partner of every retained center even at focused-span edges.
        left -= left % 2
        right += right % 2
    return low, high, first, end - first, centers[left:right]


def fixed_tuning_spans(rate, bandwidth, master_clock):
    if rate != FIXED_TUNING_RATE:
        return ()
    limit = min(rate, bandwidth)
    steps = tuple(span for span, _ in (*FIXED_TUNING_STEPS, *ZOOM_CLOCK_STEPS)
                  if span < limit) if master_clock == rate else ()
    return (*steps, limit)


def focus_clock(focus, rate, base_clock):
    if focus is not None and rate == base_clock == FIXED_TUNING_RATE:
        span = focus[1] - focus[0]
        if span > FIXED_TUNING_STEPS[-1][0] + SPAN_TOLERANCE_HZ:
            for limit, clock in ZOOM_CLOCK_STEPS:
                if span <= limit + SPAN_TOLERANCE_HZ:
                    return clock
    return base_clock


def continuous_plan(focus, rate, bandwidth, master_clock):
    if focus is None or rate != FIXED_TUNING_RATE:
        return None
    span = focus[1] - focus[0]
    if span > min(rate, bandwidth) + SPAN_TOLERANCE_HZ:
        return None
    midpoint = sum(focus) / 2
    if master_clock == rate:
        for max_span, decimation in FIXED_TUNING_STEPS:
            if span <= max_span + SPAN_TOLERANCE_HZ:
                stream_rate = rate / decimation
                # Keep the entire view between 5% and 35% of the IQ rate from DC.
                offset = 0.20 * stream_rate
                center = midpoint - offset if midpoint - offset >= LOW else midpoint + offset
                # Match the former 427/214 Hz spacing and capture time at close zoom.
                fft_size = FFT_SIZE // 2 if decimation == 16 and span > 500e3 else FFT_SIZE
                return ContinuousPlan(center, stream_rate, master_clock, fft_size)
        clock = focus_clock(focus, rate, master_clock)
        if clock != master_clock:
            return ContinuousPlan(midpoint + clock / (2 * FFT_SIZE), clock, clock, full_window=True)
    # Keep the usual display grid and let pairs of bins form the overview.
    first = max(0, 2 * int(np.floor((focus[0] - LOW) / (2 * DETAIL_WIDTH))))
    end = min(DETAIL_BINS, 2 * int(np.ceil((focus[1] - LOW) / (2 * DETAIL_WIDTH))))
    low, high = LOW + first * DETAIL_WIDTH, LOW + end * DETAIL_WIDTH
    # Center the selection between the receiver's DC gap and its filter edge.
    margin = 3 * rate / FFT_SIZE
    inner = 0.01 * rate + margin
    outer = 0.35 * min(rate, bandwidth) - margin
    if high <= low or high - low > outer - inner:
        # A wide view exposes the full FFT, including DC and filter roll-off.
        return ContinuousPlan(midpoint + rate / (2 * FFT_SIZE), rate, master_clock, full_window=True)
    gap = (inner + outer - (high - low)) / 2
    center = low - gap if low - gap >= LOW else high + gap
    if span <= 2e6:
        # Preserve higher resolution if continuous capture uses a different clock.
        return ContinuousPlan(center, rate, master_clock, 65536 if span <= 500e3 else 32768)
    return ContinuousPlan(center, rate, master_clock, grid=(low, high, first, end - first))
