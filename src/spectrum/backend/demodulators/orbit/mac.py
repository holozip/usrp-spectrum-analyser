"""Orbit MAC framing, aggregate packets and observed duplex frequencies."""
from .ethernet import decode_wrapped_ethernet


ORBIT_ACCESS_POINT = b"\xff\xfe"
ORBIT_DUPLEX_OFFSET_HZ = 11_000_000
# The local shared-clock captures matched addressed requests and grants on these pairs.
ORBIT_DOWNLINKS_HZ = (154_657_300, 154_782_300, 154_907_300)


def orbit_peer(frequency_hz, filter_hz):
    """Find a verified local duplex pair whose nominal carrier is in this filter."""
    for downlink in ORBIT_DOWNLINKS_HZ:
        uplink = downlink - ORBIT_DUPLEX_OFFSET_HZ
        if 2 * abs(frequency_hz - downlink) <= filter_hz:
            carrier, peer, role, peer_role = downlink, uplink, "downlink", "uplink"
        elif 2 * abs(frequency_hz - uplink) <= filter_hz:
            carrier, peer, role, peer_role = uplink, downlink, "uplink", "downlink"
        else:
            continue
        return {"carrier_frequency_hz": carrier, "peer_frequency_hz": peer, "role": role,
                "peer_role": peer_role, "evidence": "observed_exchange"}
    return None


def orbit_mac_role(mac):
    if mac.get("direction") == "AP origin" or mac.get("kind") in ("Access-point poll/status", "Addressed grant/control"):
        return "downlink"
    if mac.get("direction") == "Remote to AP" or mac.get("kind") == "Remote transmit request":
        return "uplink"
    return None


def orbit_crc8(data):
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8C if crc & 1 else 0)
    return crc


def decode_data_wrapper(data, radio_source):
    if len(data) < 3:
        return {}
    result = {"wrapper_type_hex": f"{data[2]:02X}"}
    if (len(data) >= 9 and data[:2] in (ORBIT_ACCESS_POINT, radio_source)
            and data[2] in (4, 5, 0x45) and data[3] in (0x20, 0x80)):
        result["payload_protection"] = "AES-CCM"
        if data[2] & 1:
            result["payload_compression"] = "LZO"
        result["wrapper_counter"] = int.from_bytes(data[4:9], "big")
        if len(data) >= 17:
            result["ciphertext_bytes"] = len(data) - 17
            result["authentication_tag_bytes"] = 8
    return result


def aggregate_payloads(data):
    # The observed clear container has options 02 01 and a count in bits 1–6 of the next byte.
    if len(data) < 8 or data[2:4] != b"\x02\x01" or data[4] & 0x81 or data[5]:
        return None
    count = data[4] >> 1
    end = 6 + count * 2
    if not count or end > len(data):
        return None
    lengths = [int.from_bytes(data[i:i + 2], "little") for i in range(6, end, 2)]
    if min(lengths) < 3 or end + sum(lengths) != len(data):
        return None
    payloads = []
    for length in lengths:
        payloads.append(data[end:end + length])
        end += length
    return payloads


def decode_aggregate(data, radio_source, link_address):
    payloads = aggregate_payloads(data)
    if payloads is None:
        return None
    entries = []
    for payload in payloads:
        entry = {"size_bytes": len(payload), **decode_data_wrapper(payload, radio_source)}
        ethernet = decode_wrapped_ethernet(payload, link_address)
        if ethernet is not None:
            entry["ethernet"] = ethernet
        entries.append(entry)
    return entries


def decode_orbit_mac(packet):
    if len(packet) < 2 or orbit_crc8(packet[1:]) != packet[0]:
        return None
    control = packet[1]
    frame_type = control & 7
    result = {"frame_type": frame_type, "control_hex": f"{control:02X}"}
    if frame_type == 0 and len(packet) == 2:
        result["kind"] = "Access-point poll/status"
        result["pending_transaction"] = bool(control & 8)
        result["special_cycle"] = bool(control & 16)
        result["poll_cycle_bit"] = bool(control & 0x40)
    elif frame_type in (1, 2, 3) and len(packet) == 4:
        result["kind"] = {1: "Addressed grant/control", 2: "Remote transmit request",
                          3: "Addressed poll/control"}[frame_type]
        result["link_address_hex"] = packet[2:4].hex().upper()
    elif frame_type == 4 and len(packet) >= 6:
        result["kind"] = "Data"
        result["sequence"] = (control >> 3) & 7
        result["retry"] = bool(control & 0x40)
        source, next_hop = packet[2:4], packet[4:6]
        result["source_hex"] = source.hex().upper()
        result["next_hop_hex"] = next_hop.hex().upper()
        if source == ORBIT_ACCESS_POINT:
            result["direction"] = "AP origin"
        elif next_hop == ORBIT_ACCESS_POINT and source not in (b"\x00\x00", b"\xff\xff"):
            result["direction"] = "Remote to AP"
        result.update(decode_data_wrapper(packet[6:], source))
        if result.get("wrapper_type_hex") == "02":
            children = decode_aggregate(packet[6:], source, next_hop)
            if children is not None:
                result["aggregate_children"] = children
    return result
