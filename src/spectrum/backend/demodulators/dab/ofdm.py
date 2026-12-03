"""Mode I synchronisation and soft differential OFDM demapping (EN 300 401 §14)."""
import numpy as np
from scipy import fft


FFT_SIZE = 2048
GUARD = 504
SYMBOL = FFT_SIZE + GUARD
NULL = 2656
SYMBOLS = 76
FRAME = NULL + SYMBOLS * SYMBOL
BIN_HZ = 1000


def carrier_order():
    index = 0
    for _ in range(FFT_SIZE - 1):
        index = (13 * index + 511) % FFT_SIZE
        if 256 <= index <= 1792 and index != 1024:
            yield (index - 1024) % FFT_SIZE


CARRIERS = np.array(list(carrier_order()))


def phase_reference():
    patterns = ("0200001120002211", "0323013021232330", "0002021322022013", "0121033223212132")
    negative = "120132232123123322211312"
    positive = "311122102233021333303011"
    phases = np.zeros(FFT_SIZE, dtype=np.complex64)
    for group, shift in enumerate(negative + positive):
        row = group % 4 if group < 24 else (0, 3, 2, 1)[group % 4]
        first = -768 + 32 * group + (group >= 24)
        phases[np.arange(first, first + 32) % FFT_SIZE] = [
            (1j) ** ((int(phase) + int(shift)) % 4) for phase in patterns[row] * 2]
    return phases


REFERENCE = phase_reference()
COARSE = np.arange(-15, 16)
SHIFTED = (np.arange(FFT_SIZE)[None, :] + COARSE[:, None]) % FFT_SIZE
WINDOW = np.arange(FFT_SIZE)


class ModeOne:
    def __init__(self):
        self.buffer = np.empty(0, dtype=np.complex64)
        self.frequency_offset = None
        self.candidate = None
        self.samples_without_frame = 0
        self.buffer_start = 0
        self.previous_edge = None
        self.discontinuity = False

    def discard(self, count):
        self.buffer = self.buffer[count:]
        self.buffer_start += count

    def null_end(self):
        stride = 128
        count = len(self.buffer) // stride
        if count < 32:
            return None
        power = np.mean(np.abs(self.buffer[:count * stride].reshape(-1, stride)) ** 2, axis=1)
        level = np.median(power)
        quiet = power < 0.28 * level
        edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
        for first, last in edges.reshape(-1, 2):
            if 12 <= last - first <= 24 and last + 4 < count:
                return last * stride
        self.discard(max(0, len(self.buffer) - NULL - 1024))
        return None

    def symbols(self, edge):
        lower = max(0, edge - 224)
        upper = edge + 224
        prefix = self.buffer[lower:upper + GUARD]
        end = self.buffer[lower + FFT_SIZE:upper + GUARD + FFT_SIZE]
        cross = np.r_[0j, np.cumsum(end * prefix.conj())]
        correlation = cross[GUARD:] - cross[:-GUARD]
        guess = lower + int(np.argmax(np.abs(correlation)))
        fine = float(np.angle(correlation[guess - lower]) / (2 * np.pi))
        reference_start = guess + GUARD
        bins = fft.fft(self.buffer[reference_start:reference_start + FFT_SIZE]
                       * np.exp(-2j * np.pi * fine * WINDOW / FFT_SIZE).astype(np.complex64))
        impulse = np.abs(fft.ifft(bins[SHIFTED] * REFERENCE.conj(), axis=1))
        timing = np.arange(-320, 321)
        candidates = impulse[:, timing % FFT_SIZE]
        row, column = np.unravel_index(np.argmax(candidates), candidates.shape)
        peak = candidates[row, column]
        if peak < 9 * np.sqrt(np.mean(impulse[row] ** 2)):
            return None
        strong = np.flatnonzero(candidates[row, :column + 1] > peak * 0.35)
        first = strong[strong >= column - 260][0]
        start = reference_start + int(timing[first]) - 64
        if start < 0:
            return None
        starts = start + np.arange(SYMBOLS) * SYMBOL
        matrix = self.buffer[starts[:, None] + WINDOW]
        offset = fine + int(COARSE[row])
        rotation = np.exp((-2j * np.pi * offset / FFT_SIZE) * WINDOW).astype(np.complex64)
        spectrum = fft.fft(matrix * rotation, axis=1)[:, CARRIERS]
        diff = spectrum[1:] * spectrum[:-1].conj() * np.complex64(
            np.exp(-2j * np.pi * offset * SYMBOL / FFT_SIZE))
        scale = max(float(np.median(np.abs(diff[:3]))), 1e-20)
        soft = np.concatenate((diff.real, diff.imag), axis=1) / scale
        self.frequency_offset = round(offset * BIN_HZ, 1)
        return np.clip(soft, -8, 8)

    def push(self, samples):
        self.samples_without_frame += len(samples)
        self.buffer = np.concatenate((self.buffer, samples))
        while True:
            if self.candidate is None:
                self.candidate = self.null_end()
                if self.candidate is None:
                    return
            edge = self.candidate
            if len(self.buffer) < edge + SYMBOL * SYMBOLS + GUARD:
                return
            soft = self.symbols(edge)
            self.candidate = None
            if soft is None:
                self.discard(edge)
                continue
            absolute_edge = self.buffer_start + edge
            self.discontinuity = self.previous_edge is not None and abs(absolute_edge - self.previous_edge - FRAME) > 512
            self.previous_edge = absolute_edge
            self.discard(edge + SYMBOL * SYMBOLS - 1024)
            self.samples_without_frame = len(self.buffer)
            yield soft
