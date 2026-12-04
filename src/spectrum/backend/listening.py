"""Channel settings and bounded IQ/PCM delivery from the current capture."""
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from queue import Empty, Full, Queue
import struct
import threading

import numpy as np

from .band_monitor import AIRBAND_MODE, AIRBAND_PRESET, AIRBAND_RANGE
from .bookmarks import default_bookmark_path
from .demodulation import (
    AUDIO_RATE, BROADCAST_FM_MODES, ChannelDemodulator, FrequencyTranslatedDecimator, signal,
)
from .demodulators.acars import AcarsDecoder
from .demodulators.dab import DabReceiver, available as dab_available
from .demodulators.modes import (
    BURST_FSK_MODES, DAB_FILTER, DAB_IQ_RATE, LEGACY_IQ_PRESETS, RAMSES_MODE, channel_filter_preset, iq_output_rate,
)
from .demodulators.orbit.mac import orbit_mac_role, orbit_peer
from .demodulators.orbit.receiver import OrbitReceiver
from .demodulators.pager import PAGING_SETUP, PagingDecoder
from .demodulators.rds.groups import RdsStation
from .demodulators.ramses import RamsesDecoder
from .demodulators.subghz import BurstFskDecoder
from .demodulators.telemetry import TelemetryDecoder
from .orbit_recording import OrbitRecording
from .ramses_activity import RamsesActivity
from .sweep_plan import HIGH, LOW


ACARS_LOG_LIMIT = 100
PAGING_LOG_LIMIT = 100
TELEMETRY_LOG_LIMIT = 100
BURST_FSK_LOG_LIMIT = 100
VHF_QPSK_LOG_LIMIT = 100
MAX_ORBIT_CHANNELS = 6


@dataclass(frozen=True)
class Tune:
    frequency_hz: int
    mode: str
    filter_hz: int
    squelch_dbfs: int | None
    deemphasis_us: int

    @property
    def audio_channels(self):
        if self.mode in ("iq", "acars", "pager", "telemetry", "vhf_qpsk", AIRBAND_MODE, *BURST_FSK_MODES):
            return 0
        return 2 if self.mode in ("wfm_stereo", "dab") else 1

    def iq_rate_hz(self, capture=None):
        if self.mode == "iq":
            rate = capture.rate_hz if capture and capture.contains(self) else None
            return iq_output_rate(self.filter_hz, rate)
        return None

    @property
    def sample_size(self):
        return 8 if self.mode == "iq" else 2 * self.audio_channels

    @property
    def edges(self):
        if self.mode == "usb":
            return self.frequency_hz, self.frequency_hz + self.filter_hz
        if self.mode == "lsb":
            return self.frequency_hz - self.filter_hz, self.frequency_hz
        half = self.filter_hz / 2
        return self.frequency_hz - half, self.frequency_hz + half


AIRBAND_TUNE = Tune(sum(AIRBAND_RANGE) // 2, AIRBAND_MODE, AIRBAND_RANGE[1] - AIRBAND_RANGE[0], None, 50)


@dataclass(frozen=True)
class IQCapture:
    center_hz: float
    rate_hz: float
    window: tuple
    focus: tuple
    antenna: str | None = None

    def contains(self, request):
        low, high = request.edges
        return self.window[0] <= low and high <= self.window[1]


class CaptureUnavailable(ValueError):
    pass


class ChannelChanged(ValueError):
    pass


class PagingUnavailable(ValueError):
    pass


class DabUnavailable(ValueError):
    pass


class AirBandUnavailable(ValueError):
    pass


def bookmark_tune(bookmark):
    label = bookmark["modulation"].strip().lower()
    frequency = round(bookmark["frequency_hz"])
    if label in ("fm-n", "narrow fm"):
        label = "nfm"
    elif label in ("fm-w", "wide fm", "broadcast fm", "broadcast fm mono"):
        label = "wfm"
    elif label in ("fm stereo", "wfm stereo", "broadcast fm stereo", "wfm_st"):
        label = "wfm_stereo"
    elif label in ("pocsag", "flex", "pocsag / flex"):
        label = "pager"
    elif label in ("orbit_ln", "orbit_duplex"):
        label = "vhf_qpsk"
    mode = label
    preset = channel_filter_preset(mode)
    if preset is None:
        mode = "wfm" if 87.5e6 <= frequency <= 108e6 else "nfm"
        preset = channel_filter_preset(mode)
    width = round(bookmark["bandwidth_hz"] or 0)
    if not preset["min"] <= width <= preset["max"]:
        width = preset["default"]
    return Tune(frequency, "iq" if mode in LEGACY_IQ_PRESETS else mode, width, None, 50)


def validate_tune(value, low, high):
    if not isinstance(value, dict) or not {"frequency_hz", "mode"} <= value.keys() or value.keys() - {
        "frequency_hz", "mode", "filter_hz", "squelch_dbfs", "deemphasis_us",
    }:
        raise ValueError("Expected a channel frequency and mode, with optional filter, squelch and de-emphasis")
    mode = value["mode"]
    if mode == AIRBAND_MODE:
        frequency = value["frequency_hz"]
        width = value.get("filter_hz", AIRBAND_TUNE.filter_hz)
        if (type(frequency) is not int or frequency != AIRBAND_TUNE.frequency_hz
                or type(width) is not int or width != AIRBAND_TUNE.filter_hz
                or value.get("squelch_dbfs") is not None or value.get("deemphasis_us", 50) != 50
                or low > AIRBAND_RANGE[0] or high < AIRBAND_RANGE[1]):
            raise ValueError("Air Band Monitor uses the fixed 117.975–137 MHz passband.")
        return AIRBAND_TUNE
    preset = channel_filter_preset(mode) if isinstance(mode, str) else None
    if preset is None:
        raise ValueError("Choose a supported channel mode")
    width = value.get("filter_hz", preset["default"])
    if type(width) is not int or not preset["min"] <= width <= preset["max"]:
        raise ValueError(f"Choose a filter width from {preset['min']} to {preset['max']} Hz for {mode.upper()}")
    frequency = value["frequency_hz"]
    if type(frequency) is not int or not low <= frequency <= high:
        raise ValueError("Set a channel frequency within 70 MHz–6 GHz")
    squelch = value.get("squelch_dbfs")
    if squelch is not None and (type(squelch) is not int or not -140 <= squelch <= 0):
        raise ValueError("Squelch must be off (null) or an integer from −140 to 0 dBFS")
    deemphasis = value.get("deemphasis_us", 50)
    if type(deemphasis) is not int or deemphasis not in (50, 75):
        raise ValueError("FM de-emphasis must be 50 or 75 µs")
    request = Tune(frequency, "iq" if mode in LEGACY_IQ_PRESETS else mode, width, squelch, deemphasis)
    if request.edges[0] < low or request.edges[1] > high:
        raise ValueError("The entire channel must fit within 70 MHz–6 GHz")
    return request


class Listening:
    def __init__(self, paging_binary=None, orbit_capture_dir=None, band_monitor=None, *, parent=None):
        self.parent = parent
        self.condition = parent.condition if parent else threading.Condition()
        self.request = None
        self.additional_channels = ()
        self.extra_channels = {}
        self.next_channel_id = 1
        self.band_monitor = band_monitor
        self.capture = None
        self.revision = 0
        self.epoch = 0
        self.stopped_epoch = 0
        self.sequence = 0
        self.frames = deque(maxlen=6)
        self.applied_revision = None
        self.power = None
        self.snr = None
        self.squelched = False
        self.broadcast = None
        self.dab = None
        self.dab_logo = None
        self.dab_station = None
        self.rds_station = None
        self.acars_messages = deque(maxlen=ACARS_LOG_LIMIT)
        self.acars_revision = 0
        self.paging_binary = paging_binary
        self.paging_messages = deque(maxlen=PAGING_LOG_LIMIT)
        self.paging_revision = 0
        self.telemetry_messages = deque(maxlen=TELEMETRY_LOG_LIMIT)
        self.telemetry_revision = 0
        self.burst_fsk_messages = deque(maxlen=BURST_FSK_LOG_LIMIT)
        self.burst_fsk_revision = 0
        self.ramses_activity = None
        self.vhf_qpsk_messages = deque(maxlen=VHF_QPSK_LOG_LIMIT)
        self.vhf_qpsk_revision = 0
        self.orbit_generation = 0
        self.orbit_activity = {}
        self.orbit_recording = parent.orbit_recording if parent else OrbitRecording(
            orbit_capture_dir or default_bookmark_path().parent / "captures")
        self.error = None

    def channel_snapshot(self):
        band = self.band_monitor.snapshot() if self.request and self.request.mode == AIRBAND_MODE else None
        applied = (self.revision if band["receiving"] else None) if band else self.applied_revision
        return {"settings": asdict(self.request) if self.request else None,
                "revision": self.revision, "applied_revision": applied,
                "power_dbfs": self.power, "snr_db": self.snr, "squelched": self.squelched,
                "audio_rate_hz": AUDIO_RATE,
                "iq_rate_hz": self.request.iq_rate_hz(self.capture) if self.request else None,
                "audio_channels": self.request.audio_channels if self.request else 0,
                "audio_epoch": self.epoch, "broadcast": self.broadcast, "dab": self.dab,
                "error": band["error"] if band else self.error}

    def snapshot(self):
        with self.condition:
            capture = self.capture
            activity = [carrier.copy() for channel in (self, *self.extra_channels.values())
                        for carrier in channel.orbit_activity.values()]
            return {**self.channel_snapshot(), "available": signal is not None,
                    "additional_channels": [asdict(channel) for channel in self.additional_channels],
                    "channels": [{"id": id_, **channel.channel_snapshot()} for id_, channel in self.extra_channels.items()],
                    "max_orbit_channels": MAX_ORBIT_CHANNELS,
                    "capture": asdict(capture) if capture else None, "window": capture.window if capture else None,
                    "acars_revision": self.acars_revision,
                    "paging_available": self.paging_binary is not None, "paging_revision": self.paging_revision,
                    "dab_available": dab_available() and signal is not None,
                    "telemetry_revision": self.telemetry_revision,
                    "burst_fsk_revision": self.burst_fsk_revision,
                    "vhf_qpsk_revision": self.vhf_qpsk_revision,
                    "orbit_generation": self.orbit_generation,
                    "orbit_activity": sorted(activity, key=lambda carrier: carrier["frequency_hz"]),
                    "orbit_peers": self.orbit_peers(),
                    "orbit_capture": self.orbit_recording.snapshot()}

    def channel(self, channel_id):
        with self.condition:
            return self.extra_channels.get(channel_id)

    def select_dab_station(self, station, revision):
        with self.condition:
            if revision != self.revision or not self.request or self.request.mode != "dab":
                raise ChannelChanged("The DAB channel changed. Select the station again.")
            if station is not None:
                selected = next((item for item in (self.dab or {}).get("stations", []) if item["id"] == station), None)
                if not selected:
                    raise ValueError("That station is not in the current DAB ensemble.")
                if not self.dab["codecs"][selected["codec"]]:
                    raise DabUnavailable("The receiver is missing the audio codec for that station.")
            if station != self.dab_station:
                self.dab_station = station
                self.dab_logo = None
                self.frames.clear()
                self.append(b"")
                if self.dab:
                    self.dab = {**self.dab, "selected": station, "audio_locked": False, "now_playing": None,
                                "station_logo": None}
            return self.channel_snapshot()

    def read_dab_station(self):
        with self.condition:
            return self.dab_station

    def station_logo(self, logo_id):
        with self.condition:
            logo = self.dab_logo
            return logo if logo and logo.id == logo_id else None

    def publish_dab(self, revision, epoch, station, pcm, power, snr, info, logo=None):
        with self.condition:
            if (revision, epoch, station) != (self.revision, self.epoch, self.dab_station):
                return
            self.applied_revision = revision
            self.power = round(power, 1)
            self.snr = round(snr, 1) if snr is not None else None
            self.dab = {**info, "station_logo": logo.snapshot() if logo else None}
            self.dab_logo = logo
            for offset in range(0, len(pcm), 8192):
                self.append(pcm[offset:offset + 8192])

    def sessions(self):
        with self.condition:
            return (self, *self.extra_channels.values())

    def _orbit_tunes(self):
        return [(id_, tune) for id_, session in ((None, self), *self.extra_channels.items())
                if session.request and session.request.mode == "vhf_qpsk"
                for tune in (session.request, *session.additional_channels)]

    def orbit_peers(self):
        with self.condition:
            hints = [(tune, orbit_peer(tune.frequency_hz, tune.filter_hz)) for _, tune in self._orbit_tunes()]
            carriers = {hint["carrier_frequency_hz"] for _, hint in hints if hint}
            return [{"tuned_frequency_hz": tune.frequency_hz, **hint,
                     "peer_configured": hint["peer_frequency_hz"] in carriers}
                    for tune, hint in hints if hint]

    def add_orbit_peer(self, frequency_hz, focus, max_span, *, focus_locked=False):
        with self.condition:
            tunes = self._orbit_tunes()
            source = next((tune for _, tune in tunes if tune.frequency_hz == frequency_hz), None)
            hint = orbit_peer(source.frequency_hz, source.filter_hz) if source else None
            if hint is None:
                raise ChannelChanged("No observed peer is available for the selected Orbit channel.")
            peer_hz = hint["peer_frequency_hz"]
            existing = next(((id_, tune) for id_, tune in tunes
                             if tune.edges[0] <= peer_hz <= tune.edges[1]), None)
            peer_id, peer = existing if existing else (self.next_channel_id, replace(source, frequency_hz=peer_hz))
            low = min(source.edges[0], peer.edges[0])
            high = max(source.edges[1], peer.edges[1])
            if not (focus and focus[1] - focus[0] <= max_span and focus[0] <= low and high <= focus[1]):
                if focus_locked:
                    raise CaptureUnavailable("Stop Air Band Monitor to receive both Orbit frequencies.")
                if self.capture:
                    for session in self.sessions():
                        for tune in (session.request, *session.additional_channels):
                            if tune and self.capture.contains(tune):
                                low = min(low, tune.edges[0])
                                high = max(high, tune.edges[1])
                span = high - low
                if span > max_span:
                    raise CaptureUnavailable("Both Orbit frequencies and the receiving channels must fit in one IQ capture.")
                margin = min(100_000, (max_span - span) / 2)
                focus = (max(LOW, low - margin), min(HIGH, high + margin))
            if not existing:
                self.configure_extra(None, peer, focus, wait_for_capture=True)
            return peer_id, focus

    def configure_extra(self, channel_id, request, focus, revision=None, *, wait_for_capture=False):
        with self.condition:
            if channel_id is None:
                if request is None:
                    raise ValueError("Choose a channel frequency and demodulator.")
                channel = Listening(self.paging_binary, band_monitor=self.band_monitor, parent=self)
                channel.capture = self.capture
                channel.configure(request, focus, wait_for_capture=wait_for_capture)
                self.extra_channels[self.next_channel_id] = channel
                self.next_channel_id += 1
            else:
                channel = self.extra_channels[channel_id]
                channel.configure(request, focus, revision=revision)
                if request is None:
                    del self.extra_channels[channel_id]
            return self.snapshot()

    def stop_all(self):
        with self.condition:
            for channel in self.sessions():
                channel._set_request(None)
            self.extra_channels.clear()
            if self.band_monitor is not None and self.band_monitor.session is not None:
                self.band_monitor.configure(None)
            return self.snapshot()

    def stop_airband(self):
        with self.condition:
            if self.request and self.request.mode == AIRBAND_MODE:
                self._set_request(None)
            for id_, channel in tuple(self.extra_channels.items()):
                if channel.request.mode == AIRBAND_MODE:
                    channel._set_request(None)
                    del self.extra_channels[id_]

    def acars_log(self):
        with self.condition:
            return {"messages": list(reversed(self.acars_messages))}

    def paging_log(self):
        with self.condition:
            return {"messages": list(reversed(self.paging_messages))}

    def telemetry_log(self):
        with self.condition:
            return {"messages": list(reversed(self.telemetry_messages))}

    def burst_fsk_log(self):
        with self.condition:
            return {"messages": list(reversed(self.burst_fsk_messages))}

    def ramses_map(self):
        with self.condition:
            return self.ramses_activity.snapshot(datetime.now(timezone.utc)) if self.ramses_activity else None

    def vhf_qpsk_log(self):
        with self.condition:
            return {"messages": list(reversed(self.vhf_qpsk_messages))}

    def start_orbit_capture(self, revision, generation=None):
        with self.condition:
            if revision != self.revision or (generation is not None and generation != self.orbit_generation):
                raise ValueError("The channel selection changed. Start the capture again.")
            sessions = [channel for channel in self.sessions() if channel.request and channel.request.mode == "vhf_qpsk"]
            if not sessions:
                raise ValueError("Start an Orbit channel before capturing packets.")
            frequencies = [frequency for channel in sessions for frequency in channel.orbit_activity]
            self.orbit_recording.start(sessions[0].request.frequency_hz, frequencies)
            return self.snapshot()

    def vhf_qpsk_batches(self, cursor, generation):
        """Yield new records until the channel selection changes."""
        while True:
            with self.condition:
                self.condition.wait_for(
                    lambda: self.orbit_generation != generation or self.vhf_qpsk_revision > cursor, timeout=2)
                stopped = self.orbit_generation != generation
                records = [frame for frame in self.vhf_qpsk_messages
                           if frame["id"] > cursor and frame["orbit_generation"] == generation]
                cursor = self.vhf_qpsk_revision
            if records or not stopped:
                yield records
            if stopped:
                return

    def configure(self, request, focus, *, additional_channels=None, revision=None, wait_for_capture=False):
        with self.condition:
            if revision is not None and revision != self.revision:
                raise ChannelChanged("The channel selection changed. Apply the change again.")
            orbit = request is not None and request.mode == "vhf_qpsk"
            editing_list = additional_channels is not None
            if additional_channels is None:
                additional_channels = self.additional_channels if orbit else ()
            additional_channels = tuple(additional_channels)
            if additional_channels and (not orbit or any(channel.mode != "vhf_qpsk" for channel in additional_channels)):
                raise ValueError("Additional channels require Orbit LN decoding.")
            if orbit:
                channels = (request, *additional_channels)
                if len(channels) > MAX_ORBIT_CHANNELS:
                    raise ValueError(f"Orbit LN supports up to {MAX_ORBIT_CHANNELS} channels.")
                if len({channel.frequency_hz for channel in channels}) != len(channels):
                    raise ValueError("Choose a different frequency for each Orbit channel.")
            if request is not None:
                owner = self.parent or self
                other_tunes = {(tune.mode, tune.frequency_hz)
                               for session in owner.sessions() if session is not self
                               for tune in (session.request, *session.additional_channels) if tune}
                if any(tune.mode in ("vhf_qpsk", AIRBAND_MODE) and (tune.mode, tune.frequency_hz) in other_tunes
                       for tune in (request, *additional_channels)):
                    raise ValueError("This frequency and demodulator are already running.")
                if request.mode == AIRBAND_MODE:
                    if self.band_monitor is None or not self.band_monitor.available:
                        raise AirBandUnavailable("Air Band Monitor requires SciPy and the default 56 MS/s receiver setup.")
                    self.band_monitor.configure(AIRBAND_PRESET)
                elif request.mode == "pager" and self.paging_binary is None:
                    raise PagingUnavailable(PAGING_SETUP)
                elif request.mode == "dab" and not (dab_available() and signal is not None):
                    raise DabUnavailable("Install SciPy and Numba on the receiver to enable DAB.")
                previous = (self.request, *self.additional_channels)
                check = tuple(channel for channel in (request, *additional_channels)
                              if channel not in previous) if editing_list else (request,)
                if check and request.mode != AIRBAND_MODE and not wait_for_capture:
                    if self.capture is None or self.capture.focus != focus:
                        raise CaptureUnavailable("Zoom the spectrum to a continuous capture before listening.")
                    if any(not self.capture.contains(channel) for channel in check):
                        raise CaptureUnavailable("The entire channel must fit in the current IQ capture.")
            self._set_request(request, additional_channels)
            return self.snapshot()

    def recall(self, preset, low, high, *, focus=None):
        with self.condition:
            start, stop = preset.edges
            supported = preset.mode != "pager" or self.paging_binary is not None
            if self.request is not None and supported and low <= start and stop <= high:
                request = replace(preset, squelch_dbfs=self.request.squelch_dbfs,
                                  deemphasis_us=self.request.deemphasis_us)
                return self.configure(request, focus, wait_for_capture=True)
            return self.snapshot()

    def _set_request(self, request, additional_channels=()):
        if (request, additional_channels) == (self.request, self.additional_channels) and (request is None or not self.error):
            return
        changed_format = (request is not None and self.request is not None
                          and (request.sample_size != self.request.sample_size
                               or request.iq_rate_hz(self.capture) != self.request.iq_rate_hz(self.capture)))
        broadcast = request is not None and request.mode in BROADCAST_FM_MODES
        same_station = (broadcast and self.request is not None and self.request.mode in BROADCAST_FM_MODES
                        and request.frequency_hz == self.request.frequency_hz)
        if not same_station:
            self.rds_station = RdsStation(request.frequency_hz) if broadcast else None
        previous_channels = (self.request, *self.additional_channels)
        if self.request and self.request.mode == AIRBAND_MODE and (not request or request.mode != AIRBAND_MODE):
            self.band_monitor.configure(None)
        self.request = request
        if request and request.mode == RAMSES_MODE:
            if (self.ramses_activity is None or
                    (self.ramses_activity.frequency, self.ramses_activity.bandwidth) != (request.frequency_hz, request.filter_hz)):
                self.ramses_activity = RamsesActivity(request.frequency_hz, request.filter_hz,
                                                      datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        else:
            self.ramses_activity = None
        self.dab_station = None
        self.additional_channels = additional_channels
        if (request and request.mode == "vhf_qpsk") or any(
                channel and channel.mode == "vhf_qpsk" for channel in previous_channels):
            owner = self.parent or self
            owner.orbit_generation += 1
            owner.orbit_recording.stop()
        activity = {}
        if request is not None and request.mode == "vhf_qpsk":
            for channel in sorted((request, *additional_channels), key=lambda channel: channel.frequency_hz):
                frequency = channel.frequency_hz
                activity[frequency] = (self.orbit_activity.get(frequency) if channel in previous_channels else None) or {
                    "frequency_hz": frequency, "verified": 0, "data": 0, "qam64": 0, "undecoded": 0,
                }
        self.orbit_activity = activity
        self.revision += 1
        self.interrupt(keep_rds=same_station)
        if request is None or changed_format:
            self.stopped_epoch = self.epoch

    def set_capture(self, capture):
        with self.condition:
            for channel in self.sessions():
                request = channel.request
                changed_format = request and request.iq_rate_hz(channel.capture) != request.iq_rate_hz(capture)
                channel.capture = capture
                if request is not None:
                    channel.interrupt()
                    if changed_format:
                        channel.stopped_epoch = channel.epoch

    def interrupt(self, keep_rds=True):
        with self.condition:
            self.epoch += 1
            self.applied_revision = self.power = self.snr = None
            self.squelched = False
            self.dab = None
            self.dab_logo = None
            if keep_rds:
                self.mark_rds_unlocked()
            else:
                self.broadcast = None
            self.error = None
            self.frames.clear()
            self.append(b"")

    def mark_rds_unlocked(self):
        rds = self.broadcast.get("rds") if self.broadcast else None
        self.broadcast = {"stereo_locked": False, "rds": {**rds, "locked": False, "block_quality": None}} \
            if rds and rds.get("pi") else None

    def append(self, payload):
        sample_size = self.request.sample_size if self.request else 2
        if sample_size:
            self.sequence += 1
            packet = struct.pack("<III", self.epoch, self.sequence, len(payload) // sample_size) + payload
            self.frames.append((self.sequence, packet))
        self.condition.notify_all()

    def read_settings(self, for_audio=False):
        with self.condition:
            request = None if for_audio and self.error else self.request
            return request, self.capture, self.revision, self.epoch

    def read_work(self, capture):
        with self.condition:
            request = self.request
            if request is None or request.mode == AIRBAND_MODE or self.capture is not capture or self.error:
                return None, (), self.revision, self.epoch
            orbit = request.mode == "vhf_qpsk"
            channels = tuple(channel for channel in (request, *self.additional_channels)
                             if capture.contains(channel)) if orbit else ()
            if not channels and (orbit or not capture.contains(request)):
                request = None
            return request, channels, self.revision, self.epoch

    def read_rds_station(self, revision, epoch):
        with self.condition:
            if revision == self.revision and epoch == self.epoch:
                return self.rds_station
            return None

    def publish(self, revision, epoch, pcm, power, squelched, broadcast=None, snr=None, acars=(), telemetry=(),
                vhf_qpsk=(), burst_fsk=()):
        with self.condition:
            if revision == self.revision and epoch == self.epoch:
                owner = self.parent or self
                self.applied_revision = revision
                self.power = round(power, 1) if power is not None else None
                self.snr = round(snr, 1) if snr is not None else None
                self.squelched = squelched
                self.broadcast = broadcast
                if self.request and self.request.mode == "acars":
                    for message in acars:
                        owner.acars_revision += 1
                        owner.acars_messages.append({
                            **message, "id": owner.acars_revision, "frequency_hz": self.request.frequency_hz,
                            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                        })
                elif self.request and self.request.mode == "telemetry":
                    for packet in telemetry:
                        owner.telemetry_revision += 1
                        owner.telemetry_messages.append({
                            **packet, "id": owner.telemetry_revision, "frequency_hz": self.request.frequency_hz,
                            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                        })
                elif self.request and self.request.mode in BURST_FSK_MODES:
                    for frame in burst_fsk:
                        owner.burst_fsk_revision += 1
                        received = datetime.now(timezone.utc)
                        packet = {
                            **frame, "id": owner.burst_fsk_revision, "mode": self.request.mode,
                            "frequency_hz": self.request.frequency_hz,
                            "received_at": received.isoformat(timespec="milliseconds"),
                        }
                        owner.burst_fsk_messages.append(packet)
                        if self.ramses_activity is not None:
                            self.ramses_activity.observe(packet, received)
                elif self.request and self.request.mode == "vhf_qpsk":
                    for frame in vhf_qpsk:
                        owner.vhf_qpsk_revision += 1
                        record = {
                            "frequency_hz": self.request.frequency_hz,
                            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                            **frame, "id": owner.vhf_qpsk_revision,
                            "channel_revision": revision, "orbit_generation": owner.orbit_generation,
                        }
                        mac = record.get("orbit_mac")
                        if record.get("mac_crc_verified") and mac:
                            peer = orbit_peer(record["frequency_hz"], self.request.filter_hz)
                            if peer and orbit_mac_role(mac) == peer["role"]:
                                record["orbit_peer"] = peer
                        owner.vhf_qpsk_messages.append(record)
                        alternate = record.get("phy_variant") == "alternate_sync"
                        verified = record.get("mac_crc_verified")
                        carrier = self.orbit_activity.get(record["frequency_hz"])
                        if carrier is not None and verified:
                            carrier["verified"] += 1
                            carrier["data"] += (record.get("orbit_mac") or {}).get("frame_type") == 4
                            carrier["qam64"] += record.get("modulation") == "64-QAM"
                            if "qam64_reference_sync_sample" in record and carrier["undecoded"]:
                                carrier["undecoded"] -= 1
                        elif carrier is not None and alternate:
                            carrier["undecoded"] += 1
                        if alternate or verified:
                            self.orbit_recording.append(record)
                    if vhf_qpsk:
                        self.condition.notify_all()
                else:
                    self.append(pcm)

    def publish_pages(self, revision, epoch, messages):
        if not messages:
            return
        with self.condition:
            if revision == self.revision and epoch == self.epoch and self.request and self.request.mode == "pager":
                owner = self.parent or self
                for message in messages:
                    owner.paging_revision += 1
                    owner.paging_messages.append({
                        **message, "id": owner.paging_revision, "frequency_hz": self.request.frequency_hz,
                        "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    })

    def mark_gap(self, revision, epoch):
        with self.condition:
            if revision == self.revision and epoch == self.epoch:
                self.frames.clear()
                self.power = self.snr = None
                self.dab = None
                self.dab_logo = None
                self.mark_rds_unlocked()
                self.append(b"")

    def fail(self, revision, epoch, error):
        with self.condition:
            if revision == self.revision and epoch == self.epoch:
                self.interrupt()
                self.error = str(error)

    def stream(self, write, session, sample_size):
        cursor = None
        while True:
            with self.condition:
                if not self.request or session < self.stopped_epoch or self.request.sample_size != sample_size:
                    return
                if not self.frames or (cursor is not None and self.frames[-1][0] <= cursor):
                    self.condition.wait(timeout=1)
                    if not self.request or session < self.stopped_epoch or self.request.sample_size != sample_size:
                        return
                if self.frames and (cursor is None or self.frames[-1][0] > cursor):
                    first, _ = self.frames[0]
                    cursor, packet = (self.frames[-1] if cursor is None or cursor < first - 1
                                      else self.frames[cursor + 1 - first])
                else:
                    # Heartbeat keeps a silent or unavailable source observable and checks for disconnects.
                    cursor = self.sequence
                    packet = struct.pack("<III", self.epoch, cursor, 0)
            write(packet)


class ChannelTap:
    """Copy each receiver IQ block once and share it among channel workers."""

    def __init__(self, listening, capture, band=None):
        self.listening = listening
        self.capture = capture
        self.band = band
        self.count = round(capture.rate_hz * 0.02)
        self.primary = ChannelWorker(listening, capture)
        self.queue = self.primary.queue
        self.workers = {listening: self.primary}
        self.retired = []
        self.serial = self.filled = 0
        self.clock_origin = None
        self.sample_offset = 0
        self.buffer = None

    def __enter__(self):
        self.listening.set_capture(self.capture)
        if signal is not None:
            self.primary.start()
        return self

    def __exit__(self, *_args):
        self.listening.set_capture(None)
        workers = (*self.workers.values(), *self.retired)
        for worker in workers:
            worker.stopping.set()
        for worker in workers:
            if worker.thread is not None:
                worker.thread.join()

    def push(self, samples):
        if self.band is not None:
            self.band.push(samples)
        sessions = self.listening.sessions()
        active = []
        for session in sessions:
            request, _, revision, epoch = session.read_work(self.capture)
            if request is not None:
                worker = self.workers.get(session)
                if worker is None:
                    worker = ChannelWorker(session, self.capture)
                    try:
                        worker.start()
                    except RuntimeError as error:
                        session.fail(revision, epoch, error)
                        continue
                    self.workers[session] = worker
                active.append((worker, (revision, epoch)))
        for session in self.workers.keys() - set(sessions):
            worker = self.workers.pop(session)
            worker.stopping.set()
            self.retired.append(worker)
        self.retired = [worker for worker in self.retired if worker.thread.is_alive()]
        if not active:
            self.reset_clock()
            return
        while len(samples):
            if self.filled == 0:
                self.buffer = np.empty(self.count, dtype=np.complex64)
            count = min(len(samples), self.count - self.filled)
            self.buffer[self.filled:self.filled + count] = samples[:count]
            self.filled += count
            samples = samples[count:]
            if self.filled == self.count:
                self.serial += 1
                if self.clock_origin is None:
                    self.clock_origin = datetime.now(timezone.utc) - timedelta(seconds=self.count / self.capture.rate_hz)
                for worker, version in active:
                    worker.submit((self.serial, version, self.buffer, self.clock_origin, self.sample_offset))
                self.sample_offset += self.count
                self.filled = 0

    def reset_clock(self):
        self.filled = self.sample_offset = 0
        self.clock_origin = None

    def gap(self):
        if self.band is not None:
            self.band.gap()
        self.reset_clock()
        with self.listening.condition:
            for session in self.listening.sessions():
                if session.request is not None:
                    session.interrupt()


class ChannelWorker:
    def __init__(self, listening, capture):
        self.listening = listening
        self.capture = capture
        self.queue = Queue(maxsize=4)
        self.stopping = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True, name="channel-dsp")
        self.thread.start()

    def submit(self, block):
        try:
            self.queue.put_nowait(block)
        except Full:
            # A slow decoder drops its own blocks without blocking the receiver.
            pass

    def run(self):
        previous = 0
        version = None
        dsp = None
        acars = None
        pager = None
        telemetry = None
        burst_fsk = None
        vhf_qpsk = None
        translate = None
        dab = None
        try:
            while not self.stopping.is_set():
                try:
                    block = self.queue.get(timeout=0.04)
                except Empty:
                    block = None
                request, orbit_channels, revision, epoch = self.listening.read_work(self.capture)
                capture = self.capture
                current = (revision, epoch)
                if pager is not None and (request is None or version != current):
                    pager.close()
                    pager = None
                if request is None:
                    if dab is not None:
                        dab.close()
                        dab = None
                    continue
                try:
                    if block is None:
                        if pager is not None:
                            self.listening.publish_pages(revision, epoch, pager.read())
                        continue
                    serial, block_version, samples, clock_origin, sample_offset = block
                    if block_version != current:
                        continue
                    missed = version == block_version and serial != previous + 1
                    if missed:
                        self.listening.mark_gap(revision, epoch)
                        if pager is not None:
                            pager.close()
                            pager = None
                    if missed or version != block_version:
                        if dab is not None:
                            dab.close()
                            dab = None
                        if orbit_channels:
                            vhf_qpsk = OrbitReceiver(capture, request, orbit_channels, clock_origin, sample_offset)
                        else:
                            vhf_qpsk = None
                            rate, offset = capture.rate_hz, request.frequency_hz - capture.center_hz
                            translate = None
                            dab_rate = request.mode == "dab" or request.iq_rate_hz() == DAB_IQ_RATE
                            broadband_iq = request.mode == "iq" and request.filter_hz > DAB_FILTER
                            if (dab_rate or (self.listening.parent is not None and not broadband_iq)) and rate >= 8_000_000:
                                minimum_rate = 4_000_000 if dab_rate else 2_000_000
                                translate = FrequencyTranslatedDecimator(rate, offset, minimum_rate)
                                rate, offset = translate.rate, 0
                            dsp = ChannelDemodulator(rate, offset,
                                                     request.mode, request.filter_hz, request.deemphasis_us,
                                                     rds_station=self.listening.read_rds_station(revision, epoch))
                        acars = AcarsDecoder(AUDIO_RATE) if request.mode == "acars" else None
                        telemetry = TelemetryDecoder() if request.mode == "telemetry" else None
                        if request.mode == RAMSES_MODE:
                            burst_fsk = RamsesDecoder()
                        else:
                            burst_fsk = BurstFskDecoder(request.mode) if request.mode in BURST_FSK_MODES else None
                        if request.mode == "pager":
                            pager = PagingDecoder(self.listening.paging_binary)
                        if request.mode == "dab":
                            dab = DabReceiver()
                        version = block_version
                    previous = serial
                    if vhf_qpsk is not None:
                        records, power, snr = vhf_qpsk.process(samples)
                        self.listening.publish(revision, epoch, b"", power, False, snr=snr, vhf_qpsk=records)
                        continue
                    output, power = dsp.process(translate.process(samples) if translate else samples)
                    if dab is not None:
                        station = self.listening.read_dab_station()
                        dab.select(station)
                        pcm = dab.process(output)
                        self.listening.publish_dab(revision, epoch, station, pcm, power, dsp.snr_db,
                                                   dab.snapshot(), dab.station_logo())
                    elif pager is not None:
                        self.listening.publish_pages(revision, epoch, pager.read())
                        pager.feed(output)
                        self.listening.publish(revision, epoch, b"", power, False, snr=dsp.snr_db)
                    elif acars is not None:
                        self.listening.publish(revision, epoch, b"", power, False, snr=dsp.snr_db,
                                               acars=acars.process(output))
                    elif telemetry is not None:
                        self.listening.publish(revision, epoch, b"", power, False, snr=dsp.snr_db,
                                               telemetry=telemetry.process(output))
                    elif burst_fsk is not None:
                        self.listening.publish(revision, epoch, b"", power, False, snr=dsp.snr_db,
                                               burst_fsk=burst_fsk.process(output))
                    elif request.mode == "iq":
                        self.listening.publish(revision, epoch, output.astype("<c8", copy=False).tobytes(),
                                               power, False, snr=dsp.snr_db)
                    else:
                        closed = request.squelch_dbfs is not None and power < request.squelch_dbfs
                        pcm = (np.zeros(output.shape, dtype="<i2") if closed
                               else (np.clip(output, -1, 1) * 32767).astype("<i2"))
                        self.listening.publish(revision, epoch, pcm.tobytes(), power, closed, dsp.snapshot(), snr=dsp.snr_db)
                except Exception as error:
                    self.listening.fail(revision, epoch, error)
        finally:
            if dab is not None:
                dab.close()
            if pager is not None:
                pager.close()
