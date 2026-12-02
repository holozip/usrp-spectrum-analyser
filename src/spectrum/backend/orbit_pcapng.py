"""Packet capture encoding for Orbit MAC packets and alternate-sync observations."""
from datetime import datetime, timezone
import struct

from .demodulators.orbit.ethernet import recover_ethernet, recover_wrapped_ethernet
from .demodulators.orbit.mac import aggregate_payloads


CONTENT_TYPE = "application/x-pcapng"
FILENAME = "orbit-vhf.pcapng"
LINKTYPE_ETHERNET = 1
LINKTYPE_USER0 = 147
LINKTYPE_USER1 = 148
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _padded(data):
    return data + bytes(-len(data) % 4)


def _block(kind, body):
    length = len(body) + 12
    return struct.pack("<II", kind, length) + body + struct.pack("<I", length)


def _option(kind, data):
    return struct.pack("<HH", kind, len(data)) + _padded(data)


def _interface(link_type, name, description):
    options = _option(2, name.encode()) + _option(3, description.encode()) + _option(0, b"")
    return _block(1, struct.pack("<HHI", link_type, 0, 65535) + options)


def capture_header(frequencies=()):
    metadata = struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)
    if frequencies:
        values = ", ".join(str(frequency) for frequency in frequencies)
        comment = f"Orbit LN capture frequencies (Hz): {values}".encode()
        if len(comment) <= 65535:
            metadata += _option(1, comment) + _option(0, b"")
    section = _block(0x0A0D0D0A, metadata)
    return (section + _interface(LINKTYPE_USER0, "GE MDS Orbit LN", "CRC-verified radio MAC packets")
            + _interface(LINKTYPE_ETHERNET, "Recovered Orbit Ethernet", "Ethernet recovered from the associated radio packet")
            + _interface(LINKTYPE_USER1, "Orbit alternate sync", "PHY observations without decoded packet bytes"))


def _timestamp(value):
    # IDBs use pcapng's default resolution of one microsecond.
    elapsed = value - EPOCH
    microseconds = (elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
    return microseconds >> 32, microseconds & 0xFFFFFFFF


def _packet(interface, timestamp, data, comment):
    header = struct.pack("<IIIII", interface, *timestamp, len(data), len(data))
    return _block(6, header + _padded(data) + _option(1, comment.encode()) + _option(0, b""))


def frame_blocks(frame):
    alternate = frame.get("phy_variant") == "alternate_sync"
    verified = frame.get("mac_crc_verified")
    if not (alternate or verified):
        return b""
    timestamp = _timestamp(datetime.fromisoformat(frame["received_at"]))
    comment = f'Orbit record {frame["id"]}, RF {frame["frequency_hz"]} Hz'
    reference_sync = frame.get("qam64_reference_sync_sample")
    if alternate:
        samples = frame.get("data_symbol_samples")
        evidence = frame.get("unverified_pilot_pair", 0)
        if frame.get("end_marker_verified"):
            evidence |= 0x8000
        version = 1
        if samples:
            version = 3 if evidence else 2
        data = struct.pack("<BQHHH", version, frame["frequency_hz"], round(frame["duration_ms"] * 100),
                           frame["pilot_pairs"], round(frame["sync_correlation"] * 1000))
        if version == 3:
            data += struct.pack("<H", evidence)
        if samples:
            data += b"".join(struct.pack("<ff", i, q) for i, q in samples)
        comment += ", alternate sync"
        if verified:
            comment += f', {frame["modulation"]}, MAC CRC verified'
            if block := frame.get("body_recovered_block"):
                comment += f", alternate trellis path in body block {block}"
            if reference_sync is not None:
                comment += f", waveform matched later ordinary MAC at sync sample {reference_sync}"
        else:
            comment += ", undecoded MAC body"
        if fit := frame.get("constellation_fit"):
            comment += (f', {fit["modulation"]} fit, {fit["rms_symbol_error_pct"]:.1f}% RMS symbol error, '
                        f'{fit["grid_points"]} grid points, {fit["trailing_equal_symbols"]} equal final symbols')
    else:
        data = bytes.fromhex(frame["host_payload_hex"])
        comment += f', {frame["symbol_count"]} symbols, marker {frame["marker_hex"]}'
        if frame.get("header_corrected_symbols"):
            comment += ", one header symbol corrected"
    if "previous_frame_interval_ms" in frame:
        comment += f', previous burst {frame["previous_frame_interval_ms"]:.2f} ms earlier'
    if "sample_clock_start" in frame:
        comment += f', sync sample {frame["sync_sample"]} at 240 kS/s, clock start {frame["sample_clock_start"]}'
    if peer := frame.get("orbit_peer"):
        comment += f', observed {peer["peer_role"]} {peer["peer_frequency_hz"]} Hz'
    observation = b""
    if alternate:
        if reference_sync is None:
            observation = _packet(2, timestamp, data, comment)
        if not verified:
            return observation
        data = bytes.fromhex(frame["host_payload_hex"])
    blocks = _packet(0, timestamp, data, comment) + observation
    if frame.get("orbit_ethernet"):
        ethernet = recover_ethernet(data)
        if ethernet is not None:
            blocks += _packet(1, timestamp, ethernet, comment + " (recovered Ethernet)")
    children = (frame.get("orbit_mac") or {}).get("aggregate_children", ())
    if any(child.get("ethernet") for child in children):
        for index, (child, payload) in enumerate(zip(children, aggregate_payloads(data[6:]) or ()), 1):
            if child.get("ethernet"):
                ethernet = recover_wrapped_ethernet(payload)
                if ethernet is not None:
                    blocks += _packet(1, timestamp, ethernet, comment + f" (recovered Ethernet, aggregate child {index})")
    return blocks


def stream_heartbeat():
    # An interface statistics block keeps idle connections observable without adding packets.
    return _block(5, struct.pack("<III", 0, *_timestamp(datetime.now(timezone.utc))))
