"""Concurrent detection and recording of civil VHF AM transmissions."""

from collections import OrderedDict, deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
import logging
from math import ceil, expm1, gcd
from queue import Empty, Full, Queue
import threading
import time
from uuid import uuid4
import wave

import numpy as np

from .demodulation import AUDIO_RATE, ChannelDemodulator, signal

if signal is not None:
    from scipy import fft


AIRBAND_PRESET = "civil-vhf-airband"
AIRBAND_RANGE = (117_975_000, 137_000_000)
# Three RF carrier positions per 25 kHz. Exclude the two allocation boundaries.
AIRBAND_SPACING = 25_000 / 3
CARRIER_STEPS = np.arange(1, round((AIRBAND_RANGE[1] - AIRBAND_RANGE[0]) / AIRBAND_SPACING))
MAX_CLIPS = 100
MAX_AUDIO_BYTES = 64 * 1024 * 1024
PREROLL_SECONDS = 0.10
HANG_SECONDS = 0.16
MIN_CARRIER_SECONDS = 0.18
MIN_CLEAR_AUDIO_SECONDS = 0.10
CALIBRATION_SECONDS = 0.75
MAX_CLIP_SECONDS = 60
log = logging.getLogger(__name__)


def utc_timestamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


class BandMonitor:
    """Receiver-wide monitor state and a bounded, process-local clip archive."""

    def __init__(self, supported, transcriber=None):
        self.available = supported and signal is not None
        self._lock = threading.RLock()
        self._transcript_ready = threading.Condition(self._lock)
        self.session = None
        self.next_session = 0
        self.ready = False
        self.calibrating = False
        self.error = None
        self.gaps = 0
        self.revision = 0
        self.cleared_revision = 0
        self.archive_id = uuid4().hex
        self.active_frequencies = ()
        self.archive = OrderedDict()
        self.audio_bytes = 0
        self.transcriber = transcriber if self.available else None
        if self.transcriber is not None:
            threading.Thread(target=self._transcribe_clips, daemon=True, name="airband-transcription").start()

    def configure(self, preset):
        with self._lock:
            if preset is None:
                self.session = None
                self.ready = False
                self.calibrating = False
                self.error = None
                self.active_frequencies = ()
            elif self.session is None or self.error:
                self.next_session += 1
                self.session = self.next_session
                self.ready = False
                self.calibrating = False
                self.error = None
                self.gaps = 0
                self.active_frequencies = ()
            return self.snapshot()

    def snapshot(self):
        with self._lock:
            return {
                "available": self.available, "preset": AIRBAND_PRESET, "range_hz": AIRBAND_RANGE,
                "enabled": self.session is not None, "receiving": self.ready,
                "calibrating": self.calibrating,
                "active_frequencies_hz": self.active_frequencies, "archive_id": self.archive_id,
                "clear_available": True, "transcription_available": self.transcriber is not None,
                "revision": self.revision, "gaps": self.gaps, "error": self.error,
            }

    def timeline(self):
        with self._lock:
            return {
                "revision": self.revision, "archive_id": self.archive_id, "cleared_revision": self.cleared_revision,
                "transmissions": sorted((event for event, _ in self.archive.values()),
                                        key=lambda event: event["started_at"], reverse=True),
            }

    def clear_timeline(self):
        with self._lock:
            self.archive.clear()
            self.audio_bytes = 0
            self.revision += 1
            self.cleared_revision = self.revision
            return self.timeline()

    def audio(self, clip_id):
        with self._lock:
            entry = self.archive.get(clip_id)
        return entry[1] if entry else None

    def tap(self, capture, session):
        return BandTap(self, capture, session) if session is not None else nullcontext()

    def capture_status(self, session, *, ready=False, calibrating=False, error=None):
        with self._lock:
            if self.session == session:
                self.ready = ready
                self.calibrating = calibrating
                self.error = error
                if not ready:
                    self.active_frequencies = ()

    def set_active_frequencies(self, session, frequencies):
        with self._lock:
            if self.session == session and self.ready:
                self.active_frequencies = frequencies

    def gap(self, session):
        with self._lock:
            if self.session == session:
                self.gaps += 1

    def save(self, carrier, started, ended, pcm, incomplete):
        rate = AUDIO_RATE
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        audio = buffer.getvalue()
        clip_id = uuid4().hex
        step = int(CARRIER_STEPS[carrier])
        # 8.33 kHz designators end in .005, .010 or .015 within each 25 kHz block.
        block, position = divmod(step, 3)
        event = {
            "id": clip_id, "frequency_hz": carrier_frequency(carrier),
            "channel_hz": AIRBAND_RANGE[0] + block * 25_000 + (position + 1) * 5_000,
            "started_at": utc_timestamp(started), "ended_at": utc_timestamp(ended),
            "duration_seconds": round(len(pcm) / (2 * rate), 3), "incomplete": incomplete,
        }
        with self._lock:
            self.revision += 1
            event["sequence"] = self.revision
            if self.transcriber is not None:
                event["transcript_status"] = "pending"
            self.archive[clip_id] = (event, audio)
            self.audio_bytes += len(audio)
            while len(self.archive) > MAX_CLIPS or self.audio_bytes > MAX_AUDIO_BYTES:
                _, (_, discarded) = self.archive.popitem(last=False)
                self.audio_bytes -= len(discarded)
            if self.transcriber is not None:
                self._transcript_ready.notify()

    def _pending_transcription(self):
        return next(((clip_id, audio) for clip_id, (event, audio) in self.archive.items()
                     if event.get("transcript_status") == "pending"), None)

    def _transcribe_clips(self):
        while True:
            with self._transcript_ready:
                clip_id, audio = self._transcript_ready.wait_for(self._pending_transcription)
            try:
                result = self.transcriber(audio)
                update = {"transcript_status": result.status}
                if result.text:
                    update["transcript"] = result.text
            except Exception:
                log.exception("Could not transcribe an airband clip")
                update = {"transcript_status": "failed"}
            with self._lock:
                entry = self.archive.get(clip_id)
                if entry is not None:
                    event, audio = entry
                    self.archive[clip_id] = ({**event, **update}, audio)
                    self.revision += 1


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
        if energy < self.min_voice_energy or energy < 0.55 * spectrum[self.audio_bins_mask].sum():
            return
        flatness = np.exp(np.log(np.maximum(voice, 1e-12)).mean()) / voice.mean()
        if flatness < 0.32:
            recording.clear_audio_blocks += 1

    def finish(self, carrier, incomplete=False):
        recording = self.active.pop(carrier)
        if self.qualifies(recording):
            self.save(carrier, recording.started, recording.ended,
                      b"".join(recording.frames[:recording.last_signal]), incomplete)

    def qualifies(self, recording):
        return recording.carrier_blocks >= self.min_carrier_blocks and recording.clear_audio_blocks >= self.min_audio_blocks

    def active_frequencies(self):
        return tuple(sorted(carrier_frequency(carrier) for carrier, recording in self.active.items()
                            if self.qualifies(recording)))

    def close(self):
        for carrier in list(self.active):
            self.finish(carrier, incomplete=True)


class BandTap:
    """Hand samples to a bounded worker and mark discontinuities in its timeline."""

    def __init__(self, monitor, capture, session):
        self.monitor = monitor
        self.capture = capture
        self.session = session
        self.queue = Queue(maxsize=6)
        self.stopping = threading.Event()
        self.thread = None
        self.detector = None
        self.serial = 0
        self.filled = 0
        self.buffer = None
        self.sample_time = None

    def __enter__(self):
        if self.capture.window[0] > AIRBAND_RANGE[0] or self.capture.window[1] < AIRBAND_RANGE[1]:
            self.monitor.capture_status(self.session, error="Current IQ capture does not cover the airband.")
            return self
        self.detector = AirbandDetector(self.capture, self.monitor.save)
        self.thread = threading.Thread(target=self.run, daemon=True, name="airband-dsp")
        self.monitor.capture_status(self.session, ready=True, calibrating=True)
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join()
            self.monitor.capture_status(self.session)

    def push(self, samples):
        if self.detector is None or self.stopping.is_set() or self.session != self.monitor.session:
            return
        if self.sample_time is None:
            self.sample_time = time.time() - len(samples) / self.capture.rate_hz
        while len(samples):
            if self.filled == 0:
                self.buffer = np.empty(self.detector.count, dtype=np.complex64)
            count = min(len(samples), len(self.buffer) - self.filled)
            self.buffer[self.filled:self.filled + count] = samples[:count]
            self.filled += count
            samples = samples[count:]
            if self.filled == len(self.buffer):
                try:
                    self.queue.put_nowait((self.serial, self.sample_time, self.buffer))
                except Full:
                    self.monitor.gap(self.session)
                self.serial += 1
                self.sample_time += self.detector.block_seconds
                self.filled = 0

    def gap(self):
        self.monitor.gap(self.session)
        self.serial += 1
        self.filled = 0
        self.sample_time = None

    def run(self):
        detector = self.detector
        expected = 0
        active = ()
        try:
            while not self.stopping.is_set() or not self.queue.empty():
                try:
                    serial, received_at, samples = self.queue.get(timeout=0.04)
                except Empty:
                    continue
                if serial != expected:
                    detector.close()
                    detector = AirbandDetector(self.capture, self.monitor.save)
                    self.monitor.capture_status(self.session, ready=True, calibrating=True)
                calibrating = detector.calibrating
                detector.process(samples, received_at)
                frequencies = detector.active_frequencies()
                if frequencies != active:
                    self.monitor.set_active_frequencies(self.session, frequencies)
                    active = frequencies
                if calibrating and not detector.calibrating:
                    self.monitor.capture_status(self.session, ready=True)
                expected = serial + 1
        except Exception as error:
            self.stopping.set()
            self.monitor.capture_status(self.session, error=f"Airband processing failed: {error}")
        finally:
            detector.close()


DEMO_AM = ((125_000_000, 650, 0.40, 1.72), (125_000_000 + AIRBAND_SPACING, 1_350, 0.92, 2.24))
DEMO_PERIOD = 8.0


class DemoAirband:
    """Repeat two independent, partially overlapping AM bursts on adjacent carriers."""

    def __init__(self, rate, count, rng):
        self.period = round(DEMO_PERIOD * rate)
        self.ramp = round(0.012 * rate)
        self.noise_length = max(count, 262_144)
        noise = rng.standard_normal(2 * self.noise_length, dtype=np.float32).view(np.complex64)
        self.noise = np.tile(noise * np.float32(0.002), 2)
        self.bursts = []
        center = sum(AIRBAND_RANGE) / 2
        for frequency, tone, begins, ends in DEMO_AM:
            # The demo LO and carriers are integer multiples of 25 kHz / 6 apart.
            steps = round((frequency - center) / (AIRBAND_SPACING / 2))
            carrier_period = round(rate * 6) // gcd(round(rate * 6), steps * 25_000)
            t = np.arange(carrier_period) / rate
            oscillator = np.exp(2j * np.pi * (frequency - center) * t).astype(np.complex64)
            carrier = np.resize(oscillator, carrier_period + count)
            tone_period = round(rate) // gcd(round(rate), tone)
            envelope = (1 + 0.58 * np.sin(2 * np.pi * tone * np.arange(tone_period) / rate)).astype(np.float32)
            audio = np.resize(envelope, tone_period + count)
            self.bursts.append((round(begins * rate), round(ends * rate), carrier_period, carrier, tone_period, audio))

    def samples(self, start, count):
        noise_start = start % self.noise_length
        iq = self.noise[noise_start:noise_start + count].copy()
        for begins, ends, carrier_period, carrier, tone_period, audio in self.bursts:
            cycle = (start - begins) // self.period * self.period
            for offset in (cycle, cycle + self.period):
                first = max(start, offset + begins)
                last = min(start + count, offset + ends)
                if last <= first:
                    continue
                length = last - first
                elapsed = first - offset - begins
                carrier_start = first % carrier_period
                audio_start = elapsed % tone_period
                waveform = carrier[carrier_start:carrier_start + length] * audio[audio_start:audio_start + length]
                if elapsed < self.ramp or offset + ends - last < self.ramp:
                    index = elapsed + np.arange(length)
                    waveform *= np.clip(np.minimum(index, ends - begins - index) / self.ramp, 0, 1)
                iq[first - start:last - start] += np.complex64(0.09) * waveform
        return iq
