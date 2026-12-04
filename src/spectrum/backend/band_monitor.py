"""Concurrent detection and recording of civil VHF AM transmissions."""

from collections import OrderedDict
from contextlib import nullcontext
from datetime import datetime, timezone
from io import BytesIO
import logging
from queue import Empty, Full, Queue
import threading
import time
from uuid import uuid4
import wave

import numpy as np

from .demo_signals import DEMO_AM, DEMO_PERIOD, DemoAirband
from .demodulators.airband import (
    AIRBAND_RANGE, AIRBAND_SPACING, CALIBRATION_SECONDS, CARRIER_STEPS, HANG_SECONDS, MAX_CLIP_SECONDS,
    MIN_CARRIER_SECONDS, MIN_CLEAR_AUDIO_SECONDS, PREROLL_SECONDS, AirbandDetector, Recording, carrier_frequency,
)
from .demodulators.dsp import signal
from .demodulators.modes import AUDIO_RATE


AIRBAND_PRESET = "civil-vhf-airband"
AIRBAND_MODE = "air_band_monitor"
MAX_CLIPS = 100
MAX_AUDIO_BYTES = 64 * 1024 * 1024
PCM_FULL_SCALE = 32768
PLAYBACK_TARGET_RMS = 0.125 * PCM_FULL_SCALE
PLAYBACK_MAX_PEAK = int(0.89 * PCM_FULL_SCALE)
PLAYBACK_MAX_GAIN = 4
PLAYBACK_MIN_RMS = 0.003 * PCM_FULL_SCALE
log = logging.getLogger(__name__)


def utc_timestamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


def clip_wav(pcm):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, AUDIO_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buffer.getvalue()


def normalize_playback(wav):
    with wave.open(BytesIO(wav), "rb") as recording:
        samples = np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2").astype(np.float32)
    if not samples.size:
        return wav
    peak = float(max(samples.max(), -samples.min()))
    if peak == 0:
        return wav

    # Estimate the level from active 50 ms windows so pauses do not raise the gain.
    starts = np.arange(0, samples.size, AUDIO_RATE // 20)
    power = np.add.reduceat(np.square(samples), starts) / np.diff(starts, append=samples.size)
    active = power[power >= max(PLAYBACK_MIN_RMS ** 2, power.max() * 0.01)]
    gain = 1
    if active.size:
        rms = np.sqrt(np.quantile(active, 0.75))
        gain = min(PLAYBACK_TARGET_RMS / rms, PLAYBACK_MAX_GAIN)
    gain = min(gain, PLAYBACK_MAX_PEAK / peak)
    if gain == 1:
        return wav
    return clip_wav(np.rint(samples * gain).astype("<i2").tobytes())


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

    def audio(self, clip_id, *, normalized=False):
        with self._lock:
            entry = self.archive.get(clip_id)
        if entry is None:
            return None
        wav = entry[1]
        return normalize_playback(wav) if normalized else wav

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
        audio = clip_wav(pcm)
        clip_id = uuid4().hex
        step = int(CARRIER_STEPS[carrier])
        # 8.33 kHz designators end in .005, .010 or .015 within each 25 kHz block.
        block, position = divmod(step, 3)
        event = {
            "id": clip_id, "frequency_hz": carrier_frequency(carrier),
            "channel_hz": AIRBAND_RANGE[0] + block * 25_000 + (position + 1) * 5_000,
            "started_at": utc_timestamp(started), "ended_at": utc_timestamp(ended),
            "duration_seconds": round(len(pcm) / (2 * AUDIO_RATE), 3), "incomplete": incomplete,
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
