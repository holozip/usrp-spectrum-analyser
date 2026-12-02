"""Recover RDS timing and differential bits from the broadcast FM baseband."""
from collections import deque

import numpy as np

from .coding import (
    BIPHASE_TEMPLATE, BIT_WEIGHTS, BLOCK_BITS, GROUP_BITS, GROUP_SAMPLES, OFFSETS, OFFSET_C_PRIME,
    RDS_RATE, SAMPLES_PER_BIT, checkword, recover_word,
)
from .groups import RdsGroups, RdsStation


QUALITY_SECONDS = 5


class RdsDecoder:
    """Recover biphase symbol timing and differential bits from complex baseband."""

    def __init__(self, station=None):
        self.history = np.zeros(len(BIPHASE_TEMPLATE) - 1, dtype=np.complex64)
        self.last_matched = np.zeros(SAMPLES_PER_BIT, dtype=np.complex64)
        self.carrier_axis = 0j
        self.carrier_energy = 0.0
        self.sample_index = 0
        self.groups = [RdsGroups() for _ in range(SAMPLES_PER_BIT)]
        self.soft = np.empty(0, dtype=np.float32)
        self.last_group_sample = -GROUP_SAMPLES
        self.station = station if station is not None else RdsStation()
        self.block_quality = deque()

    def process(self, baseband, pilot_locked=False):
        block_size = RDS_RATE // 50
        for start in range(0, len(baseband), block_size):
            self.process_block(baseband[start:start + block_size], pilot_locked)

    def process_block(self, baseband, pilot_locked):
        samples = np.concatenate((self.history, baseband))
        self.history = samples[-len(self.history):].copy()
        matched = np.correlate(samples, BIPHASE_TEMPLATE, mode="valid")
        # Squaring removes BPSK polarity. Smooth the carrier axis across
        # reads so a weak subcarrier isn't estimated from one noisy block.
        time_constant = 0.2 if pilot_locked else 0.035
        weight = -np.expm1(-len(matched) / (time_constant * RDS_RATE))
        self.carrier_axis += weight * (np.mean(matched ** 2) - self.carrier_axis)
        self.carrier_energy += weight * (np.mean(np.abs(matched) ** 2) - self.carrier_energy)
        adjacent = np.concatenate((self.last_matched, matched))
        self.last_matched = adjacent[-SAMPLES_PER_BIT:].copy()
        threshold = 0.06 if pilot_locked else 0.1
        if abs(self.carrier_axis) > threshold * self.carrier_energy:
            base = (adjacent * np.exp(-0.5j * np.angle(self.carrier_axis))).real
            first, second = base[SAMPLES_PER_BIT:], base[:-SAMPLES_PER_BIT]
            scores = np.copysign(np.minimum(np.abs(first), np.abs(second)), first * second)
        else:
            product = (matched * adjacent[:-SAMPLES_PER_BIT].conj()).real
            scores = np.copysign(np.sqrt(np.abs(product)), product)
        changes = scores < 0
        # Let CRC-verified groups choose between all sampled timing phases.
        for phase, groups in enumerate(self.groups):
            first = (phase - self.sample_index) % SAMPLES_PER_BIT
            for bit in changes[first::SAMPLES_PER_BIT]:
                groups.push(bit)
        self.sample_index += len(matched)
        while self.block_quality and self.block_quality[0][0] <= self.sample_index - QUALITY_SECONDS * RDS_RATE:
            self.block_quality.popleft()
        self.soft = np.concatenate((self.soft, scores))[-2 * GROUP_SAMPLES:]
        phase, lane = self.best_station()
        if lane.locked:
            if self.station.pi != lane.pi:
                self.block_quality.clear()
            self.station.identify(lane.pi)
            self.recover_group(phase, lane.alignment)
            # A locked timing phase can provide the first verified fragments
            # while the shared decoder is still acquiring the message.
            text = self.station.text
            if text.version is None and lane.text.version is not None:
                text.version = lane.text.version
                text.rt.update(lane.text.rt)

    def best_station(self):
        return max(enumerate(self.groups), key=lambda item: (
            item[1].locked, item[1].has_station, item[1].valid_groups, item[1].last_verified or 0,
        ))

    def recover_group(self, phase, alignment):
        # Every timing phase has a different bit counter origin. Convert the
        # reference phase's D boundary to a common sample index before merging.
        boundary = (alignment - 1 + 3 * BLOCK_BITS) * SAMPLES_PER_BIT + phase
        latest = self.sample_index - SAMPLES_PER_BIT
        end = latest - (latest - boundary) % GROUP_SAMPLES
        start = self.sample_index - len(self.soft)
        first = end - (GROUP_BITS - 1) * SAMPLES_PER_BIT - SAMPLES_PER_BIT // 2
        if first < start or end - self.last_group_sample < GROUP_SAMPLES // 2:
            return
        self.last_group_sample = end
        indices = first - start + np.arange(SAMPLES_PER_BIT)[:, None] + SAMPLES_PER_BIT * np.arange(GROUP_BITS)
        soft = self.soft[indices].reshape(SAMPLES_PER_BIT, 4, BLOCK_BITS)
        words = (soft < 0) @ BIT_WEIGHTS
        syndromes = np.fromiter((checkword(int(word)) for word in words.flat), dtype=np.int32).reshape(words.shape)
        first_word, first_exact = recover_word(words[:, 0], syndromes[:, 0], soft[:, 0], OFFSETS[0])
        control, control_exact = recover_word(words[:, 1], syndromes[:, 1], soft[:, 1], OFFSETS[1])
        third_offset = OFFSET_C_PRIME if control is not None and control & 0x800 else OFFSETS[2]
        if not control_exact and not np.any(syndromes[:, 2] == third_offset):
            # With an uncertain block B, prefer any exact C or C' candidate.
            other_offset = OFFSETS[2] if third_offset == OFFSET_C_PRIME else OFFSET_C_PRIME
            if np.any(syndromes[:, 2] == other_offset):
                third_offset = other_offset
        third, third_exact = recover_word(words[:, 2], syndromes[:, 2], soft[:, 2], third_offset)
        fourth, fourth_exact = recover_word(words[:, 3], syndromes[:, 3], soft[:, 3], OFFSETS[3])
        blocks = ((first_word, first_exact), (control, control_exact), (third, third_exact), (fourth, fourth_exact))
        passed = sum(exact for _, exact in blocks)
        rejected = sum(word is None for word, _ in blocks)
        self.block_quality.append((end, passed, len(blocks) - passed - rejected, rejected))
        identities = words[syndromes[:, 0] == OFFSETS[0], 0] >> 10
        if len(identities) and self.station.pi not in identities:
            return
        if control is None or control >> 12 not in (0, 2):
            return
        if control >> 12 == 0 and not control & 0x800 and control_exact and third_exact and third_offset == OFFSETS[2]:
            self.station.alternatives.add(third)
        if third_offset != OFFSETS[2] or (control >> 12 == 2 and control & 0x800):
            third, third_exact = None, False
        center = SAMPLES_PER_BIT // 2
        data_soft = np.mean(soft[center - 2:center + 3, 2:], axis=0)
        self.station.text.add(control, third, fourth, control_exact, third_exact, fourth_exact,
                              pi_exact=self.station.pi in identities, soft=data_soft)

    def snapshot(self):
        _, best = self.best_station()
        state = best.snapshot()
        if self.station.pi is not None:
            pi = f"{self.station.pi:04X}"
            same_station = state["pi"] == pi
            text = self.station.text.snapshot()
            if same_station and text["ps"] is None:
                text["ps"] = state["ps"]
            state.update(text, pi=pi, locked=same_station and state["locked"])
            if not same_station:
                state.update(pty=None, tp=None, ta=None)
        state["alternative_frequencies_hz"] = self.station.alternatives.snapshot()
        state["block_quality"] = None
        if self.block_quality:
            _, passed, corrected, rejected = map(sum, zip(*self.block_quality))
            state["block_quality"] = {"window_seconds": QUALITY_SECONDS,
                                      "passed": passed, "corrected": corrected, "rejected": rejected}
        return state
