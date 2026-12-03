from datetime import datetime, timedelta, timezone
from fcntl import LOCK_EX, flock
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import selectors
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.orbit_link_timing import extract_timing, measure_pair, read_capture, read_captures
from src.spectrum.backend.dashboard_http import DashboardHandler
from src.spectrum.backend.listening import IQCapture, Listening, validate_tune
from src.spectrum.backend.orbit_pcapng import capture_header, frame_blocks
from src.spectrum.backend.orbit_recording import OrbitRecording
from src.spectrum.backend.vhf_qpsk import decode_ethernet, decode_orbit_mac, orbit_crc8


FREQUENCY = 154_907_300
CONTROL = {"host_payload_hex": "1620", "mac_crc_verified": True, "symbol_count": 88, "marker_hex": "5F75"}
ALTERNATE = {"phy_variant": "alternate_sync", "duration_ms": 25.38, "pilot_pairs": 12, "sync_correlation": 0.967}


def read_blocks(data):
    offset = 0
    while offset < len(data):
        kind, length = struct.unpack_from("<II", data, offset)
        end = offset + length
        assert end <= len(data) and length >= 12 and length % 4 == 0
        assert struct.unpack_from("<I", data, end - 4)[0] == length
        yield kind, data[offset + 8:end - 4]
        offset = end


class OrbitCaptureTests(unittest.TestCase):
    def test_sigterm_finalizes_the_queued_recording(self):
        # Run the actual server entry point with a recorder and deterministic frames.
        code = """
from pathlib import Path
from types import SimpleNamespace
import sys
from src.spectrum.backend import server
from src.spectrum.backend.orbit_recording import OrbitRecording
from src.spectrum.backend.tests.test_orbit_pcapng import CONTROL, FREQUENCY

recording = OrbitRecording(Path(sys.argv.pop(1)))
recording.start(FREQUENCY)
recording.append({**CONTROL, 'frequency_hz': FREQUENCY, 'id': 1, 'received_at': '2026-01-01T00:00:00+00:00'})
server.Sweep = lambda *args, **kwargs: SimpleNamespace(listening=SimpleNamespace(orbit_recording=recording))
server.main()
"""
        with TemporaryDirectory() as folder, subprocess.Popen(
                [sys.executable, "-c", code, folder, "--demo", "--port", "0", "--bookmarks-file", ":memory:"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process, selectors.DefaultSelector() as selector:
            try:
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=10), "Receiver did not start")
                self.assertIn(b"Spectrum dashboard:", process.stdout.readline())
                process.terminate()
                output, _ = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, output)
            finally:
                if process.poll() is None:
                    process.kill()
            directory = Path(folder)
            self.assertEqual(list(directory.glob("*.part")), [])
            recording = OrbitRecording(directory)
            self.assertEqual(recording.snapshot()["status"], "saved")
            self.assertEqual([kind for kind, _ in read_blocks(recording.saved_path().read_bytes())], [0x0A0D0D0A, 1, 1, 1, 6])

    def test_recovery_trims_incomplete_blocks_and_leaves_locked_or_invalid_files_alone(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            packet = frame_blocks({**CONTROL, "frequency_hz": FREQUENCY, "id": 1,
                                   "received_at": "2026-01-01T00:00:00+00:00"})
            complete = capture_header([FREQUENCY]) + packet
            invalid = directory / "orbit-0.part"
            invalid.write_bytes(complete[:21])
            saved = directory / "orbit-1.pcapng"
            saved.write_bytes(complete)
            interrupted = directory / "orbit-2.part"
            interrupted.write_bytes(complete + packet[:-3])
            active = directory / "orbit-3.part"
            with active.open("wb") as writer:
                flock(writer, LOCK_EX)
                writer.write(complete)
                writer.flush()
                recording = OrbitRecording(directory)
                self.assertEqual(recording.saved_path(), interrupted.with_suffix(".recovered.pcapng"))
                self.assertEqual(recording.saved_path().read_bytes(), complete)
                self.assertEqual(recording.snapshot()["status"], "saved")
                self.assertFalse(interrupted.exists())
                self.assertEqual(invalid.read_bytes(), complete[:21])
                self.assertEqual(active.read_bytes(), complete)
                self.assertEqual(saved.read_bytes(), complete)

    def test_failed_recording_keeps_the_last_complete_file(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            recording = OrbitRecording(directory)
            recording.start(FREQUENCY)
            recording.stop(wait=True)
            previous = recording.saved_path()

            with patch("src.spectrum.backend.orbit_recording.frame_blocks", side_effect=struct.error("invalid metadata")):
                recording.start(FREQUENCY)
                recording.append({**CONTROL, "frequency_hz": FREQUENCY})
                recording.stop(wait=True)

            self.assertEqual(recording.saved_path(), previous)
            self.assertEqual(recording.snapshot()["status"], "error")
            self.assertIn("invalid metadata", recording.snapshot()["error"])
            self.assertEqual(list(directory.iterdir()), [previous])

    def test_recording_keeps_packets_beyond_recent_log_and_finishes_on_retune(self):
        with TemporaryDirectory() as folder:
            listening = Listening(orbit_capture_dir=Path(folder))
            focus = (FREQUENCY - 160_000, FREQUENCY + 160_000)
            listening.set_capture(IQCapture(FREQUENCY, 4_000_000, focus, focus))
            lower, tune, upper = (validate_tune({"frequency_hz": frequency, "mode": "vhf_qpsk"}, *focus)
                                  for frequency in (FREQUENCY - 125_000, FREQUENCY, FREQUENCY + 125_000))
            state = listening.configure(tune, focus, additional_channels=(lower, upper))
            revision, epoch = state["revision"], state["audio_epoch"]

            def publish(*frames):
                listening.publish(revision, epoch, b"", -30, False, vhf_qpsk=frames)

            publish(CONTROL)
            listening.start_orbit_capture(revision)
            publish(*([CONTROL] * 120))
            publish({**ALTERNATE, "frequency_hz": FREQUENCY + 125_000},
                    {**CONTROL, **ALTERNATE, "orbit_mac": {"frame_type": 4}, "modulation": "64-QAM",
                     "frequency_hz": FREQUENCY + 125_000},
                    {"mac_crc_verified": False})
            state = listening.snapshot()
            self.assertEqual(state["orbit_activity"], [
                {"frequency_hz": FREQUENCY - 125_000, "verified": 0, "data": 0, "qam64": 0, "undecoded": 0},
                {"frequency_hz": FREQUENCY, "verified": 121, "data": 0, "qam64": 0, "undecoded": 0},
                {"frequency_hz": FREQUENCY + 125_000, "verified": 1, "data": 1, "qam64": 1, "undecoded": 1},
            ])
            publish({**CONTROL, **ALTERNATE, "orbit_mac": {"frame_type": 4}, "modulation": "64-QAM",
                     "frequency_hz": FREQUENCY + 125_000, "qam64_reference_sync_sample": 12345})
            self.assertEqual(listening.snapshot()["orbit_activity"][-1],
                             {"frequency_hz": FREQUENCY + 125_000, "verified": 2, "data": 2, "qam64": 2,
                              "undecoded": 0})
            self.assertEqual(len(listening.vhf_qpsk_log()["messages"]), 100)
            listening.configure(None, focus)
            publish(CONTROL)
            listening.orbit_recording.stop(wait=True)
            self.assertEqual(listening.snapshot()["orbit_activity"], [])
            path = listening.orbit_recording.saved_path()
            self.assertIsNotNone(path)
            self.assertEqual(listening.snapshot()["orbit_capture"], {
                "status": "saved", "records": 123, "filename": path.name, "error": None,
                "channels": [{"frequency_hz": FREQUENCY - 125_000, "records": 0},
                             {"frequency_hz": FREQUENCY, "records": 120},
                             {"frequency_hz": FREQUENCY + 125_000, "records": 3}],
            })
            blocks = list(read_blocks(path.read_bytes()))
            self.assertIn(b"Orbit LN capture frequencies (Hz): 154782300, 154907300, 155032300", blocks[0][1])
            packets = [block for kind, block in blocks if kind == 6]
            self.assertEqual(len(packets), 124)
            self.assertIn(b"Orbit record 2,", packets[0])
            self.assertIn(b"Orbit record 125,", packets[-1])
            self.assertEqual(Listening(orbit_capture_dir=Path(folder)).orbit_recording.saved_path(), path)

    def test_http_recording_controls_download_and_load_the_dissector(self):
        with TemporaryDirectory() as folder:
            listening = Listening(orbit_capture_dir=Path(folder))
            focus = (FREQUENCY - 160_000, FREQUENCY + 160_000)
            listening.set_capture(IQCapture(FREQUENCY, 4_000_000, focus, focus))

            class Handler(DashboardHandler):
                receiver_state = SimpleNamespace(listening=listening)

            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=4)

                def command(action, revision=None, **fields):
                    connection.request("POST", "/api/listen/orbit-capture",
                                       json.dumps({"action": action, "revision": revision, **fields}),
                                       {"Content-Type": "application/json"})
                    reply = connection.getresponse()
                    return reply.status, json.loads(reply.read())

                try:
                    self.assertEqual(command("start", 0)[0], 409)
                    tune = validate_tune({"frequency_hz": FREQUENCY, "mode": "vhf_qpsk"}, *focus)
                    state = listening.configure(tune, focus)
                    revision, epoch = state["revision"], state["audio_epoch"]
                    self.assertEqual(command("start", revision - 1)[0], 409)
                    extra = validate_tune({"frequency_hz": FREQUENCY + 125_000, "mode": "vhf_qpsk"}, *focus)
                    updated = listening.configure_extra(None, extra, focus)
                    self.assertEqual(updated["revision"], revision)
                    self.assertEqual(command("start", revision, orbit_generation=state["orbit_generation"])[0], 409)
                    status, response = command("start", revision, orbit_generation=updated["orbit_generation"])
                    self.assertEqual((status, response["orbit_capture"]["status"]), (200, "recording"))
                    self.assertEqual(command("start", revision)[0], 409)
                    listening.publish(revision, epoch, b"", -30, False, vhf_qpsk=[CONTROL])
                    self.assertEqual(command("stop")[0], 200)
                    listening.orbit_recording.stop(wait=True)
                    path = listening.orbit_recording.saved_path()

                    connection.request("GET", "/api/listen/orbit-capture.pcapng")
                    reply = connection.getresponse()
                    self.assertEqual(reply.status, 200)
                    self.assertEqual(reply.getheader("Content-Length"), str(path.stat().st_size))
                    self.assertEqual(reply.getheader("Content-Disposition"), f'attachment; filename="{path.name}"')
                    self.assertEqual(reply.read(), path.read_bytes())

                    connection.request("GET", "/api/listen/orbit-ln.lua")
                    reply = connection.getresponse()
                    self.assertEqual(reply.status, 200)
                    self.assertIn(b'Proto("orbit_ln"', reply.read())
                    with (patch("src.spectrum.backend.dashboard_http.shutil.which", return_value="/usr/bin/wireshark"),
                          patch.dict("os.environ", {"DISPLAY": ":0"}),
                          patch("src.spectrum.backend.dashboard_http.subprocess.Popen") as launch):
                        self.assertEqual(command("open")[0], 200)
                        argv = launch.call_args.args[0]
                        self.assertEqual(argv[:3], ["/usr/bin/wireshark", "-n", "-X"])
                        self.assertTrue(argv[3].endswith("/scripts/orbit-ln.lua"))
                        self.assertEqual(argv[4:], ["-r", str(path)])
                finally:
                    listening.orbit_recording.stop(wait=True)
                    connection.close()
                    server.shutdown()
                    worker.join()

    def test_cross_band_matches_require_same_link_and_clock_segment(self):
        base = datetime(2026, 11, 30, tzinfo=timezone.utc)
        lower, upper = 143_782_300, 154_782_300

        def packet(number, tick, rf, raw, interrupted=False):
            clock = base + timedelta(seconds=interrupted)
            body = bytes.fromhex(raw)
            return frame_blocks({
                **CONTROL, "id": number, "frequency_hz": rf, "sync_sample": tick, "sample_clock_start": clock.isoformat(),
                "received_at": (clock + timedelta(seconds=tick / 240_000)).isoformat(),
                "host_payload_hex": (bytes([orbit_crc8(body)]) + body).hex(),
            })

        with TemporaryDirectory() as folder:
            path = Path(folder) / "two-segments.pcapng"
            path.write_bytes(capture_header() + b"".join([
                packet(1, 2000, lower, "021234"), packet(2, 5600, upper, "011234"),
                packet(3, 6000, upper, "011234"), packet(4, 9600, lower, "041234FFFE"),
                packet(5, 5600, upper - 125_000, "011234", interrupted=True),
                packet(6, 5600, upper - 125_000, "013456"),
            ]))
            timing = extract_timing(read_capture(path))
            duplicate = Path(folder) / "overlap.pcapng"
            duplicate.write_bytes(capture_header() + packet(2, 5600, upper, "011234"))
            self.assertEqual(extract_timing(read_captures([path, duplicate])), timing)
        self.assertEqual(measure_pair(timing, lower, upper), [("1234", 3600, True)])
        self.assertEqual(measure_pair(timing, lower, upper - 125_000), [])

    def test_timing_walks_back_to_unused_requests_and_uses_only_post_grant_data(self):
        lower, upper = 143_782_300, 154_782_300
        request = lower, "clock", "1234"
        grant = upper, "clock", "1234"
        ticks = 240  # samples per millisecond
        timing = ({request: [0, 8 * ticks]}, {grant: [18 * ticks, 20 * ticks]},
                  {request: [4 * ticks, 21 * ticks, 22 * ticks]})
        self.assertEqual(measure_pair(timing, lower, upper), [("1234", 10 * ticks, True), ("1234", 20 * ticks, True)])
        timing[2][request].pop()
        self.assertEqual(measure_pair(timing, lower, upper), [("1234", 10 * ticks, True), ("1234", 20 * ticks, False)])
        timing[1][grant] = [18 * ticks, 41 * ticks]
        self.assertEqual(measure_pair(timing, lower, upper), [("1234", 10 * ticks, True)])

    def test_capture_preserves_radio_bytes_and_associated_ethernet(self):
        ethernet = bytes.fromhex("00C06900D15C00063D0000020020") + bytes(32)
        body = bytes.fromhex("04FFFE1234000000") + ethernet
        packet = bytes([orbit_crc8(body)]) + body
        frame = {
            **CONTROL, "id": 42, "received_at": "1970-01-01T00:00:10.432+00:00", "frequency_hz": FREQUENCY,
            "host_payload_hex": packet.hex(), "orbit_ethernet": decode_ethernet(packet),
        }
        blocks = list(read_blocks(capture_header() + frame_blocks(frame)))
        self.assertEqual([kind for kind, _ in blocks], [0x0A0D0D0A, 1, 1, 1, 6, 6])
        self.assertEqual([struct.unpack_from("<H", blocks[i][1])[0] for i in (1, 2, 3)], [147, 1, 148])
        for interface, data in enumerate((packet, ethernet)):
            payload = blocks[interface + 4][1]
            self.assertEqual(struct.unpack_from("<5I", payload), (interface, 0, 10_432_000, len(data), len(data)))
            self.assertEqual(payload[20:20 + len(data)], data)
            self.assertIn(b"Orbit record 42, RF 154907300 Hz", payload)
        self.assertEqual(frame_blocks({**frame, "mac_crc_verified": False}), b"")

    def test_capture_records_alternate_sync_on_the_phy_interface(self):
        frame = {**ALTERNATE, "id": 9, "received_at": "1970-01-01T00:00:10.432+00:00", "frequency_hz": FREQUENCY}
        [(kind, payload)] = read_blocks(frame_blocks(frame))
        self.assertEqual(kind, 6)
        self.assertEqual(struct.unpack_from("<5I", payload), (2, 0, 10_432_000, 15, 15))
        self.assertEqual(struct.unpack_from("<BQHHH", payload, 20), (1, FREQUENCY, 2538, 12, 967))
        self.assertIn(b"alternate sync, undecoded MAC body", payload)
        samples = [[0.25, -0.5]] * 176
        [(kind, payload)] = read_blocks(frame_blocks({**frame, "data_symbol_samples": samples}))
        size = 15 + len(samples) * 8
        self.assertEqual(kind, 6)
        self.assertEqual(struct.unpack_from("<5I", payload), (2, 0, 10_432_000, size, size))
        self.assertEqual(struct.unpack_from("<BQHHH", payload, 20), (2, FREQUENCY, 2538, 12, 967))
        self.assertEqual(list(struct.iter_unpack("<ff", payload[35:20 + size])),
                         [tuple(sample) for sample in samples])
        [(kind, payload)] = read_blocks(frame_blocks({
            **frame, "pilot_pairs": 11, "unverified_pilot_pair": 4, "end_marker_verified": True,
            "data_symbol_samples": samples,
            "constellation_fit": {"modulation": "64-QAM", "rms_symbol_error_pct": 6.7,
                                  "grid_points": 61, "trailing_equal_symbols": 11},
        }))
        self.assertEqual(kind, 6)
        self.assertEqual(struct.unpack_from("<5I", payload), (2, 0, 10_432_000, size + 2, size + 2))
        self.assertEqual(struct.unpack_from("<BQHHHH", payload, 20), (3, FREQUENCY, 2538, 11, 967, 0x8004))
        self.assertEqual(list(struct.iter_unpack("<ff", payload[37:22 + size])),
                         [tuple(sample) for sample in samples])
        self.assertIn(b"64-QAM fit, 6.7% RMS symbol error, 61 grid points, 11 equal final symbols", payload)

        radio = bytes.fromhex("1C21E4FFFE21E40520000000108B") + bytes(15)
        packet = bytes([orbit_crc8(radio)]) + radio
        packets = list(read_blocks(frame_blocks({
            **frame, "mac_crc_verified": True, "modulation": "64-QAM", "host_payload_hex": packet.hex(),
            "data_symbol_samples": samples, "end_marker_verified": True,
        })))
        self.assertEqual([struct.unpack_from("<3I", data) for _, data in packets],
                         [(0, 0, 10_432_000), (2, 0, 10_432_000)])
        self.assertEqual(packets[0][1][20:20 + len(packet)], packet)
        self.assertIn(b"alternate sync, 64-QAM, MAC CRC verified", packets[1][1])

        [(kind, payload)] = read_blocks(frame_blocks({
            **frame, "mac_crc_verified": True, "modulation": "64-QAM", "host_payload_hex": packet.hex(),
            "qam64_reference_sync_sample": 12345, "data_symbol_samples": samples,
        }))
        self.assertEqual(kind, 6)
        self.assertEqual(struct.unpack_from("<3I", payload), (0, 0, 10_432_000))
        self.assertEqual(payload[20:20 + len(packet)], packet)
        self.assertIn(b"waveform matched later ordinary MAC at sync sample 12345", payload)

    def test_aggregate_exports_verified_ethernet_at_the_radio_timestamp(self):
        # conn_info with software version, signed RSSI, a clear alarm and two zero-valued counters.
        device = bytes.fromhex("1205392E312E35181D200028ACFFFFFFFFFFFFFFFF0130004004")
        management = (bytes.fromhex("0B090000") + b"test-net".ljust(32, b"\x00")
                      + bytes.fromhex("FFFE") + bytes(14) + len(device).to_bytes(2, "little") + device)
        header = bytes.fromhex("00C06900D15C00063D000002")

        def radio_packet(payload):
            ethernet = header + len(payload).to_bytes(2, "big") + payload
            protected = bytes.fromhex("123404200000000001") + bytes(8)
            plain = bytes(3) + ethernet
            body = (bytes.fromhex("041234FFFE000002010400") + len(protected).to_bytes(2, "little")
                    + len(plain).to_bytes(2, "little") + protected + plain)
            return bytes([orbit_crc8(body)]) + body, ethernet

        packet, ethernet = radio_packet(management)
        mac = decode_orbit_mac(packet)
        first, second = mac["aggregate_children"]
        self.assertEqual(first["payload_protection"], "AES-CCM")
        self.assertNotIn("ethernet", first)
        network = second["ethernet"]
        self.assertEqual(network["network_message"], "Remote device information")
        self.assertEqual(network["network_device_information_bytes"], len(device))
        self.assertEqual(network["network_device_information"], {
            "software_version": "9.1.5", "temperature": 29, "alarm_active": False,
            "rssi": -84, "link_quality": 0, "modulation_code": 4,
        })
        self.assertNotIn("network_ipv4_entries", network)

        frame = {**CONTROL, "id": 1, "frequency_hz": FREQUENCY, "received_at": "1970-01-01T00:00:01+00:00",
                 "host_payload_hex": packet.hex(), "orbit_mac": mac}
        radio, child = [body for kind, body in read_blocks(frame_blocks(frame)) if kind == 6]
        self.assertEqual(struct.unpack_from("<5I", child), (1, 0, 1_000_000, len(ethernet), len(ethernet)))
        self.assertEqual(child[4:12], radio[4:12])
        self.assertEqual(child[20:20 + len(ethernet)], ethernet)
        self.assertIn(b"aggregate child 2", child)

        truncated, _ = radio_packet(management[:-1])
        fields = decode_orbit_mac(truncated)["aggregate_children"][1]["ethernet"]
        self.assertNotIn("network_device_information_bytes", fields)
        malformed, _ = radio_packet(management[:-1] + b"\x84")
        fields = decode_orbit_mac(malformed)["aggregate_children"][1]["ethernet"]
        self.assertNotIn("network_device_information", fields)

    def test_http_capture_downloads_recent_packets_and_streams_new_packets_until_stop(self):
        listening = Listening()
        focus = (FREQUENCY - 11_160_000, FREQUENCY + 160_000)
        listening.set_capture(IQCapture(FREQUENCY - 5_500_000, 32_000_000, focus, focus))

        class Handler(DashboardHandler):
            receiver_state = SimpleNamespace(listening=listening)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                for live in (False, True):
                    path = "/api/listen/vhf-qpsk.pcapng" + ("?live=1" if live else "")
                    with self.subTest(live=live):
                        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
                        try:
                            tune = validate_tune({"frequency_hz": FREQUENCY, "mode": "vhf_qpsk"}, *focus)
                            extras = [validate_tune({"frequency_hz": FREQUENCY + offset, "mode": "vhf_qpsk"}, *focus)
                                      for offset in (-11_125_000, 125_000)] if live else []
                            state = listening.configure(tune, focus, additional_channels=extras)
                            revision, epoch = state["revision"], state["audio_epoch"]
                            if not live:
                                listening.publish(revision, epoch, b"", -30, False, vhf_qpsk=[CONTROL, ALTERNATE])
                            connection.request("GET", path)
                            response = connection.getresponse()
                            self.assertEqual(response.status, 200)
                            if live:
                                common_clock = {"sample_clock_start": "1970-01-01T00:00:10+00:00"}
                                listening.publish(revision, epoch, b"", -30, False, vhf_qpsk=[
                                    {**CONTROL, **common_clock, "frequency_hz": FREQUENCY - 11_125_000,
                                     "received_at": "1970-01-01T00:00:10.432000+00:00", "sync_sample": 103_680},
                                    {**ALTERNATE, **common_clock, "frequency_hz": FREQUENCY + 125_000,
                                     "received_at": "1970-01-01T00:00:10.432125+00:00", "sync_sample": 103_710},
                                ])
                                listening.configure(None, focus)
                                self.assertEqual(response.getheader("Connection"), "close")
                                record_id = 3
                            else:
                                self.assertIn("orbit-vhf.pcapng", response.getheader("Content-Disposition"))
                                record_id = 1
                            blocks = list(read_blocks(response.read()))
                            self.assertEqual([kind for kind, _ in blocks], [0x0A0D0D0A, 1, 1, 1, 6, 6])
                            self.assertEqual([struct.unpack_from("<I", data)[0] for _, data in blocks[-2:]], [0, 2])
                            self.assertIn(f"Orbit record {record_id},".encode(), blocks[-2][1])
                            self.assertIn(f"Orbit record {record_id + 1},".encode(), blocks[-1][1])
                            if live:
                                first, second = [struct.unpack_from("<II", data, 4) for _, data in blocks[-2:]]
                                self.assertEqual(first, (0, 10_432_000))
                                self.assertEqual(second, (0, 10_432_125))
                                self.assertIn(b"RF 143782300 Hz", blocks[-2][1])
                                self.assertIn(b"RF 155032300 Hz", blocks[-1][1])
                                for _, packet in blocks[-2:]:
                                    self.assertIn(b"clock start 1970-01-01T00:00:10+00:00", packet)
                        finally:
                            connection.close()
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
                try:
                    connection.request("GET", "/api/listen/vhf-qpsk.pcapng?live=1")
                    self.assertEqual(connection.getresponse().status, 409)
                finally:
                    connection.close()
            finally:
                server.shutdown()
                server_thread.join()
