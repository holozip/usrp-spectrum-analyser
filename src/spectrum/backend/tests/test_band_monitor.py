import unittest
from io import BytesIO
from math import ceil
from threading import Event
from time import monotonic, sleep
import wave

import numpy as np

from src.spectrum.backend.band_monitor import (
    AIRBAND_PRESET, AIRBAND_RANGE, AIRBAND_SPACING, CARRIER_STEPS, AirbandDetector, BandMonitor, clip_wav,
    normalize_playback,
)
from src.spectrum.backend.demodulation import AUDIO_RATE, signal
from src.spectrum.backend.demodulators.airband import Recording
from src.spectrum.backend.listening import IQCapture
from src.spectrum.backend.transcription import TranscriptResult


def wav_samples(body):
    with wave.open(BytesIO(body), "rb") as recording:
        return np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2").astype(np.float32)


class BandPlaybackLevelTests(unittest.TestCase):
    def test_quiet_audio_is_boosted_and_loud_audio_is_reduced_despite_pauses(self):
        time = np.arange(AUDIO_RATE // 4) / AUDIO_RATE
        tone = np.sin(2 * np.pi * 650 * time)
        # Silence takes up most of the quiet clip, as can happen through fades.
        quiet = np.pad((tone * 2200).astype("<i2"), (AUDIO_RATE, AUDIO_RATE))
        loud = (tone * 16000).astype("<i2")

        quiet_out = wav_samples(normalize_playback(clip_wav(quiet.tobytes())))
        loud_out = wav_samples(normalize_playback(clip_wav(loud.tobytes())))
        self.assertEqual(quiet_out.size, quiet.size)
        self.assertEqual(loud_out.size, loud.size)
        self.assertFalse(np.any(quiet_out[:AUDIO_RATE]))
        self.assertFalse(np.any(quiet_out[-AUDIO_RATE:]))
        self.assertAlmostEqual(np.sqrt(np.mean(quiet_out[AUDIO_RATE:-AUDIO_RATE] ** 2)), 4096, delta=2)
        self.assertAlmostEqual(np.sqrt(np.mean(loud_out ** 2)), 4096, delta=2)

    def test_near_silence_stays_quiet_and_short_clips_respect_gain_and_peak_limits(self):
        for pcm in (b"", bytes(400), np.full(200, 20, dtype="<i2").tobytes()):
            wav = clip_wav(pcm)
            self.assertEqual(normalize_playback(wav), wav)

        quiet = np.resize(np.array([-400, 400], dtype="<i2"), 200)
        self.assertEqual(np.max(np.abs(wav_samples(normalize_playback(clip_wav(quiet.tobytes()))))), 1600)

        quiet[0] = -32768
        limited = wav_samples(normalize_playback(clip_wav(quiet.tobytes())))
        self.assertLessEqual(np.max(np.abs(limited)), 0.89 * 32768)
        self.assertLess(limited[0], -28000)


@unittest.skipIf(signal is None, "Band Monitor requires SciPy")
class BandArchiveTests(unittest.TestCase):
    def test_normalized_playback_preserves_the_archived_audio(self):
        monitor = BandMonitor(True)
        pcm = np.resize(np.array([-2000, 2000], dtype="<i2"), 200).tobytes()
        monitor.save(0, 1, 2, pcm, False)
        [clip] = monitor.timeline()["transmissions"]
        self.assertNotEqual(monitor.audio(clip["id"], normalized=True), clip_wav(pcm))
        self.assertEqual(monitor.audio(clip["id"]), clip_wav(pcm))
        self.assertEqual(monitor.audio_bytes, len(clip_wav(pcm)))

    def test_clear_removes_audio_and_ignores_late_transcription_results(self):
        started = Event()
        release = Event()
        requests = []

        def transcribe(audio):
            requests.append(audio)
            if len(requests) == 1:
                started.set()
                release.wait(timeout=3)
                return TranscriptResult("ready", "Old result")
            return TranscriptResult("uncertain", "New result")

        monitor = BandMonitor(True, transcribe)
        monitor.configure(AIRBAND_PRESET)
        monitor.save(0, 1, 2, bytes(400), False)
        try:
            self.assertTrue(started.wait(timeout=2))
            old = monitor.timeline()["transmissions"][0]
            self.assertEqual(old["transcript_status"], "pending")
            self.assertIsNotNone(monitor.audio(old["id"]))
            cleared = monitor.clear_timeline()
            self.assertEqual(cleared["transmissions"], [])
            self.assertEqual(cleared["revision"], cleared["cleared_revision"])
            self.assertIsNone(monitor.audio(old["id"]))
            self.assertTrue(monitor.snapshot()["enabled"])
            monitor.save(1, 3, 4, bytes(600), False)
        finally:
            release.set()

        until = monotonic() + 2
        while monotonic() < until:
            timeline = monitor.timeline()
            if timeline["transmissions"][0]["transcript_status"] != "pending":
                break
            sleep(0.01)
        [new] = timeline["transmissions"]
        self.assertEqual(new["transcript"], "New result")
        self.assertEqual(new["transcript_status"], "uncertain")
        self.assertGreater(new["sequence"], cleared["revision"])
        self.assertGreater(timeline["revision"], new["sequence"])
        self.assertEqual(monitor.audio_bytes, len(monitor.audio(new["id"])))


@unittest.skipIf(signal is None, "Band Monitor requires SciPy")
class BandCoverageTests(unittest.TestCase):
    def test_steady_audio_stops_recording_until_a_short_call_returns(self):
        center = sum(AIRBAND_RANGE) / 2
        rate = 32_000_000
        capture = IQCapture(center, rate, (center - rate / 2, center + rate / 2), AIRBAND_RANGE)
        clips = []
        detector = AirbandDetector(capture, lambda *clip: clips.append(clip))
        carrier = 200
        recording = Recording(None, np.empty(0), 0, 0)
        detector.active[carrier] = recording
        block_samples = ceil(detector.block_seconds * AUDIO_RATE)
        block_number = 0

        def feed(seconds, amplitude):
            nonlocal block_number
            for _ in range(round(seconds / detector.block_seconds)):
                start = block_number * block_samples
                phase = 2 * np.pi * 850 * (start + np.arange(block_samples)) / AUDIO_RATE
                audio = amplitude(block_number) * np.sin(phase)
                block_number += 1
                detector.append_signal(recording, audio, block_number * detector.block_seconds)
                detector.check_steady_audio(carrier, recording)

        # A stable, tonal interferer satisfies the original spectral test.
        feed(6, lambda _: 0.10)
        self.assertTrue(recording.waiting_for_audio)
        self.assertEqual(detector.active_frequencies(), ())
        self.assertEqual(clips, [])
        self.assertLessEqual(len(recording.frames), detector.audio_tail_blocks + detector.activity_blocks)

        varied = lambda block: 0.03 if (block // 4) % 2 else 0.18
        begins = recording.ended
        feed(1, varied)
        ends = recording.ended
        feed(4, lambda _: 0.10)
        self.assertTrue(recording.waiting_for_audio)
        self.assertEqual(len(clips), 1)
        _, started, ended, _, incomplete = clips[0]
        self.assertAlmostEqual(started, begins, delta=0.7)
        self.assertAlmostEqual(ended, ends, delta=0.7)
        self.assertFalse(incomplete)

        # Preserve a short reply even if the RF carrier stops partway through
        # the window that ends the wait for audio.
        feed(0.3, varied)
        detector.finish(carrier)
        self.assertEqual(len(clips), 2)
        self.assertLess(clips[1][2] - clips[1][1], 1)

    def test_noise_floor_adapts_per_carrier_and_relearns_for_new_capture(self):
        center = sum(AIRBAND_RANGE) / 2
        rate = 24_000_000
        window = (center - rate / 2, center + rate / 2)
        original = IQCapture(center, rate, window, AIRBAND_RANGE, "A:RX2")
        replacement = IQCapture(center, rate, window, AIRBAND_RANGE, "B:RX2")
        detector = AirbandDetector(original, None)
        noisy, quiet = 900, 930
        density = np.ones((len(CARRIER_STEPS), 7))
        density[noisy, :] = 4
        for _ in range(100):
            detector.detect_carriers(density)

        density[quiet, 2:5] = density[noisy, 2:5] = 25
        density[noisy, [0, 1, 5, 6]] = 1
        hot = detector.detect_carriers(density)
        self.assertFalse(hot[noisy])
        self.assertTrue(hot[quiet])
        self.assertTrue(AirbandDetector(replacement, None).detect_carriers(density)[noisy])
        density[noisy, 2:5] = 80
        self.assertTrue(detector.detect_carriers(density)[noisy])

    def test_rejects_brief_keying_and_band_limited_noise_but_keeps_short_am(self):
        low, high = AIRBAND_RANGE
        center = (low + high) / 2
        rate = 24_000_000
        capture = IQCapture(center, rate, (center - rate / 2, center + rate / 2), AIRBAND_RANGE)
        clips = []
        detector = AirbandDetector(capture, lambda *clip: clips.append(clip))
        valid, brief, interference, keyed_hiss = 842, 921, 964, 1024
        time = np.arange(detector.count) / rate
        rng = np.random.default_rng(16)

        # Broad static raises several adjacent FFT bins inside one channel.
        noise_offsets = np.arange(-4, 5) * detector.spacing
        noise_offsets += low + CARRIER_STEPS[interference] * AIRBAND_SPACING - center
        noise_tones = [np.exp(2j * np.pi * offset * time).astype(np.complex64) for offset in noise_offsets]
        am_offsets = low + CARRIER_STEPS[[valid, brief]] * AIRBAND_SPACING - center
        am_carriers = [np.exp(2j * np.pi * offset * time).astype(np.complex64) for offset in am_offsets]
        hiss_offset = low + CARRIER_STEPS[keyed_hiss] * AIRBAND_SPACING - center
        hiss_carrier = np.exp(2j * np.pi * hiss_offset * time).astype(np.complex64)
        voice_filter = signal.butter(4, (230, 3000), "bandpass", fs=AUDIO_RATE, output="sos")
        hiss = signal.sosfilt(voice_filter, rng.standard_normal(AUDIO_RATE))
        audio_time = np.arange(len(hiss)) / AUDIO_RATE

        for index in range(30):
            start = index * detector.block_seconds
            iq = rng.standard_normal(2 * detector.count, dtype=np.float32).view(np.complex64) * np.float32(0.001)
            if 3 <= index < 18:
                phases = 0.012 * np.exp(2j * np.pi * (noise_offsets * start + rng.random(len(noise_offsets))))
                for tone, phase in zip(noise_tones, phases.astype(np.complex64)):
                    iq += tone * phase
                # This static has a real carrier, so the audio check must reject it.
                phase = np.complex64(0.028 * np.exp(2j * np.pi * hiss_offset * start))
                envelope = (1 + np.interp(start + time, audio_time, hiss)).astype(np.float32)
                iq += hiss_carrier * phase * envelope
            for carrier, offset, stop, tone in zip(am_carriers, am_offsets, (16, 9), (850, 1350)):
                if 3 <= index < stop:
                    phase = np.complex64(0.021 * np.exp(2j * np.pi * offset * start))
                    envelope = (1 + 0.5 * np.sin(2 * np.pi * tone * (time + start))).astype(np.float32)
                    iq += carrier * phase * envelope
            detector.process(iq, start)

        self.assertEqual([clip[0] for clip in clips], [valid])
        _, started, ended, pcm, incomplete = clips[0]
        self.assertFalse(incomplete)
        audio = np.frombuffer(pcm, dtype="<i2")
        duration = len(audio) / AUDIO_RATE
        self.assertGreater(duration, 0.2)
        self.assertLess(duration, 0.35)
        self.assertAlmostEqual(duration, ended - started, delta=1 / AUDIO_RATE)
        peak = np.argmax(np.abs(np.fft.rfft(audio * np.hanning(len(audio)))))
        self.assertAlmostEqual(peak / duration, 850, delta=5)

    def test_shared_detector_covers_band_edges_and_both_sides_of_dc(self):
        low, high = AIRBAND_RANGE
        center = (low + high) / 2
        rate = 32_000_000
        capture = IQCapture(center, rate, (center - rate / 2, center + rate / 2), AIRBAND_RANGE)
        clips = {}

        def save(carrier, started, ended, audio, incomplete):
            self.assertFalse(incomplete)
            self.assertLess(started, ended)
            self.assertNotIn(carrier, clips)
            clips[carrier] = np.frombuffer(audio, dtype="<i2")

        detector = AirbandDetector(capture, save)
        carriers = [0, len(CARRIER_STEPS) // 2 - 1, len(CARRIER_STEPS) // 2, len(CARRIER_STEPS) - 1]
        tones = [700, 1100, 1700, 2200]
        offsets = low + CARRIER_STEPS[carriers] * AIRBAND_SPACING - center
        time = np.arange(detector.count) / rate
        oscillators = [np.exp(2j * np.pi * offset * time).astype(np.complex64) for offset in offsets]
        rng = np.random.default_rng(32)
        for index in range(23):
            start = index * detector.block_seconds
            samples = rng.standard_normal(2 * detector.count, dtype=np.float32).view(np.complex64) * np.float32(0.001)
            samples += np.float32(0.03)  # DC residue in the wide IQ.
            if 3 <= index < 13:
                for oscillator, offset, tone in zip(oscillators, offsets, tones):
                    phase = np.complex64(0.025 * np.exp(2j * np.pi * offset * start))
                    envelope = (1 + 0.5 * np.sin(2 * np.pi * tone * (time + start))).astype(np.float32)
                    samples += phase * oscillator * envelope
            detector.process(samples, start)

        self.assertCountEqual(clips, carriers)
        for carrier, tone in zip(carriers, tones):
            audio = clips[carrier]
            peak = np.argmax(np.abs(np.fft.rfft(audio * np.hanning(len(audio)))))
            self.assertAlmostEqual(peak * AUDIO_RATE / len(audio), tone, delta=5)
