"""Find and decode Orbit bursts from streaming narrowband complex samples."""
from collections import deque

import numpy as np

from ..dsp import signal
from ..modes import AUDIO_RATE
from .framing import ALTERNATE_SYNC, POINTS, SYNC, decode_frame, pilot_pairs
from .qam64 import decode_alternate_64qam, fit_alternate_64qam, recover_qam64_repeat


UPSAMPLE = 5
RATE = AUDIO_RATE * UPSAMPLE
SYMBOL = RATE // 10_000
WINDOW = AUDIO_RATE // 2000
QUIET_WINDOWS = 3
MAX_WINDOWS = 500
BURST_POWER_RATIO = 7


ALTERNATE_PILOT_PAIRS = 3


QAM64_REPEAT_WINDOW = RATE // 10


def extend_alternate_pilots(pilots, prefix):
    """Verify a candidate pilot train against recent gain and phase, allowing one weak pair."""
    gains = pilots.mean(axis=1)
    phases = np.angle(gains)
    recent = list(range(max(0, prefix - 4), prefix))
    scale = np.median(np.abs(gains[recent]))
    if scale <= 0:
        return None
    verified = np.ones(len(pilots), dtype=bool)
    missed = False
    for index in range(prefix, len(pilots)):
        first, last = recent[0], recent[-1]
        drift = np.angle(np.exp(1j * (phases[last] - phases[first]))) / (last - first)
        drift = np.clip(drift, -0.2, 0.2)
        predicted = scale * np.exp(1j * (phases[last] + (index - last) * drift))
        relative = pilots[index] / predicted
        if np.max(np.abs(relative - 1)) > 0.58 or abs(relative[0] - relative[1]) > 0.55:
            # The envelope must agree with two verified closing pairs.
            if missed or index >= len(pilots) - 2:
                return None
            verified[index] = False
            missed = True
        else:
            recent = recent[-3:] + [index]
    return np.flatnonzero(verified)


def has_alternate_end_marker(iq, last_pilot, closing_gains):
    offsets = np.arange(2, 6)
    sites = last_pilot + offsets * SYMBOL
    scale = np.median(np.abs(closing_gains))
    if sites[-1] >= len(iq) or scale <= 0:
        return False
    drift = np.angle(closing_gains[1] * closing_gains[0].conj()) / 18
    phase = np.angle(closing_gains[1]) + (offsets - 0.5) * drift
    symbols = iq[sites] * np.exp(-1j * phase) / scale
    return np.max(np.abs(symbols[:2] - [1, -1])) <= 0.55 and np.max(np.abs(symbols[2:])) <= 0.58


class VhfQpskDecoder:
    """Detect bursts in 48 kS/s IQ, then require the observed sync, pilots and header."""

    def __init__(self):
        self.taps = signal.firwin(161, 7200, fs=RATE)
        self.remainder = np.empty(0, dtype=np.complex64)
        self.preroll = deque(maxlen=6)
        self.burst = []
        self.lead = 0
        self.quiet = 0
        self.floor = None
        self.discard = False
        self.processed_samples = 0
        self.previous_frame = None
        self.pending_qam64 = deque(maxlen=4)

    def _identify_alternate(self, iq, sites, trial, norm):
        pilot = POINTS[ALTERNATE_SYNC]
        correlation = np.abs(np.sum(trial * pilot.conj(), axis=1)) / norm
        best = np.argmax(correlation)
        if correlation[best] < 0.9:
            return None
        anchor = sites[best]
        positions = len(SYNC) + 18 * np.arange(ALTERNATE_PILOT_PAIRS)[:, None] + [0, 1]
        tail = anchor + positions * SYMBOL
        if tail[-1, -1] >= len(iq):
            return None
        reference = np.vdot(pilot, trial[best]) / len(pilot)
        rotation = np.exp(-1j * np.angle(reference))
        sync_labels = np.rint(np.angle(trial[best] * rotation) / (np.pi / 2)).astype(int) % 4
        if not np.array_equal(sync_labels, ALTERNATE_SYNC):
            return None
        # An alternate burst mirrors the sync, then rotates the ensuing
        # pilots by 180 degrees relative to that sync reference.
        pilot_labels = np.rint(np.angle(iq[tail] * rotation) / (np.pi / 2)).astype(int) % 4
        if not np.array_equal(pilot_labels, (pilot_pairs(ALTERNATE_PILOT_PAIRS) + 2) % 4):
            return None
        power = np.convolve(np.abs(iq)**2, np.ones(69) / 69, mode="same")
        level = np.median(power[anchor - 16 * SYMBOL:anchor]) / 2
        end = np.flatnonzero(power[anchor:] >= level)
        if not len(end):
            return None
        last_symbol = end[-1] // SYMBOL
        extended_positions = np.arange(positions[-1, 0], last_symbol, 18)
        count = ALTERNATE_PILOT_PAIRS
        if len(extended_positions) > 1:
            extended_pilots = iq[anchor + (extended_positions[:, None] + [0, 1]) * SYMBOL]
            expected = -POINTS[pilot_pairs(count + len(extended_positions) - 1)[count - 1:]] * reference
            relative = extended_pilots / expected
            # Check each pair against the previous pair's phase so residual carrier drift can accumulate.
            previous = np.exp(1j * np.angle(relative[:-1].mean(axis=1)))
            mismatches = np.flatnonzero(np.any(np.abs(relative[1:] - previous[:, None]) > 0.5, axis=1))
            count += int(mismatches[0]) if len(mismatches) else len(previous)
        duration = round(float(end[-1] / SYMBOL + 24.5) / 10, 2)
        # A pilot interval spans 1.8 ms on the observed symbol grid.
        candidate_span = round((duration - 3.5) / 1.8)
        envelope_matches = 2.75 <= duration - candidate_span * 1.8 <= 4.25
        span = count
        if candidate_span >= count + 2 and envelope_matches:
            last_site = len(SYNC) + 18 * (candidate_span - 1) + 1
            if anchor + last_site * SYMBOL < len(iq):
                span = candidate_span
        pilot_sites = len(SYNC) + 18 * np.arange(span)
        # Express the data in the normal pilot phase convention.
        pilots = iq[anchor + (pilot_sites[:, None] + [0, 1]) * SYMBOL] * POINTS[pilot_pairs(span)].conj()
        gains = pilots.mean(axis=1)
        verified = extend_alternate_pilots(pilots, count) if span > count else None
        end_marker = verified is not None and has_alternate_end_marker(
            iq, anchor + pilot_sites[span - 1] * SYMBOL, gains[span - 2:span],
        )
        if not end_marker:
            verified = np.arange(count)
            span = count
            end_marker = envelope_matches and count == candidate_span and has_alternate_end_marker(
                iq, anchor + pilot_sites[count - 1] * SYMBOL, gains[count - 2:count],
            )
        pilot_gain = gains[verified]
        phases = np.unwrap(np.angle(pilot_gain))
        data_sites = (pilot_sites[:span - 1, None] + np.arange(2, 18)).ravel()
        data_phase = np.interp(data_sites, pilot_sites[verified] + 0.5, phases)
        scale = max(np.median(np.abs(pilot_gain)), 1e-15)
        data = iq[anchor + data_sites * SYMBOL] * np.exp(-1j * data_phase) / scale
        frame = {
            "phy_variant": "alternate_sync", "pilot_pairs": len(verified),
            "duration_ms": duration, "sync_correlation": round(float(correlation[best]), 3),
            "data_symbol_samples": np.stack((data.real, data.imag), axis=1).round(5).tolist(),
        }
        if len(verified) < span:
            frame["unverified_pilot_pair"] = int(np.flatnonzero(np.diff(verified) > 1)[0]) + 2
        if end_marker:
            frame["end_marker_verified"] = True
            if (fit := fit_alternate_64qam(data)) is not None:
                frame["constellation_fit"] = fit
            if (decoded := decode_alternate_64qam(data)) is not None:
                frame.update(decoded)
                frame["symbol_count"] = 50 + span * 2 + len(data)
        return frame, anchor

    def _decode_symbols(self, iq, start, tone):
        # Fit the unmodulated opening tone before locating the 24-symbol sync.
        axis = np.arange(len(tone))
        drift = np.polyfit(axis, np.unwrap(np.angle(tone)), 1)[0] - 2 * np.pi * 2500 / RATE
        iq = iq * np.exp(-1j * drift * np.arange(len(iq)))
        sites = start + np.arange(330, 880)
        sites = sites[sites + (len(SYNC) - 1) * SYMBOL < len(iq)]
        if not len(sites):
            return None
        pilot = POINTS[SYNC]
        trial = iq[sites[:, None] + np.arange(len(SYNC)) * SYMBOL]
        norm = np.maximum(np.linalg.norm(trial, axis=1) * np.sqrt(len(SYNC)), 1e-15)
        correlation = np.abs(np.sum(trial * pilot.conj(), axis=1)) / norm
        best = np.argmax(correlation)
        if correlation[best] < 0.9:
            return self._identify_alternate(iq, sites, trial, norm)
        anchor = sites[best]
        # The tail falls on an 18-symbol grid. Use the envelope to pick the
        # length and require the corresponding closing pilot pair.
        power = np.convolve(np.abs(iq)**2, np.ones(69) / 69, mode="same")
        level = np.median(power[anchor - 16 * SYMBOL:anchor]) / 2
        end = np.flatnonzero(power[anchor:] >= level)
        if not len(end):
            return None
        last_symbol = end[-1] / SYMBOL + 32
        periods = round((last_symbol - 95) / 18)
        if periods < 0 or abs(last_symbol - (95 + 18 * periods)) > 3:
            return None
        count = 88 + 18 * periods
        last_pilot = anchor + (60 + 18 * periods + 1) * SYMBOL
        if last_pilot >= len(iq):
            return None
        waveform = iq[anchor:last_pilot + 1:SYMBOL]
        waveform *= np.exp(-1j * np.angle(np.vdot(pilot, waveform[:len(pilot)])))
        phasor = (waveform / np.maximum(np.abs(waveform), 1e-15))**4
        kernel = np.ones(19)
        track = np.unwrap(np.angle(np.convolve(phasor, kernel, mode="same"))) / 4
        track -= np.rint(np.median(track[:len(pilot)]) / (np.pi / 2)) * np.pi / 2
        soft = waveform * np.exp(-1j * track)
        symbols = np.rint(np.angle(soft) / (np.pi / 2)).astype(int) % 4
        frame = decode_frame(symbols, count, soft)
        if frame is not None:
            frame["duration_ms"] = round(float(last_symbol - 7.5) / 10, 2)
            frame["sync_correlation"] = round(float(correlation[best]), 3)
            return frame, anchor
        return None

    def _decode(self, raw, first):
        if len(raw) < AUDIO_RATE * 0.008:
            return None
        iq = signal.resample_poly(raw, UPSAMPLE, 1, window=self.taps)
        start = first * UPSAMPLE
        decoded = self._decode_symbols(iq, start, iq[start + 120:start + 420])
        if decoded is None:
            # An early energy trigger can put the transmitter ramp in the first tone window.
            decoded = self._decode_symbols(iq, start, iq[start + 210:start + 425])
        if decoded is None:
            return None
        frame, anchor = decoded
        sync = (self.processed_samples - len(raw)) * UPSAMPLE + anchor
        frame["sync_sample"] = int(sync)
        count, header_field = frame.get("symbol_count"), frame.get("header_field")
        if self.previous_frame is not None:
            previous_sync, previous_count, previous_field = self.previous_frame
            interval = (sync - previous_sync) * 1000 / RATE
            frame["previous_frame_interval_ms"] = round(float(interval), 2)
            if (count == 88 and previous_count == 88 and 29.25 <= interval <= 30.75
                    and header_field == previous_field):
                frame["header_field_relation"] = "repeated"
            elif (count == 88 and previous_count == 106 and 37.5 <= interval <= 40
                  and header_field == (previous_field ^ 1)):
                frame["header_field_relation"] = "low_bit_flipped"
        self.previous_frame = (sync, count, header_field)
        return frame

    def _recover_recent_qam64(self, frame):
        sync = frame["sync_sample"]
        while self.pending_qam64 and sync - self.pending_qam64[0]["sync_sample"] > QAM64_REPEAT_WINDOW:
            self.pending_qam64.popleft()
        if frame.get("phy_variant") == "alternate_sync":
            if frame.get("end_marker_verified") and not frame.get("mac_crc_verified"):
                self.pending_qam64.append(frame)
            return
        mac = frame.get("orbit_mac") or {}
        # Protected repeats have enough varying payload symbols to separate
        # them from other packets with otherwise identical management bodies.
        if not (self.pending_qam64 and frame.get("mac_crc_verified") and mac.get("direction")
                and mac.get("payload_protection") == "AES-CCM"):
            return
        packet = bytes.fromhex(frame["host_payload_hex"])
        for earlier in reversed(self.pending_qam64):
            data = np.asarray(earlier["data_symbol_samples"])
            decoded = recover_qam64_repeat(data[:, 0] + 1j * data[:, 1], packet)
            if decoded is None:
                continue
            self.pending_qam64.remove(earlier)
            span = earlier["pilot_pairs"] + bool(earlier.get("unverified_pilot_pair"))
            return {**earlier, **decoded, "symbol_count": 50 + span * 2 + len(data),
                    "qam64_reference_sync_sample": sync}

    def process(self, samples):
        samples = np.concatenate((self.remainder, samples))
        if self.floor is None and len(samples) < 16 * WINDOW:
            self.remainder = samples
            return []
        end = len(samples) // WINDOW * WINDOW
        self.remainder = samples[end:].copy()
        windows = samples[:end].reshape(-1, WINDOW)
        powers = np.mean(np.abs(windows)**2, axis=1)
        if self.floor is None:
            self.floor = max(np.quantile(powers[:16], 0.25), 1e-16)
        frames = []
        for window, power in zip(windows, powers):
            self.processed_samples += WINDOW
            loud = power > BURST_POWER_RATIO * self.floor
            if self.discard:
                if not loud:
                    self.discard = False
                    self.preroll.clear()
            elif self.burst or loud:
                if not self.burst:
                    self.lead = len(self.preroll) * WINDOW
                    self.burst.extend(self.preroll)
                self.burst.append(window.copy())
                self.quiet = 0 if loud else self.quiet + 1
                if self.quiet >= QUIET_WINDOWS or len(self.burst) >= MAX_WINDOWS:
                    if self.quiet >= QUIET_WINDOWS:
                        frame = self._decode(np.concatenate(self.burst), self.lead)
                        if frame is not None:
                            frames.append(frame)
                            if recovered := self._recover_recent_qam64(frame):
                                frames.append(recovered)
                    else:
                        self.discard = True
                    self.burst.clear()
                    self.quiet = 0
            else:
                weight = 0.08 if power < self.floor else 0.012
                self.floor = max(self.floor * (1 - weight) + power * weight, 1e-16)
            self.preroll.append(window.copy())
        return frames
