"""Decode clear RAMSES payloads without a RAMSES gateway or transport."""

import logging
import math
import re
import sys
from datetime import UTC, date, datetime, time
from functools import cache
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_LOCAL_PYTHON = Path(__file__).resolve().parents[4] / "build/ramses/python"

MESSAGE_NAMES = {
    "0001": "RF parameter or status", "0002": "Outdoor sensor", "0004": "Zone name", "0005": "System zones",
    "0008": "Relay demand", "0009": "Relay failsafe",
    "000A": "Zone configuration", "000C": "Zone devices", "0016": "Signal test",
    "0100": "System language", "0404": "Schedule fragment", "0418": "Fault log entry",
    "1030": "Mixing valve parameters", "1060": "Battery status", "10A0": "Hot water parameters",
    "10E0": "Device information", "1100": "TPI parameters", "1260": "Hot water temperature",
    "1290": "Outdoor temperature", "1298": "CO₂ level", "12A0": "Indoor humidity", "12C0": "Temperature reading",
    "12F0": "Hot water flow rate", "2210": "Ventilation automatic mode",
    "1F09": "System synchronization", "1F41": "Hot water mode", "1FC8": "RF binding exchange",
    "1FC9": "RF binding", "2309": "Zone setpoint", "2349": "Zone operating mode",
    "2E04": "System operating mode", "30C9": "Zone temperature", "313F": "System date and time",
    "3150": "Heat demand", "31D9": "Ventilation fan status", "31DA": "Ventilation state", "3220": "OpenTherm message",
    "3B00": "Actuator synchronization", "3EF0": "Actuator state", "3EF1": "Actuator cycle",
}


@cache
def _reference():
    if _LOCAL_PYTHON.is_dir() and str(_LOCAL_PYTHON) not in sys.path:
        sys.path.insert(0, str(_LOCAL_PYTHON))
    try:
        from ramses_rf.parsers.decoder import decode_packet
        from ramses_rf.payloads import get_payload_class
        from ramses_rf.protocol.ramses import CODE_NAME_LOOKUP
        from ramses_tx.dtos import PacketDTO
    except ImportError as error:
        _LOGGER.debug("RAMSES-RF payload decoders unavailable: %s", error)
        return None
    return decode_packet, get_payload_class, CODE_NAME_LOOKUP, PacketDTO


def message_name(opcode, verb):
    if opcode == "3EF1" and verb in ("RQ", "RP"):
        return "Actuator cycle request" if verb == "RQ" else "Actuator cycle reply"
    if opcode in MESSAGE_NAMES:
        return MESSAGE_NAMES[opcode]
    reference = _reference()
    if reference is None:
        return "Unknown message"
    _, get_payload_class, names, _ = reference
    name = names.get(opcode)
    payload_type = get_payload_class(opcode)
    if name and not name.endswith(f"_{opcode.lower()}") and name not in ("rf_unknown", "rf_bind"):
        return name.replace("_", " ").capitalize()
    if payload_type and opcode.lower() not in payload_type.__name__.lower():
        class_name = payload_type.__name__.removesuffix("Payload")
        label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", class_name)
        return label.replace("Hvac", "HVAC").replace("Dhw", "Hot water")
    return "Known opcode" if name or payload_type else "Unknown message"


def _json_payload(value):
    if isinstance(value, dict):
        return {str(key): _json_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_payload(item) for item in value]
    if isinstance(value, bytes):
        return value.hex(" ").upper()
    if isinstance(value, (date, time, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)


def decode_clear_payload(opcode, verb, addresses, payload):
    """Return decoded fields and their origin while retaining the original bytes upstream."""
    fields = _decode_captured_layout(opcode, verb, payload)
    reference = _reference()
    if reference is None or not payload or opcode in ("0001", "1FC8"):
        return fields, "built-in" if fields else None
    decode_packet, get_payload_class, names, packet_dto = reference
    if opcode not in names and get_payload_class(opcode) is None:
        return fields, "built-in" if fields else None
    packet = packet_dto(datetime.now(UTC), "...", verb.rjust(2), "---",
                        *(address or "--:------" for address in addresses),
                        opcode, str(len(payload)), raw_payload=payload.hex().upper())
    try:
        decoded = _json_payload(decode_packet(packet))
    except Exception as error:
        # A reference parser can reject a new layout even when the RF checksum passes.
        _LOGGER.debug("RAMSES-RF could not decode %s %s: %s", verb, opcode, error)
        return fields, "built-in" if fields else None
    if isinstance(decoded, dict):
        # Legacy parsers sometimes return diagnostic dictionaries instead of raising.
        if "_parse_error" in decoded or "_unknown_code" in decoded:
            return fields, "built-in" if fields else None
        for key in ("_payload", "payload", "_raw_payload"):
            if decoded.get(key) == packet.raw_payload:
                del decoded[key]
        decoded.update(fields)
    return (decoded, "RAMSES-RF") if decoded else (fields, "built-in" if fields else None)


def _decode_captured_layout(opcode, verb, payload):
    """Keep fields verified on local captures available without the extra package."""
    if opcode == "0001" and len(payload) >= 5:
        # In paired Orcon traffic the request and reply repeat the first four bytes.
        if payload[0] == 0 and payload[1] in (0x20, 0x80, 0xA0) and payload[2] == 0:
            selector = {"parameter_family": f"{payload[1]:02X}", "entry_index": payload[3]}
            if verb == "RQ" and len(payload) == 5:
                return {**selector, "request_selector": f"{payload[4]:02X}"}
            if verb == "RP" and len(payload) in (6, 7, 8):
                return {**selector, "response_bytes": payload[4:].hex(" ").upper()}
        return {}
    if verb == "RQ":
        if opcode in ("0008", "3EF0", "3EF1") and len(payload) == 1:
            return {"domain_index": f"{payload[0]:02X}"}
        if opcode in ("2309", "30C9", "1030") and len(payload) == 1:
            return {"zone_index": f"{payload[0]:02X}"}
        if opcode == "0004" and len(payload) == 2 and payload[1] == 0:
            return {"zone_index": f"{payload[0]:02X}"}
        if opcode == "1260" and len(payload) == 1:
            return {"dhw_index": f"{payload[0]:02X}"}
        if opcode == "31DA" and len(payload) == 1:
            return {"hvac_id": f"{payload[0]:02X}"}
        return {}
    if not payload:
        return {}
    if opcode == "0008" and len(payload) == 2 and payload[1] <= 200:
        return {"domain_index": f"{payload[0]:02X}", "relay_demand": payload[1] / 200}
    if opcode == "000E" and len(payload) in (2, 3):
        return {"oem_code_bytes": payload.hex(" ").upper()}
    if opcode == "3EF0" and len(payload) == 3 and payload[1] <= 200:
        return {"domain_index": f"{payload[0]:02X}", "modulation_level": payload[1] / 200,
                "status_byte": f"{payload[2]:02X}"}
    if opcode == "1030" and len(payload) == 16:
        parameters = ("max_flow_setpoint", "min_flow_setpoint", "valve_run_time", "pump_run_time", "boolean_cc")
        tuples = [payload[i:i + 3] for i in range(1, len(payload), 3)]
        if all(code == 0xC8 + i and size == 1 for i, (code, size, _) in enumerate(tuples)):
            return {"zone_index": f"{payload[0]:02X}", **dict(zip(parameters, (value for _, _, value in tuples)))}
    if opcode == "313F" and len(payload) == 9:
        sec, minute, hour, day, month = payload[2:7]
        try:
            clock = datetime(int.from_bytes(payload[7:], "big"), month, day, hour & 31, minute, sec & 127)
        except ValueError:
            return {}
        return {"datetime": clock.isoformat(), "clock_flags": f"{payload[1]:02X}"}
    return {}
