"""Persistent work queue for the receiver's spectrum survey."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from uuid import uuid4

from .bookmarks import validate_bookmark
from .demodulators.modes import channel_filter_preset
from .fpga_sweep import BandSweep
from .survey_signal import SURVEY_DECODERS, Observation, Peak, choose_retunes, measure_spectrum, try_decoder, verify_peak
from .sweep_plan import HIGH, LOW, captures, offset_hop_plan, scan_range


class SurveyConflict(ValueError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def json_data(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def same_peak(first, second, bin_hz):
    distance = abs(first["frequency_hz"] - second["frequency_hz"])
    small, large = sorted((first["width_hz"], second["width_hz"]))
    return distance <= max(2 * bin_hz, min(85_000, large * 0.5)) and small >= 0.45 * large


class Survey:
    """The sweep thread takes one work item at a time. HTTP controls the queue."""

    def __init__(self, bookmarks):
        self.bookmarks = bookmarks
        self.db = bookmarks.connection
        self.lock = bookmarks.lock
        self.token = None
        self.target = None
        with self.lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS survey_run (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS survey_candidate (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, frequency_hz REAL NOT NULL,
                status TEXT NOT NULL, snr_db REAL NOT NULL, priority INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL)""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS survey_candidate_work
                ON survey_candidate (run_id, status, priority DESC, snr_db DESC)""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS survey_candidate_frequency
                ON survey_candidate (run_id, frequency_hz)""")
            self.db.execute("UPDATE survey_run SET state = 'paused' WHERE state = 'running'")

    def _latest(self):
        row = self.db.execute("SELECT * FROM survey_run ORDER BY rowid DESC LIMIT 1").fetchone()
        return {**json.loads(row["data"]), "id": row["id"], "state": row["state"]} if row else None

    def _write_run(self, run):
        data = {key: value for key, value in run.items() if key not in ("id", "state")}
        self.db.execute("UPDATE survey_run SET state = ?, data = ? WHERE id = ?",
                        (run["state"], json_data(data), run["id"]))

    def status(self):
        with self.lock:
            run = self._latest()
            if run is None:
                return {"state": "idle"}
            counts = dict(self.db.execute("SELECT status, COUNT(*) FROM survey_candidate WHERE run_id = ? GROUP BY status",
                                          (run["id"],)).fetchall())
            return {**{key: value for key, value in run.items() if key != "coverage"},
                    "sampled_hops": len(run["coverage"]), "counts": counts, "target_hz": self.target}

    def report(self, run_id=None, after=0, limit=100, *, coverage=True):
        with self.lock:
            run = self._latest()
            if run_id is not None and (run is None or run_id != run["id"]):
                row = self.db.execute("SELECT * FROM survey_run WHERE id = ?", (run_id,)).fetchone()
                if row is None:
                    raise KeyError(run_id)
                run = {**json.loads(row["data"]), "id": row["id"], "state": row["state"]}
            if run is None:
                return {"run": None, "candidates": [], "next_after": None}
            if not coverage:
                run.pop("coverage")
            rows = self.db.execute("""SELECT * FROM survey_candidate WHERE run_id = ? AND id > ?
                                       ORDER BY id LIMIT ?""", (run["id"], after, limit + 1)).fetchall()
            results = [self._candidate(row) for row in rows[:limit]]
            return {"run": run, "candidates": results, "next_after": results[-1]["id"] if len(rows) > limit else None}

    @staticmethod
    def _candidate(row):
        return {**json.loads(row["data"]), "id": row["id"], "status": row["status"]}

    def start(self, value, settings):
        allowed = {"low_hz", "high_hz", "threshold_db", "save_bookmarks"}
        if value.keys() - allowed:
            raise ValueError("Unknown survey setting")
        low, high = value.get("low_hz", LOW), value.get("high_hz", HIGH)
        threshold, save = value.get("threshold_db", 13), value.get("save_bookmarks", False)
        if (type(low) not in (int, float) or type(high) not in (int, float) or not LOW <= low < high <= HIGH
                or type(threshold) not in (int, float) or not 8 <= threshold <= 35 or type(save) is not bool):
            raise ValueError("Expected an in-band range, 8–35 dB threshold, and boolean save_bookmarks")
        now = utc_now()
        data = dict(low_hz=low, high_hz=high, threshold_db=threshold, save_bookmarks=save,
                    settings=settings, created_at=now, coverage=[], total_hops=None, reason=None)
        with self.lock, self.db:
            if self.token is not None:
                raise SurveyConflict("Pause the current survey before starting another")
            identifier = str(uuid4())
            self.db.execute("INSERT INTO survey_run VALUES (?, ?, 'running', ?)", (identifier, now, json_data(data)))
            self.token = object()
        return self.status()

    def pause(self, reason=None):
        with self.lock, self.db:
            if self.token is not None:
                run = self._latest()
                run.update(state="paused", reason=reason)
                self._write_run(run)
                self.token = self.target = None
        return self.status()

    def resume(self, settings):
        with self.lock, self.db:
            run = self._latest()
            if run is None or run["state"] != "paused":
                raise SurveyConflict("There is no paused survey to resume")
            if run["settings"] != settings:
                raise SurveyConflict("Restore the survey's original antenna, gain, FFT averages and server mode to resume")
            run.update(state="running", reason=None)
            self._write_run(run)
            self.token = object()
        return self.status()

    def prioritize(self, candidate_id):
        with self.lock, self.db:
            run = self._latest()
            if run is None:
                raise KeyError(candidate_id)
            cursor = self.db.execute("""UPDATE survey_candidate SET priority = priority + 1
                WHERE id = ? AND run_id = ? AND status = 'pending'""", (candidate_id, run["id"]))
            if not cursor.rowcount:
                raise SurveyConflict("Only a pending candidate in the current survey can be prioritized")
        return self.status()

    def queue_decoder(self, candidate_id, mode, frequency):
        if mode not in SURVEY_DECODERS or (frequency is not None and type(frequency) is not int):
            raise ValueError("Expected a supported survey decoder and optional integer frequency_hz")
        with self.lock, self.db:
            run = self._latest()
            row = self.db.execute("SELECT * FROM survey_candidate WHERE id = ?", (candidate_id,)).fetchone()
            if row is None:
                raise KeyError(candidate_id)
            candidate = self._candidate(row)
            if run is None or row["run_id"] != run["id"] or candidate["status"] != "verified":
                raise SurveyConflict("Select a verified RF signal in the current survey")
            measured = candidate["result"]["frequency_hz"]
            if frequency is None:
                frequency = round(measured)
            half_filter = channel_filter_preset(mode)["default"] / 2
            if (not LOW + half_filter <= frequency <= HIGH - half_filter
                    or abs(frequency - measured) > max(candidate["anchor"]["bin_hz"] * 2,
                                                       min(120_000, candidate["result"]["width_hz"] * 0.20))):
                raise ValueError("Decoder tuning must cover the measured frequency within the receiver band")
            if candidate.get("decoder_request"):
                raise SurveyConflict("A decoder trial is already queued for this candidate")
            candidate["decoder_request"] = {"mode": mode, "frequency_hz": frequency}
            self._write_candidate(candidate)
            if run["state"] == "complete":
                run.pop("completed_at", None)
                run.update(state="paused", reason="Resume to run the queued decoder trial")
                self._write_run(run)
        return self.status()

    def _save_bookmark(self, run, candidate):
        result = candidate["result"]
        frequency, width = round(result["frequency_hz"]), round(result["width_hz"])
        bin_width = candidate["anchor"]["bin_hz"]
        tolerance = max(2 * bin_width, min(12_500, width * 0.10))
        demodulator = result.get("demodulator") or {}
        pi = demodulator.get("rds_pi")
        near = self.db.execute("""SELECT id, frequency_hz, modulation, notes FROM bookmarks
            WHERE frequency_hz BETWEEN ? AND ? ORDER BY ABS(frequency_hz - ?), id""",
                               (frequency - 100_000, frequency + 100_000, frequency)).fetchall()
        for entry in near:
            if abs(entry["frequency_hz"] - frequency) <= tolerance or (
                    pi and entry["modulation"] in ("wfm", "wfm_stereo") and f"RDS PI {pi}." in entry["notes"]):
                return entry["id"]
        mode = demodulator.get("mode", "iq")
        evidence = f"RF stayed fixed across {result['clean_observations']} distinct LO settings."
        if demodulator.get("stereo_pilot"):
            evidence += " Stereo pilot locked."
        if pi:
            evidence += f" RDS PI {pi}."
        if ensemble := demodulator.get("ensemble_id"):
            evidence += f" DAB ensemble {ensemble}."
        if frames := demodulator.get("valid_frames"):
            evidence += f" {frames} integrity-checked frames."
        label = "FM broadcast" if mode.startswith("wfm") else "Unidentified signal" if mode == "iq" else mode.upper()
        notes = f"{evidence}\nSurvey {run['id']} · candidate {candidate['id']} · occupied bandwidth {width} Hz."
        # Bookmark bandwidth is the recall filter. Keep the observed width in the notes.
        filter_hz = (min(56_000_000, max(1_000, width)) if mode == "iq" else channel_filter_preset(mode)["default"])
        return self.bookmarks.insert(validate_bookmark({"frequency_hz": demodulator.get("frequency_hz", frequency),
            "title": f"{label} {frequency / 1e6:.6f} MHz", "modulation": mode,
            "bandwidth_hz": filter_hz, "tag": "Survey", "notes": notes}))

    def save(self, candidate_id):
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM survey_candidate WHERE id = ?", (candidate_id,)).fetchone()
            if row is None:
                raise KeyError(candidate_id)
            candidate = self._candidate(row)
            if candidate["status"] != "verified":
                raise SurveyConflict("Bookmark creation requires a verified RF signal")
            stored = candidate.get("bookmark_id")
            if stored is None or self.db.execute("SELECT 1 FROM bookmarks WHERE id = ?", (stored,)).fetchone() is None:
                candidate["bookmark_id"] = self._save_bookmark({"id": row["run_id"]}, candidate)
                self._write_candidate(candidate)
            return candidate

    def _write_candidate(self, candidate):
        data = {key: value for key, value in candidate.items() if key not in ("id", "status")}
        self.db.execute("UPDATE survey_candidate SET status = ?, data = ? WHERE id = ?",
                        (candidate["status"], json_data(data), candidate["id"]))

    def _discover(self, run, observation):
        if observation.overloaded:
            return 0, 0
        peaks = sorted((peak for peak in observation.peaks if run["low_hz"] <= peak.frequency_hz <= run["high_hz"]
                        and observation.covers(peak.frequency_hz, peak.width_hz)), key=lambda peak: -peak.snr_db)
        count = 0
        for peak in peaks[:32]:
            # Keep narrow adjacent signals distinct. Seeing the same signal on an
            # overlapping hop does not need to add another queue item.
            data = asdict(peak)
            nearby = self.db.execute("""SELECT data FROM survey_candidate WHERE run_id = ? AND status != 'mirror'
                AND frequency_hz BETWEEN ? AND ?""", (run["id"], peak.frequency_hz - 85_000, peak.frequency_hz + 85_000))
            if any(same_peak(data, json.loads(row["data"])["peak"], observation.bin_hz) for row in nearby):
                continue
            parent = observation.find(2 * observation.lo_hz - peak.frequency_hz, peak.width_hz)
            data = {"peak": asdict(peak), "anchor": observation.evidence(peak, parent), "attempts": 0}
            self.db.execute("""INSERT INTO survey_candidate (run_id, frequency_hz, status, snr_db, data)
                VALUES (?, ?, 'pending', ?, ?)""", (run["id"], peak.frequency_hz, peak.snr_db, json_data(data)))
            count += 1
        return count, max(0, len(peaks) - 32)

    def _compare_with_verified(self, run, candidate, result):
        """Consolidate FM fragments while leaving nearby independent narrow signals reviewable."""
        frequency = result["frequency_hz"]
        pi = (result.get("demodulator") or {}).get("rds_pi")
        nearby = self.db.execute("""SELECT * FROM survey_candidate WHERE run_id = ? AND status = 'verified'
            AND frequency_hz BETWEEN ? AND ? ORDER BY snr_db DESC""", (run["id"], frequency - 120_000, frequency + 120_000))
        for row in nearby:
            existing = self._candidate(row)
            other = existing["result"]
            demod = other.get("demodulator") or {}
            distance = abs(frequency - other["frequency_hz"])
            if pi and pi == demod.get("rds_pi") and distance <= 100_000:
                return {**result, "state": "duplicate", "duplicate_of": existing["id"]}
            if (not result.get("demodulator") and demod.get("mode") in ("wfm", "wfm_stereo")
                    and distance <= max(65_000, other["width_hz"] * 0.5)
                    and result["width_hz"] <= max(35_000, other["width_hz"] * 0.35)
                    and candidate["peak"]["power_dbfs"] <= existing["peak"]["power_dbfs"] - 8):
                return {**result, "state": "overlap", "overlaps": existing["id"]}
        return result

    def step(self, receiver, paired, averages, token):
        if token is None:
            return
        radio = receiver.receiver if isinstance(receiver, BandSweep) else receiver
        with self.lock:
            if self.token is not token:
                return
            run = self._latest()
            centers, _, _ = captures(radio.rate, radio.bandwidth, paired)
            plans = [centers]
            if paired and radio.rate == radio.bandwidth == 56e6:
                plans.extend(offset_hop_plan(centers, shift) for shift in (5e6, -5e6))
            focus = run["low_hz"], run["high_hz"]
            centers = tuple(dict.fromkeys(float(center) for plan in plans
                                          for center in scan_range(plan, focus, paired=paired)[4]))
            run["total_hops"] = len(centers)
            hop = len(run["coverage"])
            row = self.db.execute("""SELECT * FROM survey_candidate WHERE run_id = ?
                AND (status = 'pending' OR json_type(data, '$.decoder_request') = 'object')
                ORDER BY (status = 'verified') DESC, priority DESC, json_extract(data, '$.attempts'), snr_db DESC, id LIMIT 1""",
                                  (run["id"],)).fetchone()
            candidate = self._candidate(row) if row else None
            # Survey coverage takes precedence over retries. A new candidate is
            # worked before the next hop so short-lived transmitters get a chance.
            if candidate and (hop == len(centers) or candidate.get("decoder_request")
                              or not candidate["attempts"] or row["priority"]):
                self.target = candidate["peak"]["frequency_hz"]
            elif hop < len(centers):
                candidate = None
                self.target = float(centers[hop])
            else:
                with self.db:
                    run.update(state="complete", reason=None, completed_at=utc_now())
                    self._write_run(run)
                    self.token = self.target = None
                return
            target = self.target

        def cancelled():
            return self.token is not token

        if cancelled():
            return
        if candidate:
            if candidate.get("decoder_request"):
                self._trial(receiver, candidate, cancelled)
            else:
                self._analyse(receiver, run, candidate, averages, cancelled)
            return
        started = utc_now()
        frame = measure_spectrum(receiver, target, averages, run["threshold_db"])
        with self.lock, self.db:
            if cancelled():
                return
            found, dropped = self._discover(run, frame)
            observation = frame.evidence()
            del observation["signals"]
            run["coverage"].append({**observation, "captured_at": started, "new_candidates": found,
                                    "candidate_limit_exceeded": dropped, "averages": averages})
            self._write_run(run)

    def _analyse(self, receiver, run, candidate, averages, cancelled):
        signal = Peak(**candidate["peak"])
        data = candidate["anchor"]
        anchor = Observation(**{key: value for key, value in data.items() if key != "signals"},
                             peaks=tuple(Peak(**peak) for peak in data["signals"]))
        if candidate["attempts"]:
            fresh = measure_spectrum(receiver, anchor.lo_hz, averages, run["threshold_db"])
            found = fresh.find(signal.frequency_hz, signal.width_hz)
            if found and fresh.covers(signal.frequency_hz, signal.width_hz):
                anchor, signal = fresh, found
        legs = []
        for center in choose_retunes(signal.frequency_hz, signal.width_hz, anchor):
            if cancelled():
                return
            legs.append(measure_spectrum(receiver, center, averages, run["threshold_db"]))
        result = verify_peak(signal, anchor, legs)
        if result["state"] == "verified" and not cancelled():
            frequency, width = result["frequency_hz"], result["width_hz"]
            if 87.5e6 <= frequency <= 108e6 and 20_000 <= width <= 320_000:
                result["demodulator"] = try_decoder(receiver, "wfm_stereo", frequency, cancelled)
            elif 174e6 <= frequency <= 240e6 and 1.2e6 <= width <= 2e6:
                result["demodulator"] = try_decoder(receiver, "dab", frequency, cancelled)
        with self.lock, self.db:
            if cancelled():
                return
            if result["state"] == "verified":
                result = self._compare_with_verified(run, candidate, result)
            candidate["attempts"] += 1
            candidate["status"] = ("pending" if result["state"] == "unresolved" and candidate["attempts"] < 2
                                   else result["state"])
            candidate["result"] = result
            if candidate["status"] == "pending":
                self.db.execute("UPDATE survey_candidate SET priority = 0 WHERE id = ?", (candidate["id"],))
            if run["save_bookmarks"] and candidate["status"] == "verified":
                candidate["bookmark_id"] = self._save_bookmark(run, candidate)
            self._write_candidate(candidate)

    def _trial(self, receiver, candidate, cancelled):
        request = candidate["decoder_request"]
        result = try_decoder(receiver, request["mode"], request["frequency_hz"], cancelled)
        with self.lock, self.db:
            if cancelled():
                return
            # Save may have attached a bookmark while capture was running.
            row = self.db.execute("SELECT * FROM survey_candidate WHERE id = ?", (candidate["id"],)).fetchone()
            candidate = self._candidate(row)
            candidate.pop("decoder_request")
            candidate["decoder_trial"] = {**request, "checked_at": utc_now(), "evidence": result}
            if result is not None:
                candidate["result"]["demodulator"] = {**result, "frequency_hz": request["frequency_hz"]}
            self._write_candidate(candidate)
