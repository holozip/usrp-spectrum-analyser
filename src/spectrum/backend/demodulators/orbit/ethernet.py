"""Recover Orbit Ethernet payloads and decode network management fields."""
import ctypes
from ctypes.util import find_library
from functools import lru_cache
from ipaddress import IPv4Address


MDS_OUI = bytes.fromhex("00063D")
ORBIT_DISCOVERY_MAC = bytes.fromhex("00C06900D15C")


ORBIT_NETWORK_MESSAGES = {0: "Connection request", 1: "Connection response", 3: "IP information update", 4: "Associated device update",
                          5: "Device information update", 8: "Reauthorization request", 9: "Remote device information"}
ORBIT_AUTHENTICATION = {0: "None", 1: "PSK", 2: "EAP"}
ORBIT_PSK_MODE = {1: "Static", 2: "On-demand"}
DEVICE_INFO_TEXT_FIELDS = {1: "device_name", 2: "software_version"}
DEVICE_INFO_NUMERIC_FIELDS = {3: "temperature", 4: "alarm_active", 5: "rssi", 6: "link_quality",
                              7: "snr", 8: "modulation_code"}
MAX_ETHERNET_BYTES = 2048


@lru_cache(maxsize=1)
def lzo_decoder():
    library_name = find_library("lzo2")
    if library_name is None:
        return None
    try:
        decoder = ctypes.CDLL(library_name).lzo1x_decompress_safe
    except (OSError, AttributeError):
        return None
    decoder.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p)
    decoder.restype = ctypes.c_int
    return decoder


def decompress_ethernet(data):
    decoder = lzo_decoder()
    if decoder is None:
        return None
    output = ctypes.create_string_buffer(MAX_ETHERNET_BYTES)
    size = ctypes.c_size_t(len(output))
    if decoder(data, len(data), output, ctypes.byref(size), None) != 0:
        return None
    return output.raw[:size.value]


def recover_wrapped_ethernet(data):
    if len(data) < 4 or data[2] not in (0, 0x25):
        return None
    return decompress_ethernet(data[3:]) if data[2] == 0x25 else data[3:]


def recover_ethernet(packet):
    return recover_wrapped_ethernet(packet[6:])


def protobuf_varint(data, start):
    value = 0
    for index, byte in enumerate(data[start:start + 10]):
        if index == 9 and byte > 1:
            break
        value |= (byte & 0x7F) << (7 * index)
        if byte < 0x80:
            return value, start + index + 1
    raise ValueError("Invalid Protobuf varint")


def decode_device_information(data):
    """Read the optional fields in the vendor's conn_table.conn_info message."""
    result = {}
    offset = 0
    try:
        while offset < len(data):
            tag, offset = protobuf_varint(data, offset)
            if not 8 <= tag <= 0xFFFFFFFF:
                return {}
            field, wire = divmod(tag, 8)
            if wire == 0:
                value, offset = protobuf_varint(data, offset)
                if field in DEVICE_INFO_NUMERIC_FIELDS:
                    if field == 4:
                        value = bool(value)
                    else:
                        value &= 0xFFFFFFFF
                        if field in (3, 5) and value & 0x80000000:
                            value -= 0x100000000
                    result[DEVICE_INFO_NUMERIC_FIELDS[field]] = value
            elif wire in (1, 2, 5):
                size, start = protobuf_varint(data, offset) if wire == 2 else (8 if wire == 1 else 4, offset)
                offset = start + size
                if offset > len(data):
                    return {}
                if wire == 2 and field in DEVICE_INFO_TEXT_FIELDS:
                    result[DEVICE_INFO_TEXT_FIELDS[field]] = data[start:offset].decode("utf-8")
            else:
                return {}
    except ValueError:
        return {}
    return result


def decode_management(data, link_address):
    if (len(data) < 52 or data[:6] != ORBIT_DISCOVERY_MAC
            or (data[14] != 12 and (data[14] != 11 or data[15] not in (0, 9))) or data[16:18] != b"\x00\x00"
            or data[50:52] != link_address):
        return {}
    name, zero, padding = data[18:50].partition(b"\x00")
    if not zero or not name or any(byte < 32 or byte >= 127 for byte in name) or any(padding):
        return {}
    result = {
        "network_version": data[14],
        "network_name": name.decode("ascii"),
        "network_message_type_hex": f"{data[15]:02X}",
    }
    if data[15] in ORBIT_NETWORK_MESSAGES:
        result["network_message"] = ORBIT_NETWORK_MESSAGES[data[15]]
    if len(data) >= 66:
        result["network_primary_ipv4"] = str(IPv4Address(int.from_bytes(data[54:58], "little")))
        security = int.from_bytes(data[58:62], "little")
        result["network_security_capabilities_hex"] = f"{security:08X}"
        auth = ORBIT_AUTHENTICATION.get(security & 0xFF)
        psk = ORBIT_PSK_MODE.get((security >> 8) & 3)
        if auth is not None:
            result["network_authentication"] = auth
        if auth == "PSK" and psk is not None:
            result["network_psk_mode"] = psk
        result["network_rohc_contexts"] = data[62]
    if data[15] == 9:
        # A little-endian length replaces the IPv4 list count for this subtype.
        size = int.from_bytes(data[66:68], "little")
        if size and 68 + size <= len(data):
            result["network_device_information_bytes"] = size
            device = decode_device_information(data[68:68 + size])
            if device:
                result["network_device_information"] = device
        return result
    if len(data) >= 67:
        count = data[66]
        end = 67 + 8 * count
        if count <= 8 and end <= len(data):
            entries = (data[start:start + 8] for start in range(67, end, 8))
            result["network_ipv4_entries"] = [
                {"vlan_id": int.from_bytes(entry[:2], "little"),
                 "address": str(IPv4Address(int.from_bytes(entry[4:8], "little")))}
                for entry in entries
            ]
            if data[15] == 3 and data[end:end + 3] == b"\x01\x0c\x00" and end + 15 <= len(data):
                result["network_time_reference"] = {
                    "unix_seconds": str(int.from_bytes(data[end + 3:end + 11], "little", signed=True)),
                    "utc_offset_seconds": int.from_bytes(data[end + 11:end + 15], "little", signed=True),
                }
    return result


def decode_eapol_key(data):
    if len(data) < 4 or data[0] not in (1, 2, 3) or data[1] != 3:
        return None
    body = data[4:]
    if int.from_bytes(data[2:4], "big") != len(body):
        return None
    result = {"version": data[0], "body_bytes": len(body)}
    if len(body) < 3 or body[0] != 2:
        return result
    flags = int.from_bytes(body[1:3], "big")
    result.update({
        "descriptor_version": flags & 7,
        "key_information_hex": f"{flags:04X}",
        "key_ack": bool(flags & 0x0080),
        "key_mic": bool(flags & 0x0100),
        "key_data_encrypted": bool(flags & 0x1000),
    })
    message = {0x008A: 1, 0x010A: 2, 0x13CA: 3}.get(flags)
    if message is not None:
        result["pairwise_message"] = message
    if len(body) >= 5:
        result["key_length_bytes"] = int.from_bytes(body[3:5], "big")
    if len(body) >= 13:
        result["replay_counter"] = str(int.from_bytes(body[5:13], "big"))
    if result["descriptor_version"] in (1, 2, 3) and len(body) >= 95:
        result["mic_populated"] = any(body[77:93])
        key_data = body[95:]
        if int.from_bytes(body[93:95], "big") == len(key_data):
            result["key_data_bytes"] = len(key_data)
            if not result["key_data_encrypted"] and len(key_data) == 22 and key_data.startswith(b"\xdd\x14\x00\x0f\xac\x04"):
                result["key_data_element"] = "PMKID"
            # Orbit writes a MIC in message 4 while leaving the Key MIC flag clear.
            if (flags == 0x028A and not key_data and not any(body[3:5]) and not any(body[13:45])
                    and result["mic_populated"]):
                result["pairwise_message"] = 4
    return result


def decode_wrapped_ethernet(wrapper, link_address):
    data = recover_wrapped_ethernet(wrapper)
    if not data or len(data) < 14 or data[6:9] != MDS_OUI:
        return None
    ethertype = int.from_bytes(data[12:14], "big")
    result = {
        "compression": "LZO" if wrapper[2] == 0x25 else "None",
        "frame_bytes": len(data),
        "destination_mac": data[:6].hex(":").upper(),
        "source_mac": data[6:12].hex(":").upper(),
    }
    if ethertype <= 1500 and ethertype == len(data) - 14:
        result["format"] = "IEEE 802.3"
        result.update(decode_management(data, link_address))
    elif ethertype >= 1536:
        result["format"] = "Ethernet II"
        result["ethertype_hex"] = f"{ethertype:04X}"
        if ethertype == 0x888E:
            key = decode_eapol_key(data[14:])
            if key is not None:
                result["eapol_key"] = key
    else:
        return None
    return result


def decode_ethernet(packet):
    return decode_wrapped_ethernet(packet[6:], packet[4:6])
