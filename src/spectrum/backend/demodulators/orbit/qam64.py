"""Orbit 64-QAM fitting, trellis decoding and repeat recovery."""
from functools import lru_cache

import numpy as np

from .ethernet import decode_ethernet
from .framing import CML_BLOCK_SIZES, CODE
from .mac import decode_orbit_mac


ALTERNATE_QAM_GAINS = (np.exp(1j * np.deg2rad(np.arange(37, 54, 2)))[:, None]
                       * np.linspace(0.88, 1.12, 13))
QAM64_RADIUS = np.sqrt(98)


QAM64_LABELS = np.array([
    [47, 45, 37, 39, 7, 5, 13, 15], [46, 44, 36, 38, 6, 4, 12, 14],
    [42, 40, 32, 34, 2, 0, 8, 10], [43, 41, 33, 35, 3, 1, 9, 11],
    [59, 57, 49, 51, 19, 17, 25, 27], [58, 56, 48, 50, 18, 16, 24, 26],
    [62, 60, 52, 54, 22, 20, 28, 30], [63, 61, 53, 55, 23, 21, 29, 31],
])
QAM64_LEVELS = np.arange(-7, 8, 2)
QAM64_POINTS = (QAM64_LEVELS[None, :] - 1j * QAM64_LEVELS[:, None]).ravel()[
    np.argsort(QAM64_LABELS.ravel())] / QAM64_RADIUS
QAM64_DECODE_GAINS = (np.exp(1j * np.deg2rad(np.arange(34, 57)))[:, None]
                      * np.arange(0.88, 1.36, 0.03))
QAM64_STATES = np.arange(8)
QAM64_PREDECESSORS = np.stack([np.flatnonzero((QAM64_STATES >> 1 & 1) == (state & 1))
                               for state in QAM64_STATES])
QAM64_INPUT_PAIRS = (QAM64_STATES >> 1)[:, None]


def qam64_lattice(symbols):
    coordinates = np.stack((symbols.real, symbols.imag), axis=-1)
    bins = np.clip(np.rint((coordinates + 7) / 2), 0, 7).astype(np.int8)
    ideal = bins * 2 - 7
    return bins, ideal[..., 0] + 1j * ideal[..., 1]


def fit_alternate_64qam(symbols):
    """Identify clean alternate bursts on the observed, pilot-relative square QAM grid."""
    if len(symbols) < 96 or not np.isfinite(symbols).all():
        return None
    # Calibrate on even positions and require agreement on unseen odd positions.
    trials = symbols[::2] * QAM64_RADIUS / ALTERNATE_QAM_GAINS[..., None]
    _, expected = qam64_lattice(trials)
    residual = (trials - expected) * ALTERNATE_QAM_GAINS[..., None]
    gain = ALTERNATE_QAM_GAINS.flat[np.argmin(np.sum(np.abs(residual)**2, axis=-1))]
    bins, expected = qam64_lattice(symbols * QAM64_RADIUS / gain)
    error = np.abs(symbols - expected * gain / QAM64_RADIUS)
    energy = np.linalg.norm(symbols[::2]), np.linalg.norm(symbols[1::2])
    if min(energy) == 0:
        return None
    training_error = np.linalg.norm(error[::2]) / energy[0]
    held_out_error = np.linalg.norm(error[1::2]) / energy[1]
    if max(training_error, held_out_error) > 0.105:
        return None
    for axis in bins.T:
        if np.bincount(axis, minlength=8).min() < 2:
            return None
        if np.count_nonzero(((axis == 0) | (axis == 7)) & (error < 0.10)) < 4:
            return None
    grid_points = len(np.unique(8 * bins[:, 0] + bins[:, 1]))
    if grid_points < 40:
        return None
    last_change = np.flatnonzero(expected != expected[-1])[-1]
    return {"modulation": "64-QAM", "rms_symbol_error_pct": round(float(100 * held_out_error), 1),
            "grid_points": grid_points, "trailing_equal_symbols": len(symbols) - int(last_change) - 1}


@lru_cache(maxsize=1)
def qam64_transitions():
    # Project the six-bit labels onto the 4-QAM trellis constraints.
    # The 64-QAM labels also carry three direct bits. Their masks are in wire order.
    masks = (32, 48, 20)
    projection = [sum(((label & mask).bit_count() & 1) << bit
                      for bit, mask in enumerate((61, 23, 1, 20))) for label in range(64)]
    direct = [sum((((label ^ 53) & mask).bit_count() & 1) << bit
                  for bit, mask in zip((2, 1, 0), masks)) for label in range(64)]
    labels = np.empty((8, 4, 8), dtype=np.uint8)
    for state in range(8):
        for pair in range(4):
            nibble = 5 ^ CODE[1][2 * (state >> 1)] ^ CODE[2][2 * (state & 1)] ^ CODE[0][2 * pair]
            for label, code in enumerate(projection):
                if code in (nibble, nibble ^ 15):
                    labels[state, pair, direct[label]] = label
    return labels


def encode_qam64_header(word):
    labels = qam64_transitions()
    state = 0
    result = []
    for shift in (15, 10, 5, 0):
        value = word >> shift & 31
        pair = ((value >> 1 & 1) ^ (state & 1)) << 1 | ((value & 1) ^ (state >> 2))
        result.append(labels[state, pair, value >> 2])
        state = pair << 1 | (state >> 1 & 1)
    result.append(labels[state, 0, 0])
    result.append(labels[state >> 1 & 1, 0, 0])
    return result


def encode_qam64_blocks(blocks):
    """Map equal-sized rows of bytes to terminated 64-QAM trellis labels."""
    bits = np.unpackbits(blocks, axis=1)
    bits = np.pad(bits, ((0, 0), (0, -bits.shape[1] % 5)))
    inputs = bits.reshape(len(blocks), -1, 5) @ [16, 8, 4, 2, 1]
    labels = qam64_transitions()
    state = np.zeros(len(blocks), dtype=np.uint8)
    encoded = np.empty((len(blocks), inputs.shape[1] + 2), dtype=np.uint8)
    for i, value in enumerate(inputs.T):
        pair = (((value >> 1 & 1) ^ (state & 1)) << 1) | ((value & 1) ^ (state >> 2))
        encoded[:, i] = labels[state, pair, value >> 2]
        state = (pair << 1) | (state >> 1 & 1)
    encoded[:, -2] = labels[state, 0, 0]
    encoded[:, -1] = labels[state >> 1 & 1, 0, 0]
    return encoded


@lru_cache(maxsize=16)
def qam64_headers(symbol_count):
    codewords, descriptors = [], []
    for index, size in enumerate(CML_BLOCK_SIZES):
        width = (8 * size + 4) // 5 + 2
        for count in range(1, (symbol_count - 6) // width + 1):
            if symbol_count - 6 - count * width >= 16:
                continue
            for length in range((count - 1) * size + 1, min(count * size, 2047) + 1):
                descriptor = (index << 11 | length).to_bytes(2, "little")
                prefix = int.from_bytes(descriptor, "big") << 4
                for extra in range(16):
                    codewords.append(encode_qam64_header(prefix | extra))
                    descriptors.append((index, size, width, count, length, extra))
    return np.asarray(codewords, dtype=np.uint8).reshape(-1, 6), descriptors


def decode_qam64_block(distances, size, *, runner_up=False):
    # Viterbi tracks the previous a and b, and b from one step earlier.
    labels = qam64_transitions()
    branch = distances[:, labels]
    branch[-2:, :, :, 1:] = np.inf
    branch[-2:, :, 1:, :] = np.inf
    costs = branch.min(axis=3)
    decisions = branch.argmin(axis=3)
    survivors = np.empty((len(distances), 8), dtype=np.uint8)
    metric = np.full(8, np.inf)
    metric[0] = 0
    prefix_metrics = []
    for position, cost in enumerate(costs):
        if runner_up:
            prefix_metrics.append(metric)
        candidates = metric[QAM64_PREDECESSORS] + cost[QAM64_PREDECESSORS, QAM64_INPUT_PAIRS]
        best = candidates.argmin(axis=1)
        survivors[position] = QAM64_PREDECESSORS[QAM64_STATES, best]
        metric = candidates[QAM64_STATES, best]
    extra_cost = 0.0
    if runner_up:
        # The next path joins the best suffix on a different incoming branch.
        # Its prefix up to that branch is the best path to its predecessor.
        extra_cost = np.inf
        state = 0
        for position in range(len(distances) - 1, -1, -1):
            previous = survivors[position, state]
            pair = state >> 1
            predecessors = QAM64_PREDECESSORS[state]
            options = prefix_metrics[position][predecessors, None] + branch[position, predecessors, pair]
            direct = decisions[position, previous, pair]
            selected = np.searchsorted(predecessors, previous)
            best_cost = options[selected, direct]
            options[selected, direct] = np.inf
            alternative = options.argmin()
            change = options.flat[alternative] - best_cost
            if change < extra_cost:
                extra_cost = change
                predecessor_index, alternate_direct = divmod(int(alternative), 8)
                alternate_position = position
                alternate_previous = predecessors[predecessor_index]
            state = previous
        if not np.isfinite(extra_cost):
            return None, np.inf
    values = np.zeros(len(distances) - 2, dtype=np.uint8)
    state = 0
    for position in range(len(distances) - 1, -1, -1):
        previous = int(survivors[position, state])
        pair = state >> 1
        direct = int(decisions[position, previous, pair])
        if runner_up and position == alternate_position:
            previous, direct = int(alternate_previous), alternate_direct
        if position < len(values):
            a = (pair >> 1) ^ (previous & 1)
            b = (pair & 1) ^ (previous >> 2)
            values[position] = direct << 2 | a << 1 | b
        state = previous
    bits = ((values[:, None] >> np.arange(4, -1, -1)) & 1).ravel()
    return np.packbits(bits[:size * 8]).tobytes(), float(metric[0] + extra_cost)


def decode_qam64_packet(packet, sections, descriptor, symbol_count):
    mac = decode_orbit_mac(packet)
    if not mac or mac["frame_type"] != 4 or "direction" not in mac:
        return None
    ethernet = decode_ethernet(packet)
    if not (ethernet or mac.get("aggregate_children") or mac.get("authentication_tag_bytes")):
        return None
    index, size, width, count, length, extra = descriptor
    return {
        "mac_crc_verified": True, "orbit_mac": mac, "orbit_ethernet": ethernet,
        "host_descriptor": {"length_bytes": length, "block_index": index, "block_bytes": size},
        "host_payload_hex": packet.hex().upper(),
        "header_hex": f'{(index << 11 | length).to_bytes(2, "little").hex().upper()}{extra:X}',
        "header_extra_bits": extra, "body_block_bytes": size, "body_code_verified": True,
        "decoded_sections": [{"bit_count": size * 8, "hex": part.hex().upper()} for part in sections],
        "modulation": "64-QAM", "padding_symbols": symbol_count - 6 - width * count,
    }


def repair_qam64_management(distances, decoded, descriptor):
    _, size, width, count, length, _ = descriptor
    sections = [part for part, _ in decoded]
    verified = {}
    for block, start in enumerate(range(6, 6 + width * count, width)):
        alternate, cost = decode_qam64_block(distances[start:start + width], size, runner_up=True)
        if cost - decoded[block][1] > 0.08:
            continue
        corrected = sections.copy()
        corrected[block] = alternate
        packet = b"".join(corrected)[:length]
        frame = decode_qam64_packet(packet, corrected, descriptor, len(distances))
        if frame is None:
            continue
        ethernet = frame["orbit_ethernet"] or {}
        # An 8-bit CRC alone is too weak to validate a search over extra paths.
        # Require a parsed Orbit management packet with its address echo and IP list.
        if not (ethernet.get("network_message") and ethernet.get("network_authentication")
                and ethernet.get("network_ipv4_entries")):
            continue
        frame["body_recovered_block"] = block + 1
        verified[packet] = frame
    return next(iter(verified.values())) if len(verified) == 1 else None


def decode_alternate_64qam(symbols):
    if len(symbols) < 32 or not np.isfinite(symbols).all():
        return None
    headers, descriptors = qam64_headers(len(symbols))
    if not descriptors:
        return None
    trials = symbols[::2] * QAM64_RADIUS / QAM64_DECODE_GAINS[..., None]
    _, ideal = qam64_lattice(trials)
    errors = np.sum(np.abs((trials - ideal) * QAM64_DECODE_GAINS[..., None])**2, axis=-1)
    gains = QAM64_DECODE_GAINS.ravel()[np.argsort(errors.ravel())[:3]]
    verified = {}
    repair = None
    for gain_index, gain in enumerate(gains):
        distances = np.abs(symbols[:, None] / gain - QAM64_POINTS[None, :])**2
        metrics = distances[np.arange(6), headers].sum(axis=1)
        tried = set()
        bodies = {}
        nearest = np.argsort(metrics)[:4]
        for candidate in nearest:
            _, size, width, count, length, _ = descriptors[candidate]
            if metrics[candidate] > 0.30:
                break
            if (width, length) in tried:
                continue
            tried.add((width, length))
            end = 6 + width * count
            layout = (size, count)
            if layout not in bodies:
                bodies[layout] = [decode_qam64_block(distances[start:start + width], size)
                                  for start in range(6, end, width)]
            decoded = bodies[layout]
            sections = [part for part, _ in decoded]
            packet = b"".join(sections)[:length]
            error = (metrics[candidate] + sum(error for _, error in decoded)) / end
            # Keep the repair search to the best gain and a clearly separated header.
            if (gain_index == 0 and candidate == nearest[0] and metrics[candidate] <= 0.10
                    and metrics[nearest[1]] - metrics[candidate] >= 0.05 and error <= 0.012):
                repair = distances, decoded, descriptors[candidate]
            if error > 0.018 or error > verified.get(packet, (np.inf,))[0]:
                continue
            if (frame := decode_qam64_packet(packet, sections, descriptors[candidate], len(symbols))) is not None:
                verified[packet] = (error, frame)
    if verified:
        return next(iter(verified.values()))[1] if len(verified) == 1 else None
    if repair is not None:
        return repair_qam64_management(*repair)
    return None


def recover_qam64_repeat(symbols, packet):
    """Verify the waveform of an earlier burst against a later ordinary MAC."""
    length = len(packet)
    if length < 32:
        return None
    # The observed firmware profile minimizes body padding and favors the
    # larger block on ties. Keep the ordinary decoder's broader search intact.
    index = min(range(12, 19), key=lambda i: (-length % CML_BLOCK_SIZES[i], -i))
    size = CML_BLOCK_SIZES[index]
    count = (length + size - 1) // size
    width = (8 * size + 4) // 5 + 2
    end = 6 + width * count
    if count < 4 or not 0 <= len(symbols) - end < 16:
        return None
    if not np.isfinite(symbols).all():
        return None

    blocks = np.frombuffer(packet.ljust(count * size, b"\x00"), dtype=np.uint8).reshape(count, size)
    expected = QAM64_POINTS[encode_qam64_blocks(blocks)]
    received = symbols[6:end].reshape(count, width)
    # In particular, require all the body blocks to agree. Known zero-filled
    # sections alone can look similar across unrelated management packets.
    cross = np.sum(expected.conj() * received, axis=1)
    power = np.sum(np.abs(expected)**2, axis=1)
    normalization = np.sqrt(power * np.sum(np.abs(received)**2, axis=1))
    if (np.any(normalization == 0) or np.any(np.abs(cross) < 0.83 * normalization)
            or abs(cross[1:].sum()) < 0.94 * normalization[1:].sum()):
        return None

    headers, descriptors = qam64_headers(len(symbols))
    expected_header = QAM64_POINTS[headers]
    # Fit disjoint body blocks and leave the measured header and first body
    # block out of both gain estimates.
    middle = 1 + (count - 1) // 2
    gains = (cross[1:middle].sum() / power[1:middle].sum(), cross[middle:].sum() / power[middle:].sum())
    selected = []
    for gain in gains:
        metric = np.sum(np.abs(symbols[:6] / gain - expected_header)**2, axis=1)
        best = int(metric.argmin())
        descriptor = descriptors[best]
        if metric[best] > 0.30 or descriptor[:5] != (index, size, width, count, length):
            return None
        selected.append(descriptor)
    if selected[0] != selected[1]:
        return None

    # Estimate the two bytes from the first block independently of the
    # reference checksum. A matching CRC from the reference alone is weak.
    candidates = np.repeat(blocks[:1], 8192, axis=0)
    choices = np.arange(len(candidates))
    candidates[:, 0] = choices % 256
    candidates[:, 1] = 4 + 8 * (choices // 256)
    first_block = QAM64_POINTS[encode_qam64_blocks(candidates)]
    for gain in gains:
        costs = np.sum(np.abs(received[0] / gain - first_block)**2, axis=1)
        best = int(costs.argmin())
        if not np.array_equal(candidates[best, :2], blocks[0, :2]):
            return None
        if np.partition(costs, 1)[1] - costs[best] < 0.03:
            return None
    return decode_qam64_packet(packet, [block.tobytes() for block in blocks], selected[0], len(symbols))
