"""Punctured convolutional coding and energy dispersal (EN 300 401)."""
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


POLYNOMIALS = (0o155, 0o117, 0o123, 0o155)
BRANCH_SIGNS = np.array([[1 - 2 * ((register & poly).bit_count() % 2)
                          for poly in POLYNOMIALS] for register in range(128)], dtype=np.float32)
PUNCTURE_ORDER = (0, 4, 2, 6, 1, 5, 3, 7)
TIME_DELAYS = np.array([int(f"{index:04b}"[::-1], 2) for index in range(16)])


def _viterbi(soft, signs):
    metrics = np.full(64, -1e9, dtype=np.float32)
    metrics[0] = 0
    updated = np.empty_like(metrics)
    choices = np.empty((len(soft), 64), dtype=np.uint8)
    for index in range(len(soft)):
        for state in range(64):
            first = metrics[state >> 1]
            second = metrics[(state >> 1) + 32]
            for bit in range(4):
                first += signs[state, bit] * soft[index, bit]
                second += signs[state + 64, bit] * soft[index, bit]
            take_second = second > first
            choices[index, state] = take_second
            updated[state] = second if take_second else first
        metrics, updated = updated, metrics
    state = 0
    bits = np.empty(len(soft), dtype=np.uint8)
    for index in range(len(soft) - 1, -1, -1):
        bits[index] = state & 1
        state = (state >> 1) + 32 * choices[index, state]
    return bits[:-6]


viterbi = njit(_viterbi, nogil=True) if njit else _viterbi


def puncture_vector(index):
    width, remainder = divmod(index + 8, 8)
    counts = np.full(8, width)
    counts[list(PUNCTURE_ORDER[:remainder])] += 1
    return (np.arange(4) < counts[:, None]).ravel()


@lru_cache(maxsize=128)
def puncture_mask(profile):
    return np.concatenate([np.tile(puncture_vector(index), blocks * 4)
                           for blocks, index in profile if blocks]
                          + [np.tile([True, True, False, False], 6)])


@lru_cache(maxsize=128)
def dispersal(length):
    bits = np.empty(length, dtype=np.uint8)
    register = 0x1ff
    for index in range(length):
        bit = ((register >> 8) ^ (register >> 4)) & 1
        bits[index] = bit
        register = ((register << 1) | bit) & 0x1ff
    return bits


def decode(soft, profile, padding=0):
    mask = puncture_mask(profile)
    mother = np.zeros(len(mask), dtype=np.float32)
    mother[mask] = soft[:len(soft) - padding]
    bits = viterbi(mother.reshape(-1, 4), BRANCH_SIGNS)
    return np.packbits(bits ^ dispersal(len(bits))).tobytes()


FIC_PROFILE = ((21, 16), (3, 15))


@dataclass(frozen=True)
class Subchannel:
    start: int
    size: int
    bitrate: int
    profile: tuple
    padding: int = 0

    def decode(self, soft):
        return decode(soft, self.profile, self.padding)


def eep(start, size, option, level):
    if option not in (0, 1):
        return None
    factor = ((12, 8, 6, 4), (27, 21, 18, 15))[option][level]
    units, remainder = divmod(size, factor)
    if not units or remainder:
        return None
    if option:
        index = (10, 6, 4, 2)[level]
        profile = ((24 * units - 3, index), (3, index - 1))
    else:
        profile = (
            ((6 * units - 3, 24), (3, 23)),
            ((5, 13), (1, 12)) if units == 1 else ((2 * units - 3, 14), (4 * units + 3, 13)),
            ((6 * units - 3, 8), (3, 7)),
            ((4 * units - 3, 3), (2 * units + 3, 2)),
        )[level]
    return Subchannel(start, size, units * (32 if option else 8), profile)


def uep(start, index):
    size, bitrate, lengths, indices, padding = UEP[index]
    return Subchannel(start, size, bitrate, tuple(zip(lengths, indices)), padding)


class TimeDeinterleaver:
    def __init__(self, size):
        self.history = np.zeros((16, size), dtype=np.float32)
        self.columns = np.arange(size)
        self.delays = TIME_DELAYS[self.columns % 16]
        self.frames = 0

    def push(self, soft):
        frame = self.frames
        self.frames += 1
        self.history[frame % 16] = soft
        if frame >= 15:
            return self.history[(frame - 15 + self.delays) % 16, self.columns]


UEP = (
    (16, 32, (3, 4, 17, 0), (5, 3, 2, 0), 0),
    (21, 32, (3, 3, 18, 0), (11, 6, 5, 0), 0),
    (24, 32, (3, 4, 14, 3), (15, 9, 6, 8), 0),
    (29, 32, (3, 4, 14, 3), (22, 13, 8, 13), 0),
    (35, 32, (3, 5, 13, 3), (24, 17, 12, 17), 4),
    (24, 48, (4, 3, 26, 3), (5, 4, 2, 3), 0),
    (29, 48, (3, 4, 26, 3), (9, 6, 4, 6), 0),
    (35, 48, (3, 4, 26, 3), (15, 10, 6, 9), 4),
    (42, 48, (3, 4, 26, 3), (24, 14, 8, 15), 0),
    (52, 48, (3, 5, 25, 3), (24, 18, 13, 18), 0),
    (29, 56, (6, 10, 23, 3), (5, 4, 2, 3), 0),
    (35, 56, (6, 10, 23, 3), (9, 6, 4, 5), 0),
    (42, 56, (6, 12, 21, 3), (16, 7, 6, 9), 0),
    (52, 56, (6, 10, 23, 3), (23, 13, 8, 13), 8),
    (32, 64, (6, 9, 31, 2), (5, 3, 2, 3), 0),
    (42, 64, (6, 9, 33, 0), (11, 6, 5, 0), 0),
    (48, 64, (6, 12, 27, 3), (16, 8, 6, 9), 0),
    (58, 64, (6, 10, 29, 3), (23, 13, 8, 13), 8),
    (70, 64, (6, 11, 28, 3), (24, 18, 12, 18), 4),
    (40, 80, (6, 10, 41, 3), (6, 3, 2, 3), 0),
    (52, 80, (6, 10, 41, 3), (11, 6, 5, 6), 0),
    (58, 80, (6, 11, 40, 3), (16, 8, 6, 7), 0),
    (70, 80, (6, 10, 41, 3), (23, 13, 8, 13), 8),
    (84, 80, (6, 10, 41, 3), (24, 17, 12, 18), 4),
    (48, 96, (7, 9, 53, 3), (5, 4, 2, 4), 0),
    (58, 96, (7, 10, 52, 3), (9, 6, 4, 6), 0),
    (70, 96, (6, 12, 51, 3), (16, 9, 6, 10), 4),
    (84, 96, (6, 10, 53, 3), (22, 12, 9, 12), 0),
    (104, 96, (6, 13, 50, 3), (24, 18, 13, 19), 0),
    (58, 112, (14, 17, 50, 3), (5, 4, 2, 5), 0),
    (70, 112, (11, 21, 49, 3), (9, 6, 4, 8), 0),
    (84, 112, (11, 23, 47, 3), (16, 8, 6, 9), 0),
    (104, 112, (11, 21, 49, 3), (23, 12, 9, 14), 4),
    (64, 128, (12, 19, 62, 3), (5, 3, 2, 4), 0),
    (84, 128, (11, 21, 61, 3), (11, 6, 5, 7), 0),
    (96, 128, (11, 22, 60, 3), (16, 9, 6, 10), 4),
    (116, 128, (11, 21, 61, 3), (22, 12, 9, 14), 0),
    (140, 128, (11, 20, 62, 3), (24, 17, 13, 19), 8),
    (80, 160, (11, 19, 87, 3), (5, 4, 2, 4), 0),
    (104, 160, (11, 23, 83, 3), (11, 6, 5, 9), 0),
    (116, 160, (11, 24, 82, 3), (16, 8, 6, 11), 0),
    (140, 160, (11, 21, 85, 3), (22, 11, 9, 13), 0),
    (168, 160, (11, 22, 84, 3), (24, 18, 12, 19), 0),
    (96, 192, (11, 20, 110, 3), (6, 4, 2, 5), 0),
    (116, 192, (11, 22, 108, 3), (10, 6, 4, 9), 0),
    (140, 192, (11, 24, 106, 3), (16, 10, 6, 11), 0),
    (168, 192, (11, 20, 110, 3), (22, 13, 9, 13), 8),
    (208, 192, (11, 21, 109, 3), (24, 20, 13, 24), 0),
    (116, 224, (12, 22, 131, 3), (8, 6, 2, 6), 4),
    (140, 224, (12, 26, 127, 3), (12, 8, 4, 11), 0),
    (168, 224, (11, 20, 134, 3), (16, 10, 7, 9), 0),
    (208, 224, (11, 22, 132, 3), (24, 16, 10, 15), 0),
    (232, 224, (11, 24, 130, 3), (24, 20, 12, 20), 4),
    (128, 256, (11, 24, 154, 3), (6, 5, 2, 5), 0),
    (168, 256, (11, 24, 154, 3), (12, 9, 5, 10), 4),
    (192, 256, (11, 27, 151, 3), (16, 10, 7, 10), 0),
    (232, 256, (11, 22, 156, 3), (24, 14, 10, 13), 8),
    (280, 256, (11, 26, 152, 3), (24, 19, 14, 18), 4),
    (160, 320, (11, 26, 200, 3), (8, 5, 2, 6), 4),
    (208, 320, (11, 25, 201, 3), (13, 9, 5, 10), 8),
    (280, 320, (11, 26, 200, 3), (24, 17, 9, 17), 0),
    (192, 384, (11, 27, 247, 3), (8, 6, 2, 7), 0),
    (280, 384, (11, 24, 250, 3), (16, 9, 7, 10), 4),
    (416, 384, (12, 28, 245, 3), (24, 20, 14, 23), 8),
)
