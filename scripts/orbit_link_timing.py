"""Compare Orbit transmit requests and grants in a shared-clock dashboard capture."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import product
from pathlib import Path
import re
from statistics import median
import struct

from src.spectrum.backend.orbit_pcapng import LINKTYPE_USER0
from src.spectrum.backend.vhf_qpsk import ORBIT_DUPLEX_OFFSET_HZ, RATE, decode_orbit_mac


TIMING = re.compile(rb"RF (\d+) Hz, .*sync sample (\d+) at 240 kS/s, clock start ([^, \x00]+)")
ORBIT_SPACING_HZ = 125_000
RESERVED = {None, "0000", "FFFE", "FFFF"}
GRANT_WINDOW = (RATE * 8 // 1000, RATE * 40 // 1000)
DATA_DEADLINE = RATE * 50 // 1000


def read_capture(path):
    interfaces = []
    with path.open("rb") as handle:
        while header := handle.read(8):
            if len(header) != 8:
                raise ValueError("Truncated PCAPNG block header")
            kind, size = struct.unpack("<II", header)
            if size < 12 or size % 4 or size > 1024 * 1024:
                raise ValueError("Invalid PCAPNG block size")
            content = handle.read(size - 8)
            if len(content) != size - 8 or struct.unpack_from("<I", content, len(content) - 4)[0] != size:
                raise ValueError("Truncated or inconsistent PCAPNG block")
            if kind == 0x0A0D0D0A:
                interfaces.clear()
            elif kind == 1:
                interfaces.append(struct.unpack_from("<H", content)[0])
            elif kind == 6 and len(content) >= 24:
                interface, _, _, length, _ = struct.unpack_from("<5I", content)
                if interface >= len(interfaces) or interfaces[interface] != LINKTYPE_USER0:
                    continue
                options_offset = 20 + (length + 3) // 4 * 4
                timing = TIMING.search(content[options_offset:-4])
                if timing is None:
                    continue
                mac = decode_orbit_mac(content[20:20 + length])
                if mac is not None:
                    frequency, tick, clock = timing.groups()
                    yield int(frequency), int(tick), clock, mac


def read_captures(paths):
    """Yield each decoded observation once when captures share packets."""
    seen = defaultdict(list)
    for path in paths:
        for record in read_capture(path):
            earlier = seen[record[:3]]
            if record[3] not in earlier:
                earlier.append(record[3])
                yield record


def extract_timing(records):
    requests, grants, data = defaultdict(list), defaultdict(list), defaultdict(list)
    for frequency, tick, clock, mac in records:
        kind = mac["frame_type"]
        address = mac.get("link_address_hex")
        if address not in RESERVED and kind == 2:
            requests[frequency, clock, address].append(tick)
        elif address not in RESERVED and kind == 1:
            grants[frequency, clock, address].append(tick)
        elif mac.get("direction") == "Remote to AP":
            data[frequency, clock, mac["source_hex"]].append(tick)
    for table in (requests, grants, data):
        for ticks in table.values():
            ticks.sort()
    return requests, grants, data


def measure_pair(timing, lower, upper):
    requests, grants, data = timing
    matches = []
    for (frequency, clock, address), grant_ticks in grants.items():
        if frequency != upper:
            continue
        request_ticks = requests.get((lower, clock, address), ())
        data_ticks = data.get((lower, clock, address), ())
        used_requests = set()
        response = 0
        for grant in grant_ticks:
            index = bisect_right(request_ticks, grant - GRANT_WINDOW[0]) - 1
            earliest = bisect_left(request_ticks, grant - GRANT_WINDOW[1])
            while index >= earliest and index in used_requests:
                index -= 1
            if index < earliest:
                continue
            request = request_ticks[index]
            used_requests.add(index)
            response = bisect_right(data_ticks, grant, lo=response)
            closed = response < len(data_ticks) and data_ticks[response] <= request + DATA_DEADLINE
            if closed:
                response += 1
            matches.append((address, grant - request, closed))
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path, nargs="+")
    parser.add_argument("--upper-center-hz", type=int, default=154_782_300)
    args = parser.parse_args()
    try:
        records = list(read_captures(args.capture))
    except (OSError, ValueError, struct.error) as error:
        parser.error(str(error))
    if not records:
        parser.error("No verified radio packets with sample clock annotations")
    timing = extract_timing(records)
    shifts = (-ORBIT_SPACING_HZ, 0, ORBIT_SPACING_HZ)
    lower = [args.upper_center_hz - ORBIT_DUPLEX_OFFSET_HZ + shift for shift in shifts]
    upper = [args.upper_center_hz + shift for shift in shifts]
    print("Lower MHz, Upper MHz, Matched grants, Link IDs, Followed by data, Median delay ms")
    for left, right in product(lower, upper):
        pairs = measure_pair(timing, left, right)
        delay = f"{median(tick for _, tick, _ in pairs) * 1000 / RATE:.3f}" if pairs else ""
        print(f"{left / 1e6:.4f}, {right / 1e6:.4f}, {len(pairs)}, "
              f"{len({address for address, _, _ in pairs})}, {sum(data for _, _, data in pairs)}, {delay}")


if __name__ == "__main__":
    main()
