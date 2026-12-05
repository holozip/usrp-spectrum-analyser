"""Loopback HTTP endpoints for receiver control and dashboard assets."""
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs

import numpy as np

from .band_monitor import AIRBAND_MODE, AIRBAND_PRESET, AIRBAND_RANGE
from .bookmarks import BookmarkAPI, BookmarkConflict
from .listening import (
    AirBandUnavailable, CaptureUnavailable, ChannelChanged, DabUnavailable, PagingUnavailable, bookmark_tune, validate_tune,
)
from .orbit_pcapng import CONTENT_TYPE as PCAPNG_CONTENT_TYPE, FILENAME as PCAPNG_FILENAME
from .orbit_pcapng import capture_header, frame_blocks, stream_heartbeat
from .receiver import MAX_AVERAGES
from .survey import SurveyConflict
from .sweep_plan import HIGH, LOW


ORBIT_DISSECTOR = Path(__file__).resolve().parents[3] / "scripts/orbit-ln.lua"
CHANNEL_PATH = re.compile(r"/api/listen/channels/([1-9][0-9]{0,11})(?:/(audio|iq))?")
DAB_STATION_PATH = re.compile(r"/api/listen(?:/channels/([1-9][0-9]{0,11}))?/dab-station")
DAB_LOGO_PATH = re.compile(r"/api/listen(?:/channels/([1-9][0-9]{0,11}))?/dab-logo/([0-9a-f]{64})")
RAMSES_DEVICES_PATH = re.compile(r"/api/listen(?:/channels/([1-9][0-9]{0,11}))?/ramses-devices")
WATERFALL_AFTER = re.compile(r"waterfall_after=([0-9]{1,16})")


class DashboardHandler(BookmarkAPI, BaseHTTPRequestHandler):
    """Serve the dashboard and translate HTTP requests into receiver operations."""

    survey = None
    archive = None

    def pause_survey(self):
        if self.survey is not None and self.survey.token is not None:
            self.survey.pause("Manual receiver control")

    def bookmark_recalled(self, bookmark, focus):
        sweep = self.receiver_state
        preset = bookmark_tune(bookmark)
        try:
            listen = sweep.listening.recall(preset, LOW, HIGH, focus=focus)
        except ValueError as error:
            raise BookmarkConflict(str(error)) from error
        self.pause_survey()
        sweep.bookmark_channel = asdict(preset)
        return {"channel": sweep.bookmark_channel, "listen": listen}

    def do_GET(self):
        if self.handle_bookmarks():
            return
        path, _, query = self.path.partition("?")
        if path == "/":
            self.serve_index()
        elif self.survey is not None and path == "/api/survey":
            self.reply_json(200, self.survey.status())
        elif self.survey is not None and path == "/api/survey/report":
            self.serve_survey_report(query)
        elif self.archive is not None and path == "/api/spectrum-archive":
            self.reply_json(200, self.archive.bounds())
        elif self.archive is not None and path == "/api/spectrum-archive/view":
            self.serve_archive_view(query)
        elif self.archive is not None and path == "/api/spectrum-archive/activity":
            self.serve_archive_activity(query)
        elif self.path in ("/api/sweep", "/api/sweep?survey=1"):
            self.serve_sweep()
        elif self.path == "/api/listen":
            self.reply_json(200, self.receiver_state.listening.snapshot())
        elif match := DAB_LOGO_PATH.fullmatch(path):
            listening = self.receiver_state.listening
            if match[1] is not None:
                listening = listening.channel(int(match[1]))
            logo = listening.station_logo(match[2]) if listening else None
            if logo:
                self.reply(logo.mime, logo.body)
            else:
                self.send_error(404)
        elif self.path == "/api/listen/acars":
            self.reply_json(200, self.receiver_state.listening.acars_log())
        elif self.path == "/api/listen/paging":
            self.reply_json(200, self.receiver_state.listening.paging_log())
        elif self.path == "/api/listen/telemetry":
            self.reply_json(200, self.receiver_state.listening.telemetry_log())
        elif self.path == "/api/listen/burst-fsk":
            self.reply_json(200, self.receiver_state.listening.burst_fsk_log())
        elif match := RAMSES_DEVICES_PATH.fullmatch(path):
            listening = self.receiver_state.listening
            if match[1] is not None:
                listening = listening.channel(int(match[1]))
            activity = listening.ramses_map() if listening else None
            if activity is None:
                self.reply_json(404, {"error": "RAMSES channel is inactive"})
            else:
                self.reply_json(200, activity)
        elif self.path == "/api/listen/vhf-qpsk":
            self.reply_json(200, self.receiver_state.listening.vhf_qpsk_log())
        elif self.path in ("/api/listen/vhf-qpsk.pcapng", "/api/listen/vhf-qpsk.pcapng?live=1"):
            self.serve_vhf_capture(live=self.path.endswith("?live=1"))
        elif self.path == "/api/listen/orbit-capture.pcapng":
            self.serve_orbit_recording()
        elif self.path == "/api/listen/orbit-ln.lua":
            try:
                body = ORBIT_DISSECTOR.read_bytes()
            except OSError:
                self.send_error(404)
            else:
                self.reply("application/octet-stream", body, filename=ORBIT_DISSECTOR.name)
        elif self.path in ("/api/listen/audio", "/api/listen/iq"):
            self.stream_channel(iq=self.path.endswith("/iq"))
        elif (channel := CHANNEL_PATH.fullmatch(path)) and channel[2]:
            self.stream_channel(iq=channel[2] == "iq", channel_id=int(channel[1]))
        elif path == "/api/band-monitor":
            self.reply_json(200, self.receiver_state.band_monitor.timeline())
        elif path.startswith("/api/band-monitor/audio/") and path.endswith(".wav"):
            clip_id = path.removeprefix("/api/band-monitor/audio/").removesuffix(".wav")
            audio = self.receiver_state.band_monitor.audio(clip_id, normalized=query == "normalize=1")
            if audio is None:
                self.send_error(404)
            else:
                self.reply("audio/wav", audio)
        elif self.path == "/api/gain-stages":
            self.reply("application/json", self.gain_stage_data)
        elif path.startswith("/api/detail/"):
            self.serve_detail()
        elif path.startswith("/assets/"):
            self.serve_asset(path.removeprefix("/assets/"))
        else:
            self.send_error(404)

    def do_POST(self):
        if self.handle_bookmarks():
            return
        if self.survey is not None and self.path == "/api/survey":
            self.configure_survey()
        elif self.path == "/api/listen":
            self.configure_listening()
        elif self.path == "/api/listen/channels":
            self.configure_extra_channel()
        elif (channel := CHANNEL_PATH.fullmatch(self.path)) and not channel[2]:
            self.configure_extra_channel(int(channel[1]))
        elif match := DAB_STATION_PATH.fullmatch(self.path):
            self.configure_dab_station(match[1])
        elif self.path == "/api/listen/orbit-capture":
            self.configure_orbit_recording()
        elif self.path == "/api/listen/orbit-peer":
            self.configure_orbit_peer()
        elif self.path == "/api/band-monitor":
            self.configure_band_monitor()
        elif self.path in ("/api/focus", "/api/antenna", "/api/gain", "/api/averages", "/api/image-reject"):
            self.configure_sweep()
        else:
            self.send_error(404)

    def do_DELETE(self):
        if self.path == "/api/band-monitor":
            self.reply_json(200, self.receiver_state.band_monitor.clear_timeline())
        else:
            super().do_DELETE()

    def serve_index(self):
        try:
            body = (self.dashboard / "index.html").read_bytes()
        except FileNotFoundError:
            self.send_error(503, "Dashboard not built. Run npm ci and npm run build.")
            return
        self.reply("text/html; charset=utf-8", body)

    def serve_survey_report(self, query):
        try:
            params = parse_qs(query, max_num_fields=4, strict_parsing=True)
            if params.keys() - {"after", "limit", "run", "coverage"} or any(len(values) != 1 for values in params.values()):
                raise ValueError("Invalid survey report parameters")
            after = int(params.get("after", [0])[0])
            limit = int(params.get("limit", [100])[0])
            if not 0 <= after < 2**63 or not 1 <= limit <= 200:
                raise ValueError("Expected a nonnegative cursor and 1–200 results")
            coverage = params.get("coverage", ["1"])[0]
            if coverage not in ("0", "1"):
                raise ValueError("Expected coverage=0 or coverage=1")
            result = self.survey.report(params.get("run", [None])[0], after, limit, coverage=coverage == "1")
        except (ValueError, OverflowError) as error:
            return self.reply_json(400, {"error": str(error)})
        except KeyError:
            return self.reply_json(404, {"error": "Survey run not found"})
        except sqlite3.Error:
            return self.reply_json(503, {"error": "Survey storage unavailable"})
        return self.reply_json(200, result)

    def configure_survey(self):
        sweep = self.receiver_state
        try:
            value = self.bookmark_body()
            if not isinstance(value, dict):
                raise ValueError("Expected a survey action object")
            action = value.pop("action", None)
            if action in ("save", "prioritize", "try_decoder"):
                candidate_id = value.pop("candidate_id", None)
                if type(candidate_id) is not int or not 0 < candidate_id < 2**63:
                    raise ValueError("Expected a survey candidate ID")
                if action == "try_decoder" and value.keys() in ({"mode"}, {"mode", "frequency_hz"}):
                    return self.reply_json(200, self.survey.queue_decoder(candidate_id, value["mode"],
                                                                          value.get("frequency_hz")))
                if value or action == "try_decoder":
                    raise ValueError("Unexpected survey action fields")
                operation = self.survey.save if action == "save" else self.survey.prioritize
                return self.reply_json(200, operation(candidate_id))
            if action == "pause" and not value:
                with sweep.navigation_lock:
                    state = self.survey.pause("Paused by operator")
                return self.reply_json(200, state)
            if action != "start" and (action != "resume" or value):
                raise ValueError("Expected start, pause, resume, save, prioritize, or try_decoder")
            with sweep.navigation_lock:
                listening = sweep.listening.snapshot()
                if listening["settings"] or listening["channels"] or sweep.band_monitor.session is not None:
                    raise SurveyConflict("Stop active channels and the band monitor before surveying")
                settings = sweep.survey_settings()
                result = self.survey.start(value, settings) if action == "start" else self.survey.resume(settings)
        except SurveyConflict as error:
            return self.reply_json(409, {"error": str(error)})
        except (ValueError, UnicodeError, RecursionError) as error:
            return self.reply_json(400, {"error": str(error)})
        except KeyError:
            return self.reply_json(404, {"error": "Survey candidate not found"})
        except sqlite3.Error:
            return self.reply_json(503, {"error": "Survey storage unavailable"})
        return self.reply_json(200, result)

    def serve_sweep(self):
        sweep = self.receiver_state
        snapshot = sweep.snapshot
        frame = {key: value for key, value in snapshot.items()
                 if key not in ("detail", "peak_detail", "image_detail", "waterfall_detail", "waterfall_start")}
        frame["gain_table"] = self.gain_table
        frame["requested_gain"] = None if snapshot["demo"] else sweep.requested_gain
        frame["requested_averages"] = None if snapshot["demo"] else sweep.requested_averages
        with sweep.navigation_lock:
            frame["focus"] = sweep.focus
            frame["requested_antenna"] = sweep.requested_antenna
            frame["antenna_options"] = sweep.antenna_options
            frame["antenna_error"] = sweep.antenna_error
            frame["navigation_revision"] = sweep.navigation_revision
            frame["bookmark_channel"] = sweep.bookmark_channel
            frame["listen"] = sweep.listening.snapshot()
            frame["band_monitor"] = sweep.band_monitor.snapshot()
        frame["peaks"] = bool(snapshot["peak_detail"])
        frame["waterfall_peaks"] = bool(snapshot["waterfall_detail"])
        frame["image_reject_available"] = sweep.image_reject_available
        frame["image_reject_requested"] = sweep.image_reject_requested
        frame["image_set"] = bool(snapshot["image_detail"])
        frame["survey_number"] = snapshot["number"]
        if self.archive is not None:
            frame["spectrum_archive"] = True
        if self.survey is not None:
            frame["survey_available"] = True
            frame["survey_running"] = self.survey.token is not None
        self.reply_json(200, frame)

    def serve_archive_activity(self, query):
        try:
            params = parse_qs(query, max_num_fields=2, strict_parsing=True)
            if params.keys() != {"low", "high"} or any(len(values) != 1 for values in params.values()):
                raise ValueError("Expected low and high frequencies")
            low, high = float(params["low"][0]), float(params["high"][0])
            if not (LOW <= low < high <= HIGH and high - low >= 1):
                raise ValueError("Activity range is outside the supported frequencies")
            result = self.archive.activity_overview(low, high)
        except ValueError as error:
            return self.reply_json(400, {"error": str(error)})
        except (OSError, sqlite3.Error):
            return self.reply_json(503, {"error": "Spectrum activity unavailable"})
        try:
            self.reply_json(200, result)
        except ConnectionError:
            pass

    def serve_archive_view(self, query):
        try:
            params = parse_qs(query, max_num_fields=5, strict_parsing=True)
            if params.keys() != {"time", "low", "high", "rows", "width"} or any(len(values) != 1 for values in params.values()):
                raise ValueError("Expected time, low, high, rows and width")
            timestamp, rows, width = (int(params[key][0]) for key in ("time", "rows", "width"))
            low, high = (float(params[key][0]) for key in ("low", "high"))
            if not (0 < timestamp < 2**53 and LOW <= low < high <= HIGH and high - low >= 1
                    and 1 <= rows <= 1024 and 1 <= width <= 1024):
                raise ValueError("Archive viewport is outside the supported range")
            result = self.archive.view(timestamp, low, high, rows, width)
        except ValueError as error:
            return self.reply_json(400, {"error": str(error)})
        except (OSError, sqlite3.Error):
            return self.reply_json(503, {"error": "Spectrum archive unavailable"})
        if result is None:
            return self.reply_json(404, {"error": "No full-band sweeps recorded"})
        try:
            self.reply("application/octet-stream", result)
        except ConnectionError:
            # Fast scrubbing cancels superseded viewport requests.
            pass

    def stream_channel(self, iq, channel_id=None):
        listening = self.receiver_state.listening
        if channel_id is not None:
            listening = listening.channel(channel_id)
            if listening is None:
                return self.reply_json(404, {"error": "Channel no longer exists."})
        request, capture, _, epoch = listening.read_settings()
        if request is None or (request.mode != "iq" if iq else not request.audio_channels):
            return self.reply_json(409, {"error": "Start a channel in IQ mode" if iq else "Start a channel in an audio mode"})
        rate = request.iq_rate_hz(capture) if iq else None
        if iq and rate is None:
            return self.reply_json(409, {"error": "Waiting for the selected channel in the IQ capture"})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if iq:
            self.send_header("X-IQ-Rate-Hz", str(int(rate) if rate == int(rate) else rate))
        else:
            self.send_header("X-Audio-Channels", str(request.audio_channels))
            if request.mode == "dab":
                self.send_header("X-Audio-Buffer-Ms", "240")
        self.end_headers()
        self.connection.settimeout(2)
        try:
            listening.stream(self.wfile.write, epoch, request.sample_size)
        except OSError:
            pass

    def serve_vhf_capture(self, live):
        listening = self.receiver_state.listening
        if not live:
            records = listening.vhf_qpsk_log()["messages"]
            records.sort(key=lambda item: (item["received_at"], item["id"]))
            body = capture_header() + b"".join(frame_blocks(frame) for frame in records)
            self.reply(PCAPNG_CONTENT_TYPE, body, filename=PCAPNG_FILENAME)
            return
        state = listening.snapshot()
        if not state["orbit_activity"]:
            self.reply_json(409, {"error": "Start Orbit LN decoding"})
            return
        self.send_response(200)
        self.send_header("Content-Type", PCAPNG_CONTENT_TYPE)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.connection.settimeout(2)
        try:
            self.wfile.write(capture_header([carrier["frequency_hz"] for carrier in state["orbit_activity"]]))
            for records in listening.vhf_qpsk_batches(state["vhf_qpsk_revision"], state["orbit_generation"]):
                body = b"".join(frame_blocks(frame) for frame in records)
                self.wfile.write(body or stream_heartbeat())
        except OSError:
            pass

    def configure_orbit_recording(self):
        listening = self.receiver_state.listening
        recording = listening.orbit_recording
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 128:
                raise ValueError
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict) or value.get("action") not in ("start", "stop", "open"):
                raise ValueError
            action = value["action"]
            if action == "start" and type(value.get("revision")) is not int:
                raise ValueError
            if "orbit_generation" in value and type(value["orbit_generation"]) is not int:
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            return self.reply_json(400, {"error": "Invalid Orbit capture request."})
        if action == "start":
            try:
                state = listening.start_orbit_capture(value["revision"], value.get("orbit_generation"))
            except ValueError as error:
                return self.reply_json(409, {"error": str(error)})
            return self.reply_json(200, state)
        if action == "stop":
            recording.stop()
        else:
            path = recording.saved_path()
            if path is None or not path.is_file():
                return self.reply_json(409, {"error": "Save an Orbit capture before opening Wireshark."})
            executable = shutil.which("wireshark")
            if executable is None or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                return self.reply_json(503, {"error": "Wireshark is unavailable on the receiver desktop. Download the capture to open it locally."})
            if not ORBIT_DISSECTOR.is_file():
                return self.reply_json(503, {"error": "The Orbit Wireshark definitions are missing from the receiver."})
            try:
                subprocess.Popen([executable, "-n", "-X", f"lua_script:{ORBIT_DISSECTOR}", "-r", str(path)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            except OSError:
                return self.reply_json(503, {"error": "Could not start Wireshark. Download the capture to open it locally."})
        return self.reply_json(200, listening.snapshot())

    def serve_orbit_recording(self):
        path = self.receiver_state.listening.orbit_recording.saved_path()
        try:
            if path is None:
                raise FileNotFoundError
            capture = path.open("rb")
        except OSError:
            return self.send_error(404)
        with capture:
            self.send_response(200)
            self.send_header("Content-Type", PCAPNG_CONTENT_TYPE)
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
            self.send_header("Content-Length", str(os.fstat(capture.fileno()).st_size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                shutil.copyfileobj(capture, self.wfile)
            except OSError:
                pass

    def configure_orbit_peer(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 128:
                raise ValueError
            value = json.loads(self.rfile.read(length))
            if (not isinstance(value, dict) or value.keys() != {"frequency_hz"}
                    or type(value["frequency_hz"]) is not int or not LOW <= value["frequency_hz"] <= HIGH):
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            return self.reply_json(400, {"error": "Expected the tuned Orbit frequency in Hz."})
        try:
            state = self.receiver_state.configure_orbit_peer(value["frequency_hz"])
        except (CaptureUnavailable, ChannelChanged) as error:
            return self.reply_json(409, {"error": str(error)})
        return self.reply_json(200, state)

    def serve_detail(self):
        sweep = self.receiver_state
        path, _, query = self.path.partition("?")
        frame = sweep.snapshot
        recent = sweep.recent_details.copy()
        if path != f"/api/detail/{frame['number']}" or not frame["detail"]:
            frame = next((entry for entry in recent if path == f"/api/detail/{entry['number']}"), None)
            if frame is None:
                self.send_error(404)
                return
        options = query.split("&")
        parts = [frame["detail"]]
        if "peaks=1" in options:
            parts.append(frame["peak_detail"])
        if "image=1" in options:
            parts.append(frame["image_detail"])
        if frame["waterfall_detail"]:
            after = next((int(match[1]) for option in options if (match := WATERFALL_AFTER.fullmatch(option))), None)
            if after is not None:
                # Fold in cached updates the browser skipped within this continuous capture.
                start = max(after + 1, frame["waterfall_start"])
                row = np.frombuffer(frame["waterfall_detail"], dtype="<f4")
                for entry in recent:
                    if start <= entry["number"] < frame["number"]:
                        row = np.maximum(row, np.frombuffer(entry["waterfall_detail"], dtype="<f4"))
                parts.append(row.astype("<f4", copy=False).tobytes())
        self.reply("application/octet-stream", b"".join(parts))

    def serve_asset(self, name):
        if not name or name != Path(name).name or name in (".", ".."):
            self.send_error(404)
            return
        try:
            body = (self.dashboard / "assets" / name).read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            self.send_error(404)
            return
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.reply(kind, body)

    def configure_dab_station(self, channel_id):
        listening = self.receiver_state.listening
        if channel_id is not None:
            listening = listening.channel(int(channel_id))
            if listening is None:
                return self.reply_json(404, {"error": "Channel no longer exists."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 128:
                raise ValueError("Expected a DAB station and the current channel revision.")
            value = json.loads(self.rfile.read(length))
            if (not isinstance(value, dict) or value.keys() != {"station", "revision"}
                    or type(value["revision"]) is not int
                    or (value["station"] is not None and not isinstance(value["station"], str))):
                raise ValueError("Expected a DAB station and the current channel revision.")
            state = listening.select_dab_station(value["station"], value["revision"])
        except ChannelChanged as error:
            return self.reply_json(409, {"error": str(error)})
        except DabUnavailable as error:
            return self.reply_json(503, {"error": str(error)})
        except (ValueError, RecursionError) as error:
            return self.reply_json(400, {"error": str(error)})
        return self.reply_json(200, state)

    def configure_listening(self):
        sweep = self.receiver_state
        additional_channels = revision = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 2048:
                raise ValueError("Expected a JSON channel selection or null")
            value = json.loads(self.rfile.read(length))
            full = value == {"stop": "full"}
            if isinstance(value, dict) and value.keys() in (
                    {"settings", "revision"}, {"settings", "additional_channels", "revision"}):
                if type(value["revision"]) is not int:
                    raise ValueError("Expected the current listening revision")
                revision = value["revision"]
                request = validate_tune(value["settings"], LOW, HIGH)
                if "additional_channels" in value:
                    if not isinstance(value["additional_channels"], list):
                        raise ValueError("Expected a list of additional channels")
                    additional_channels = tuple(validate_tune(item, LOW, HIGH) for item in value["additional_channels"])
            else:
                request = validate_tune(value, LOW, HIGH) if value is not None and not full else None
        except (ValueError, UnicodeError, RecursionError) as error:
            return self.reply_json(400, {"error": str(error)})
        if request and request.mode != AIRBAND_MODE and not sweep.listening.snapshot()["available"]:
            return self.reply_json(503, {"error": "Install SciPy on the receiver to enable channel demodulation"})
        with sweep.navigation_lock:
            if full:
                sweep.focus = None
            try:
                state = sweep.listening.stop_all() if full else sweep.listening.configure(
                    request, sweep.acquisition_target()[0], additional_channels=additional_channels, revision=revision)
            except (CaptureUnavailable, ChannelChanged) as error:
                return self.reply_json(409, {"error": str(error)})
            except (AirBandUnavailable, DabUnavailable, PagingUnavailable) as error:
                return self.reply_json(503, {"error": str(error)})
            except ValueError as error:
                return self.reply_json(400, {"error": str(error)})
            self.pause_survey()
            if request and request.mode == AIRBAND_MODE:
                sweep.focus = AIRBAND_RANGE
            state["survey_focus"] = sweep.focus
        return self.reply_json(200, state)

    def configure_extra_channel(self, channel_id=None):
        sweep = self.receiver_state
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 512:
                raise ValueError("Expected JSON channel settings.")
            value = json.loads(self.rfile.read(length))
            revision = None
            if channel_id is not None:
                if not isinstance(value, dict) or value.keys() != {"settings", "revision"} or type(value["revision"]) is not int:
                    raise ValueError("Expected channel settings and the current channel revision.")
                revision = value["revision"]
                value = value["settings"]
            request = validate_tune(value, LOW, HIGH) if value is not None else None
        except (ValueError, UnicodeError, RecursionError) as error:
            return self.reply_json(400, {"error": str(error)})
        if request and request.mode != AIRBAND_MODE and not sweep.listening.snapshot()["available"]:
            return self.reply_json(503, {"error": "Install SciPy on the receiver to enable channel demodulation"})
        with sweep.navigation_lock:
            try:
                state = sweep.listening.configure_extra(channel_id, request, sweep.acquisition_target()[0], revision)
            except KeyError:
                return self.reply_json(404, {"error": "Channel no longer exists."})
            except (CaptureUnavailable, ChannelChanged) as error:
                return self.reply_json(409, {"error": str(error)})
            except (AirBandUnavailable, DabUnavailable, PagingUnavailable) as error:
                return self.reply_json(503, {"error": str(error)})
            except ValueError as error:
                return self.reply_json(400, {"error": str(error)})
            self.pause_survey()
            if request and request.mode == AIRBAND_MODE:
                sweep.focus = AIRBAND_RANGE
            state["survey_focus"] = sweep.focus
        return self.reply_json(200, state)

    def configure_band_monitor(self):
        sweep = self.receiver_state
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 128:
                raise ValueError
            value = json.loads(self.rfile.read(length))
            if value is not None and value != {"preset": AIRBAND_PRESET}:
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            return self.reply_json(400, {"error": "Expected the civil-vhf-airband preset or null"})
        if value is not None and not sweep.band_monitor.available:
            return self.reply_json(503, {"error": "Air Band Monitor requires SciPy and the default 56 MS/s receiver setup"})
        with sweep.navigation_lock:
            self.pause_survey()
            if value is None:
                sweep.listening.stop_airband()
            state = sweep.band_monitor.configure(AIRBAND_PRESET if value else None)
            if state["enabled"]:
                sweep.focus = AIRBAND_RANGE
            state["survey_focus"] = sweep.focus
        return self.reply_json(200, state)

    def configure_sweep(self):
        sweep = self.receiver_state
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 128:
                raise ValueError
            value = json.loads(self.rfile.read(length))
            if self.path == "/api/antenna":
                with sweep.navigation_lock:
                    if not isinstance(value, str) or value not in sweep.antenna_options:
                        raise ValueError
                    self.pause_survey()
                    sweep.requested_antenna = value
                    sweep.antenna_error = None
            elif self.path == "/api/image-reject":
                if not sweep.image_reject_available or type(value) is not bool:
                    raise ValueError
                sweep.image_reject_requested = value
            elif self.path == "/api/gain":
                if sweep.snapshot["demo"] or type(value) not in (int, float) or not 0 <= value <= 76:
                    raise ValueError
                with sweep.navigation_lock:
                    self.pause_survey()
                    sweep.requested_gain = value
            elif self.path == "/api/averages":
                if sweep.snapshot["demo"] or type(value) is not int or not 1 <= value <= MAX_AVERAGES:
                    raise ValueError
                with sweep.navigation_lock:
                    self.pause_survey()
                    sweep.requested_averages = value
            else:
                if value is not None:
                    if (not isinstance(value, list) or len(value) != 2
                            or any(type(edge) not in (int, float) for edge in value)
                            or not LOW <= value[0] < value[1] <= HIGH):
                        raise ValueError
                    value = tuple(value)
                with sweep.navigation_lock:
                    self.pause_survey()
                    sweep.focus = value
        except (ValueError, UnicodeError):
            messages = {
                "/api/antenna": "Expected one of the live receiver's antenna options",
                "/api/gain": "Expected live RX gain from 0 to 76 dB",
                "/api/averages": f"Expected an integer from 1 to {MAX_AVERAGES} on a live receiver",
                "/api/focus": "Expected a frequency range in Hz or null",
                "/api/image-reject": "Image rejection requires a live paired sweep at 56 MS/s and a boolean value",
            }
            self.send_error(400, messages[self.path])
            return
        self.reply_json(200, value)

    def reply_json(self, status, value):
        self.reply("application/json", json.dumps(value, allow_nan=False).encode(), status)

    def reply(self, kind, body, status=200, *, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass
