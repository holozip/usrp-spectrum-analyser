"""Shared-FFT detection of civil airband carriers and AM audio recovery."""
from collections import deque
from dataclasses import dataclass, field
from math import ceil, expm1

import numpy as np

from .channel import ChannelDemodulator
from .dsp import signal
from .modes import AIRBAND_RANGE, AIRBAND_SPACING, AUDIO_RATE

if signal is not None:
    from scipy import fft


# Three RF carrier positions per 25 kHz. Exclude the two allocation boundaries.
CARRIER_STEPS = np.arange(1, round((AIRBAND_RANGE[1] - AIRBAND_RANGE[0]) / AIRBAND_SPACING))
PREROLL_SECONDS = 0.10
HANG_SECONDS = 0.16
MIN_CARRIER_SECONDS = 0.18
MIN_CLEAR_AUDIO_SECONDS = 0.10
CALIBRATION_SECONDS = 0.75
MAX_CLIP_SECONDS = 60
AUDIO_ACTIVITY_WINDOW_SECONDS = 0.50
STEADY_AUDIO_SECONDS = 2.0
AUDIO_VARIATION_RATIO = 10 ** (2.5 / 10)
AUDIO_TAIL_SECONDS = 0.20


def carrier_frequency(index):
    return round(AIRBAND_RANGE[0] + int(CARRIER_STEPS[index]) * AIRBAND_SPACING)


@dataclass
class Recording:
    demodulator: ChannelDemodulator
    overlap: np.ndarray
    started: float
    ended: float
    frames: list = field(default_factory=list)
    last_signal: int = 0
    carrier_blocks: int = 0
    clear_audio_blocks: int = 0
    previous_audio: np.ndarray | None = None
    audio_levels: list[float] = field(default_factory=list)
    last_activity: int = 0
    clear_audio_at_activity: int = 0
    waiting_for_audio: bool = False


class AirbandDetector:
    """Find carriers with a shared FFT and reconstruct narrow IQ for active ones."""

    narrow_size = 24

    def __init__(self, capture, save):
        self.rate = capture.rate_hz
        self.hop = fft.next_fast_len(round(self.rate / 1700))
        self.size = 2 * self.hop
        self.spacing = self.rate / self.size
        self.frames_per_block = round(0.020 * self.rate / self.hop)
        self.count = self.frames_per_block * self.hop
        self.block_seconds = self.count / self.rate
        self.hang_blocks = round(HANG_SECONDS / self.block_seconds)
        self.min_carrier_blocks = ceil(MIN_CARRIER_SECONDS / self.block_seconds)
        self.min_audio_blocks = ceil(MIN_CLEAR_AUDIO_SECONDS / self.block_seconds)
        self.activity_blocks = ceil(AUDIO_ACTIVITY_WINDOW_SECONDS / self.block_seconds)
        self.steady_blocks = ceil(STEADY_AUDIO_SECONDS / self.block_seconds)
        self.audio_tail_blocks = ceil(AUDIO_TAIL_SECONDS / self.block_seconds)
        self.calibration_frames = ceil(CALIBRATION_SECONDS / self.block_seconds) * self.frames_per_block
        self.quiet_power = None
        self.noise_rise = -expm1(-self.block_seconds / 0.75)
        self.noise_fall = -expm1(-self.block_seconds / 0.25)
        audio_size = int(2 * self.block_seconds * AUDIO_RATE) - 1
        audio_hz = np.fft.rfftfreq(audio_size, 1 / AUDIO_RATE)
        self.audio_window = signal.windows.hann(audio_size, sym=False)
        self.voice_bins = (audio_hz >= 250) & (audio_hz <= 2900)
        self.audio_bins_mask = (audio_hz >= 50) & (audio_hz <= 4000)
        self.min_voice_energy = self.audio_window.sum() ** 2 * 1e-5
        self.narrow_rate = self.narrow_size * self.spacing
        self.window = signal.windows.hann(self.size, sym=False).astype(np.float32)
        offsets = AIRBAND_RANGE[0] + CARRIER_STEPS * AIRBAND_SPACING - capture.center_hz
        self.bins = np.rint(offsets / self.spacing).astype(int)
        self.residual = offsets - self.bins * self.spacing
        self.detection_bins = (self.bins[:, None] + np.array([-4, -3, -1, 0, 1, 3, 4])) % self.size
        narrow_bins = np.rint(np.fft.fftfreq(self.narrow_size) * self.narrow_size).astype(int)
        self.audio_bins = (self.bins[:, None] + narrow_bins) % self.size
        # Taper RF sidebands near the edges of each extracted channel.
        self.weights = (np.clip((5_000 - np.abs(narrow_bins * self.spacing)) / 1_400, 0, 1)
                        * self.narrow_size / self.size).astype(np.float32)
        first_neighbor = np.clip(np.arange(len(self.bins)) - 7, 0, len(self.bins) - 15)
        self.neighbors = first_neighbor[:, None] + np.arange(15)
        self.save = save
        self.history = deque(maxlen=round(PREROLL_SECONDS / self.block_seconds))
        self.active = {}
        self.previous = np.zeros(len(self.bins), dtype=bool)
        self.tail = np.zeros(self.hop, dtype=np.complex64)
        self.frame_index = 0

    @property
    def calibrating(self):
        return self.frame_index < self.calibration_frames

    def detect_carriers(self, density):
        power = density[:, 2:5].mean(axis=1)
        nearby = np.partition(power[self.neighbors], 4, axis=1)[:, 4]
        if self.quiet_power is None:
            self.quiet_power = nearby.copy()
        # Use the quieter RF shoulder to allow a strong adjacent transmission.
        shoulders = np.minimum(density[:, :2].mean(axis=1), density[:, 5:].mean(axis=1))
        threshold = np.maximum(20 * nearby, 10 * self.quiet_power)
        hot = (power > np.maximum(threshold, 1e-16)) & (power > 4 * shoulders)
        # Learn a local baseline from quiet blocks. Keep strong carriers out
        # of the estimate and cap each update against nearby channels.
        quiet_sample = np.minimum(power, 4 * nearby)
        weight = np.where(quiet_sample < self.quiet_power, self.noise_fall, self.noise_rise)
        self.quiet_power += np.where(hot, 0, weight * (quiet_sample - self.quiet_power))
        return hot

    def process(self, samples, received_at):
        merged = np.concatenate((self.tail, samples))
        windows = np.lib.stride_tricks.sliding_window_view(merged, self.size)[::self.hop]
        spectra = fft.fft(windows * self.window, axis=-1, overwrite_x=True)
        self.tail = samples[-self.hop:].copy()
        density = np.mean(np.abs(spectra[:, self.detection_bins]) ** 2, axis=0)
        hot = self.detect_carriers(density)
        end = received_at + self.block_seconds
        block = (self.frame_index, spectra)
        self.frame_index += len(spectra)
        for carrier in np.flatnonzero(hot & self.previous):
            if carrier not in self.active:
                recording = Recording(
                    ChannelDemodulator(self.narrow_rate, self.residual[carrier], "am", 6_200, 50),
                    np.zeros(self.narrow_size // 2, dtype=np.complex64),
                    received_at - self.block_seconds, end,
                )
                # Prime the filters with the pre-roll. The last buffered block
                # contains the first detection and starts the saved audio.
                *preroll, first_signal = self.history
                for prior in preroll:
                    self.demodulate(carrier, recording, prior)
                self.append_signal(recording, self.demodulate(carrier, recording, first_signal), received_at)
                self.active[carrier] = recording
        for carrier, recording in list(self.active.items()):
            audio = self.demodulate(carrier, recording, block)
            if hot[carrier]:
                self.append_signal(recording, audio, end)
                self.check_steady_audio(carrier, recording)
            else:
                # Preserve timing through brief fades without playing amplified noise.
                recording.frames.append(bytes(audio.size * 2))
                recording.previous_audio = None
            if len(recording.frames) - recording.last_signal >= self.hang_blocks:
                self.finish(carrier)
            elif end - recording.started >= MAX_CLIP_SECONDS:
                self.finish(carrier, incomplete=True)
        self.previous = hot
        self.history.append(block)

    def demodulate(self, carrier, recording, block):
        index, spectra = block
        narrow = fft.ifft(spectra[:, self.audio_bins[carrier]] * self.weights, axis=1)
        if self.bins[carrier] % 2:
            # A half-window hop shifts an odd FFT bin by 180 degrees.
            narrow[1 - index % 2::2] *= -1
        first, last = np.hsplit(narrow, 2)
        first[0] += recording.overlap
        first[1:] += last[:-1]
        recording.overlap = last[-1].copy()
        audio, _ = recording.demodulator.process(first.ravel())
        return audio

    def append_signal(self, recording, audio, ended):
        previous = recording.previous_audio
        recording.previous_audio = audio
        recording.frames.append((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        recording.last_signal = len(recording.frames)
        recording.ended = ended
        recording.carrier_blocks += 1
        if previous is None or previous.size + audio.size < len(self.audio_window):
            return
        # About 40 ms gives enough frequency resolution to distinguish audio
        # with harmonics from hiss, even when the hiss has a strong RF carrier.
        frame = np.concatenate((previous, audio))[-len(self.audio_window):]
        spectrum = np.abs(fft.rfft(frame * self.audio_window)) ** 2
        voice = spectrum[self.voice_bins]
        energy = voice.sum()
        recording.audio_levels.append(float(energy))
        if energy < self.min_voice_energy or energy < 0.55 * spectrum[self.audio_bins_mask].sum():
            return
        flatness = np.exp(np.log(np.maximum(voice, 1e-12)).mean()) / voice.mean()
        if flatness < 0.32:
            recording.clear_audio_blocks += 1

    def audio_varies(self, recording):
        low, high = np.quantile(recording.audio_levels, (0.10, 0.90))
        return high > max(low * AUDIO_VARIATION_RATIO, self.min_voice_energy)

    def check_steady_audio(self, carrier, recording):
        if len(recording.audio_levels) < self.activity_blocks:
            return
        varied = self.audio_varies(recording)
        recording.audio_levels.clear()
        if varied:
            recording.waiting_for_audio = False
            recording.last_activity = recording.last_signal
            recording.clear_audio_at_activity = recording.clear_audio_blocks
            return
        if not recording.waiting_for_audio:
            if recording.last_signal - recording.last_activity < self.steady_blocks:
                return
            if (recording.last_activity >= self.min_carrier_blocks
                    and recording.clear_audio_at_activity >= self.min_audio_blocks):
                cutoff = recording.last_activity + self.audio_tail_blocks
                self.save_recording(carrier, recording, cutoff, incomplete=False)
            recording.waiting_for_audio = True
        # Keep the demodulator warm and a short lead-in for speech returning
        # on the same carrier. Do not accumulate clips while the hiss is steady.
        recording.frames = recording.frames[-self.audio_tail_blocks:]
        recording.last_signal = len(recording.frames)
        recording.started = recording.ended - recording.last_signal * self.block_seconds
        recording.carrier_blocks = 0
        recording.clear_audio_blocks = 0
        recording.last_activity = 0
        recording.clear_audio_at_activity = 0

    def save_recording(self, carrier, recording, cutoff, *, incomplete):
        ended = recording.ended - (recording.last_signal - cutoff) * self.block_seconds
        self.save(carrier, recording.started, ended, b"".join(recording.frames[:cutoff]), incomplete)

    def finish(self, carrier, incomplete=False):
        recording = self.active.pop(carrier)
        # A short reply can end before the next full activity window.
        if (recording.waiting_for_audio and len(recording.audio_levels) >= self.min_audio_blocks
                and self.audio_varies(recording)):
            recording.waiting_for_audio = False
        if self.qualifies(recording):
            self.save_recording(carrier, recording, recording.last_signal, incomplete=incomplete)

    def qualifies(self, recording):
        return (not recording.waiting_for_audio and recording.carrier_blocks >= self.min_carrier_blocks
                and recording.clear_audio_blocks >= self.min_audio_blocks)

    def active_frequencies(self):
        return tuple(sorted(carrier_frequency(carrier) for carrier, recording in self.active.items()
                            if self.qualifies(recording)))

    def close(self):
        for carrier in list(self.active):
            self.finish(carrier, incomplete=True)
