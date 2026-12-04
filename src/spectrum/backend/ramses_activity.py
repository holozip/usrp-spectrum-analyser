"""Collect device and traffic history independently of the burst output log."""

from collections import Counter

HISTORY_MINUTES = 60
MAX_DEVICES = 256
MAX_LINKS = 512

_NON_DEVICE_ADDRESSES = {None, "--:------", "63:262142", "63:262143"}
_ZONE_REPORT_OPCODES = {"0004", "000A", "000C", "1030", "2309", "2349", "30C9", "3150"}
_DEVICE_TYPES = {
    "00": "Radiator valve", "01": "Controller", "02": "Underfloor heating controller",
    "03": "Analogue thermostat", "04": "Radiator valve", "07": "Hot water sensor",
    "08": "Jasper interface", "10": "OpenTherm bridge", "12": "Digital thermostat",
    "13": "Electrical relay", "17": "Outdoor sensor", "18": "Gateway interface",
    "22": "Digital thermostat", "23": "Programmer", "30": "RF gateway",
    "31": "Jasper thermostat", "34": "Round thermostat",
}


class RamsesActivity:
    """A per-passband, in-memory map of checksum-valid packets."""

    def __init__(self, frequency, bandwidth, started_at):
        self.frequency = frequency
        self.bandwidth = bandwidth
        self.started_at = started_at
        self.packet_count = 0
        self.devices = {}
        self.links = {}

    def observe(self, packet, received):
        self.packet_count += 1
        minute = int(received.timestamp()) // 60
        stamp = packet["received_at"]
        source, destination = packet["source"], packet["destination"]
        addresses = dict.fromkeys((source, destination, *packet["addresses"]))
        for address in addresses:
            if address in _NON_DEVICE_ADDRESSES:
                continue
            if address not in self.devices:
                if len(self.devices) >= MAX_DEVICES:
                    oldest = min(self.devices, key=lambda key: self.devices[key]["last_seen"])
                    del self.devices[oldest]
                    self.links = {key: link for key, link in self.links.items() if oldest not in key}
                self.devices[address] = {
                    "address": address, "device_type": _DEVICE_TYPES.get(address[:2]), "device_model": None,
                    "first_seen": stamp, "last_seen": stamp, "last_transmitted_at": None,
                    "transmitted": 0, "addressed": 0, "recent_minutes": Counter(), "messages": {}, "zones": set(),
                }
            device = self.devices[address]
            device["last_seen"] = stamp
            if address == source:
                device["last_transmitted_at"] = stamp
                device["transmitted"] += 1
                if packet.get("device_model"):
                    device["device_model"] = packet["device_model"]
                self._prune(device["recent_minutes"], minute)
                device["recent_minutes"][minute] += 1
                key = packet["verb"], packet["opcode"]
                if key in device["messages"] or len(device["messages"]) < 128:
                    message = device["messages"].setdefault(key, {"verb": packet["verb"], "opcode": packet["opcode"],
                                                                  "name": packet["message_name"], "count": 0})
                    message["count"] += 1
                if packet["verb"] in ("I", "RP") and packet["opcode"] in _ZONE_REPORT_OPCODES:
                    decoded = packet.get("decoded_payload", {})
                    for fields in decoded if isinstance(decoded, list) else (decoded,):
                        zone = fields.get("zone_index") if isinstance(fields, dict) else None
                        if isinstance(zone, str) and len(zone) == 2 and all(c in "0123456789ABCDEF" for c in zone):
                            device["zones"].add(zone)
            if address == destination and address != source:
                device["addressed"] += 1

        if source == destination or source not in self.devices or destination not in self.devices:
            return
        key = source, destination
        if key not in self.links:
            if len(self.links) >= MAX_LINKS:
                del self.links[min(self.links, key=lambda item: self.links[item]["last_seen"])]
            self.links[key] = {"source": source, "destination": destination, "first_seen": stamp,
                               "last_seen": stamp, "packets": 0}
        link = self.links[key]
        link["packets"] += 1
        link["last_seen"] = stamp

    @staticmethod
    def _prune(minutes, now):
        for minute in list(minutes):
            if minute <= now - HISTORY_MINUTES:
                del minutes[minute]

    def snapshot(self, now):
        minute = int(now.timestamp()) // 60
        devices = []
        for device in sorted(self.devices.values(), key=lambda item: item["last_seen"], reverse=True):
            self._prune(device["recent_minutes"], minute)
            devices.append({**device, "recent_minutes": sorted(device["recent_minutes"].items()),
                            "messages": [message.copy() for _, message in sorted(device["messages"].items())],
                            "zones": sorted(device["zones"])})
        return {
            "frequency_hz": self.frequency, "filter_hz": self.bandwidth, "started_at": self.started_at,
            "packet_count": self.packet_count, "history_minutes": HISTORY_MINUTES, "current_minute": minute,
            "devices": devices,
            "links": sorted((link.copy() for link in self.links.values()), key=lambda item: item["last_seen"], reverse=True),
        }
