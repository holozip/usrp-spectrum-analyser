"""Local English speech recognition in a process isolated from receiver DSP."""

from collections import Counter
from dataclasses import dataclass
import importlib.util
from io import BytesIO
import logging
from math import gcd
from multiprocessing import get_context
import os
import re
import sys
import wave

import numpy as np

from .demodulators.dsp import signal


log = logging.getLogger(__name__)
SPEECH_RATE = 16_000
ACCEPT_CONFIDENCE = 0.38
CLEAR_CONFIDENCE = 0.50
BASE_MODEL = "ggml-base.en-q8_0.bin"
FALLBACK_MODEL = "ggml-small.en-q5_1.bin"
ATCO2_MODEL = "ggml-large-v3-atco2.bin"
WORDS = re.compile(r"[\w']+")


@dataclass(frozen=True)
class TranscriptResult:
    status: str
    text: str = ""


class WhisperTranscriber:
    def __init__(self, directory):
        atco2 = directory / ATCO2_MODEL
        self.model = atco2 if atco2.is_file() else directory / BASE_MODEL
        self.vad = directory / "ggml-silero-v6.2.0.bin"
        cuda_python = directory / "python-cuda"
        self.use_gpu = self.model == atco2 and (cuda_python / "pywhispercpp").is_dir()
        self.python_dir = cuda_python if self.use_gpu else directory / "python"
        self.connection = None
        self.process = None

    @classmethod
    def discover(cls, directory):
        transcriber = cls(directory)
        installed = ((transcriber.python_dir / "pywhispercpp").is_dir()
                     or importlib.util.find_spec("pywhispercpp") is not None)
        if signal is not None and installed and transcriber.model.is_file() and transcriber.vad.is_file():
            return transcriber
        return None

    def __call__(self, wav):
        if self.process is None:
            context = get_context("spawn")
            self.connection, child = context.Pipe()
            self.process = context.Process(
                target=recognize, args=(child, self.model, self.vad, self.python_dir),
                kwargs={"include_status": True, "use_gpu": self.use_gpu},
                daemon=True, name="airband-whisper",
            )
            try:
                self.process.start()
            except Exception:
                self.close()
                raise
            finally:
                child.close()
        try:
            self.connection.send_bytes(wav)
            if not self.connection.poll(90):
                raise TimeoutError("Whisper did not return a transcript")
            return self.connection.recv()
        except (OSError, EOFError):
            self.close()
            raise

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        process, self.process = self.process, None
        if process is not None and process.pid is not None:
            process.join(timeout=0.5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=1)


def recognize(connection, model_path, vad_path, python_dir, *, include_status=False, use_gpu=False):
    try:
        if hasattr(os, "nice"):
            os.nice(8)
        if python_dir.is_dir():
            sys.path.insert(0, str(python_dir))
        from pywhispercpp.utils import redirect_stderr

        if not model_path.is_file() or not vad_path.is_file():
            raise FileNotFoundError("Local speech model or voice detector is missing")
        with redirect_stderr(to=None):
            recognizer = AirbandRecognizer(model_path, vad_path, use_gpu=use_gpu)
        print(f"Band Monitor transcription model: {model_path.name}", flush=True)
        while True:
            wav = connection.recv_bytes()
            with redirect_stderr(to=None):
                result = transcribe_wav(recognizer, wav)
            connection.send(result if include_status else result.text)
    except EOFError:
        pass
    except Exception:
        log.exception("Local speech recognition worker failed")
    finally:
        connection.close()


def transcribe_wav(recognizer, wav):
    with wave.open(BytesIO(wav), "rb") as recording:
        rate = recording.getframerate()
        pcm = np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2")
    if not pcm.size:
        return TranscriptResult("no_speech")
    divisor = gcd(rate, SPEECH_RATE)
    samples = signal.resample_poly(pcm.astype(np.float32) / 32768, SPEECH_RATE // divisor, rate // divisor)
    return recognizer(samples)


def normalize_audio(samples):
    level = float(np.quantile(np.abs(samples), 0.98))
    gain = np.clip(0.40 / max(level, 1e-5), 1, 12)
    scaled = np.clip(samples * gain, -0.98, 0.98)
    # Keep VAD padding available even for very short calls.
    return np.pad(scaled, (1440, 2720)).astype(np.float32)


def reduce_hiss(samples):
    _, _, spectrum = signal.stft(samples, fs=SPEECH_RATE, nperseg=512, noverlap=384)
    power = np.abs(spectrum) ** 2
    floor = np.quantile(power[:, 2:-2], 0.20, axis=1).astype(np.float32)
    gain = np.sqrt(np.maximum(0.25 ** 2, 1 - 2.4 * floor[:, None] / np.maximum(power, 1e-12)))
    _, filtered = signal.istft(spectrum * gain, fs=SPEECH_RATE, nperseg=512, noverlap=384)
    return filtered[:len(samples)]


def transcript_candidate(segments, duration):
    phrases = []
    for segment in segments:
        text = " ".join(segment.text.split())
        if WORDS.search(text) and not (text.startswith(("[", "(")) and text.endswith(("]", ")"))):
            phrases.append((segment.probability, text))

    words = WORDS.findall(" ".join(text.casefold() for _, text in phrases))
    # An uncertain noisy decode can repeat the same word dozens of times
    # and receive a high token score. Check the whole decode before filtering.
    if len(words) > 8 + 10 * duration:
        return 0, ""
    if len(words) >= 12 and max(Counter(words).values()) * 3 >= 2 * len(words):
        return 0, ""
    accepted = [(confidence, text) for confidence, text in phrases if confidence >= ACCEPT_CONFIDENCE]
    if not accepted:
        return 0, ""
    confidence = min(score for score, _ in accepted)
    if len(accepted) != len(phrases):
        confidence = min(confidence, CLEAR_CONFIDENCE - 0.01)
    return confidence, " ".join(text for _, text in accepted)


class AirbandRecognizer:
    def __init__(self, model_path, vad_path, *, use_gpu=False):
        import _pywhispercpp as native
        from pywhispercpp.model import Model

        self.model_class = Model
        self.vad_path = vad_path
        self.atco2 = model_path.name == ATCO2_MODEL
        self.use_gpu = use_gpu
        self.greedy = native.whisper_sampling_strategy.WHISPER_SAMPLING_GREEDY
        self.beam = native.whisper_sampling_strategy.WHISPER_SAMPLING_BEAM_SEARCH
        self.original_vad_params = native.whisper_vad_default_params()
        self.greedy_params = native.whisper_full_default_params(self.greedy).greedy
        self.vad_params = native.whisper_vad_default_params()
        self.vad_params.threshold = 0.39
        self.vad_params.min_speech_duration_ms = 140
        self.vad_params.speech_pad_ms = 80
        self.bandpass = signal.butter(3, (190, 3200), "bandpass", fs=SPEECH_RATE, output="sos").astype(np.float32)
        self.model = self._load_model(model_path)
        fallback = model_path.with_name(FALLBACK_MODEL)
        self.fallback_path = fallback if not self.atco2 and fallback.is_file() else None
        self.fallback = None

    def _load_model(self, path):
        return self.model_class(
            str(path), n_threads=4 if self.atco2 else 2, context_params={"use_gpu": self.use_gpu},
            params_sampling_strategy=1, beam_search={"beam_size": 3, "patience": -1.0},
            language="en", no_context=True, no_timestamps=True, vad=True, vad_model_path=str(self.vad_path),
            vad_params=self.vad_params, redirect_whispercpp_logs_to=None,
            print_progress=False, print_realtime=False, print_timestamps=False,
            suppress_non_speech_tokens=True, temperature_inc=0,
        )

    def _decode(self, samples, context, *, original=False):
        return self.model.transcribe(
            samples, extract_probability=True, audio_ctx=context, no_timestamps=self.atco2 or not original,
            vad_params=self.original_vad_params if original else self.vad_params,
            strategy=self.greedy if original else self.beam, greedy=self.greedy_params,
        )

    def __call__(self, samples):
        if len(samples) < int(0.14 * SPEECH_RATE):
            return TranscriptResult("no_speech")
        filtered = signal.sosfiltfilt(self.bandpass, samples)
        prepared = normalize_audio(filtered)
        duration = len(samples) / SPEECH_RATE
        context = 0 if self.atco2 else min(1500, max(256, (len(prepared) + 319) // 320 + 140))
        first = self._decode(prepared, context)
        best = transcript_candidate(first, duration)
        if best[0] < CLEAR_CONFIDENCE:
            cleaned = normalize_audio(reduce_hiss(filtered))
            second = self._decode(cleaned, context)
            best = max(best, transcript_candidate(second, duration))
            if best[0] < CLEAR_CONFIDENCE:
                # Keep the original decode when filtering or a short context
                # makes an otherwise readable call worse.
                original = self._decode(samples, 0, original=True)
                best = max(best, transcript_candidate(original, duration))
                if not first and not second and not original:
                    return TranscriptResult("no_speech")
            if best[0] < CLEAR_CONFIDENCE and self.fallback_path:
                if self.fallback is None:
                    try:
                        self.fallback = self._load_model(self.fallback_path)
                    except Exception:
                        log.exception("Could not load the fallback speech model")
                        self.fallback_path = None
                if self.fallback is not None:
                    source = prepared if first else cleaned
                    best = max(best, transcript_candidate(
                        self.fallback.transcribe(source, extract_probability=True), duration))
        confidence, text = best
        if not text:
            return TranscriptResult("unclear")
        return TranscriptResult("ready" if confidence >= CLEAR_CONFIDENCE else "uncertain", text)
