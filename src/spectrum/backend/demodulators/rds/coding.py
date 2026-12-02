"""RDS block coding, waveform matching and soft error correction."""
from collections import Counter, defaultdict
from itertools import combinations

import numpy as np


RDS_RATE = 19_000
SAMPLES_PER_BIT = 16
BIT_RATE = RDS_RATE / SAMPLES_PER_BIT
BLOCK_BITS = 26
GROUP_BITS = 4 * BLOCK_BITS
GROUP_SAMPLES = GROUP_BITS * SAMPLES_PER_BIT


CHECK_MASK = (1 << BLOCK_BITS) - 1
GENERATOR = 0x5B9
OFFSETS = (0x0FC, 0x198, 0x168, 0x1B4)
OFFSET_C_PRIME = 0x350
BLOCK_INDEX = {**{offset: index for index, offset in enumerate(OFFSETS)}, OFFSET_C_PRIME: 2}


def checkword(bits):
    # Remainder modulo the RDS generator polynomial, IEC 62106 / NRSC annex A.
    while bits.bit_length() > 10:
        bits ^= GENERATOR << (bits.bit_length() - 11)
    return bits


SINGLE_BIT_ERRORS = {checkword(1 << index): 1 << index for index in range(BLOCK_BITS)}
OUTGOING_BIT = checkword(1 << BLOCK_BITS)
BIT_WEIGHTS = 1 << np.arange(BLOCK_BITS - 1, -1, -1, dtype=np.int32)


def burst_errors():
    # The shortened RDS code can correct a single burst spanning up to five
    # bits. Use a correction only when the demodulator marks those bits weak.
    errors = {}
    for span in range(1, 6):
        patterns = (1,) if span == 1 else (1 << (span - 1) | middle << 1 | 1 for middle in range(1 << (span - 2)))
        for pattern in patterns:
            for shift in range(BLOCK_BITS - span + 1):
                mask = pattern << shift
                indices = [index for index, weight in enumerate(BIT_WEIGHTS) if int(weight) & mask]
                errors[checkword(mask)] = (mask, indices)
    return errors


BURST_ERRORS = burst_errors()
SYMBOL_FLIPS = np.r_[0, BIT_WEIGHTS] ^ np.r_[BIT_WEIGHTS, 0]
SYMBOL_SYNDROMES = np.array([checkword(int(mask)) for mask in SYMBOL_FLIPS])
WEAK_SYMBOLS = 8
WEAK_COMBINATIONS = tuple(np.array(list(combinations(range(WEAK_SYMBOLS), count))) for count in (1, 2, 3))


def biphase_template():
    # RDS uses two opposite impulses half a bit apart, shaped by a
    # cosine low-pass (NRSC-4, section 1.7). Keep four bits of its impulse response.
    fft_size = 1024
    frequency = np.fft.fftfreq(fft_size) * SAMPLES_PER_BIT
    response = np.where(abs(frequency) < 2, np.cos(np.pi * frequency / 4), 0)
    pulse = np.fft.fftshift(np.fft.ifft(response * 2j * np.sin(np.pi * frequency / 2))).real
    middle = fft_size // 2
    half = 2 * SAMPLES_PER_BIT
    return pulse[middle - half:middle + half + 1].astype(np.float32)


BIPHASE_TEMPLATE = biphase_template()


def recover_word(words, syndromes, soft, offset):
    exact = Counter(int(word) >> 10 for word in words[syndromes == offset])
    if exact:
        options = exact.most_common(2)
        if len(options) == 1 or options[0][1] > options[1][1]:
            return options[0][0], True
        return None, False

    reliability = np.abs(soft)
    baseline = np.maximum(np.median(reliability, axis=1), 1e-12)
    candidates = weak_symbols(words, syndromes ^ offset, reliability / baseline[:, None])
    if candidates:
        ranked = sorted(candidates, key=lambda word: (-len(candidates[word]), min(candidates[word].values())))
        return ranked[0], False
    candidates = defaultdict(list)
    for word, syndrome, values, typical in zip(words, syndromes, reliability, baseline):
        burst = BURST_ERRORS.get(int(syndrome) ^ offset)
        if burst is None:
            continue
        mask, indices = burst
        cost = float(np.sum(values[indices]) / typical)
        if cost <= 0.65:
            candidates[(int(word) ^ mask) >> 10].append(cost)
    if not candidates:
        return None, False
    ranked = sorted(candidates, key=lambda word: (-len(candidates[word]), min(candidates[word])))
    first = candidates[ranked[0]]
    if len(ranked) > 1:
        second = candidates[ranked[1]]
        if len(first) == len(second) and min(second) - min(first) < 0.15:
            return None, False
    return ranked[0], False


def weak_symbols(words, errors, reliability):
    # An uncertain differential BPSK symbol can corrupt two adjacent bits.
    # Try the weakest symbols against the block syndrome before display-level
    # repetition checks. Each timing phase contributes at most one vote.
    left = np.pad(reliability, ((0, 0), (1, 0)))
    right = np.pad(reliability, ((0, 0), (0, 1)))
    confidence = np.maximum(left, right)
    weak = np.argpartition(confidence, WEAK_SYMBOLS - 1, axis=1)[:, :WEAK_SYMBOLS]
    candidates = defaultdict(dict)
    for combination in WEAK_COMBINATIONS:
        symbols = weak[:, combination]
        costs = np.sum(np.take_along_axis(confidence[:, None, :], symbols, axis=2), axis=2)
        checks = np.bitwise_xor.reduce(SYMBOL_SYNDROMES[symbols], axis=2)
        for phase, choice in np.argwhere((checks == errors[:, None]) & (costs <= 1.15)):
            mask = int(np.bitwise_xor.reduce(SYMBOL_FLIPS[symbols[phase, choice]]))
            word = (int(words[phase]) ^ mask) >> 10
            cost = float(costs[phase, choice])
            candidates[word][phase] = min(cost, candidates[word].get(phase, cost))
    return candidates
