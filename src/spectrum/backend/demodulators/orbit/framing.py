"""CML sync, pilot sequences, header and 4-QAM body decoding."""
import numpy as np

from .ethernet import decode_ethernet
from .mac import decode_orbit_mac


MAX_REPAIR_COST = 0.75
POINTS = np.array([1, 1j, -1, -1j])
GRAY = np.array([0, 1, 3, 2])
CML_SYNC_WORD = 0x11D12212122E
SYNC = GRAY[(CML_SYNC_WORD >> np.arange(46, -1, -2)) & 3]
ALTERNATE_SYNC = (-SYNC) % 4


GENERATORS = ((3, 10, 0), (10, 2, 3), (15, 0, 0))
CODE = tuple(tuple(
    (GENERATORS[0][lag] if value & 4 else 0)
    ^ (GENERATORS[1][lag] if value & 2 else 0)
    ^ (GENERATORS[2][lag] if value & 1 else 0)
    for value in range(8)) for lag in range(3))
INVERSE = {nibble: triplet for triplet, nibble in enumerate(CODE[0])}
SECTION_WIDTHS = {88: 8, 106: 13, 520: 40, 574: 56, 610: 40, 682: 45, 700: 56, 754: 50, 826: 56, 1060: 29}
CML_BLOCK_SIZES = (2, 2, 8, 8, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 20, 22, 3)


LONG_WORD_BITS = (9, 10, 11, 12, 13, 14, 16, 17, 19, 24, 26, 27, 28, 29, 30, 31, 32)
LONG_CHECK_BITS = (0, 2, 3, 4, 5, 6, 7, 8)
LONG_CHECK_COLUMNS = (0xC8, 0x85, 0x3C, 0x41, 0x21, 0xAB, 0xFF, 0x91, 0x18,
                      0x47, 0x2E, 0x32, 0xE4, 0x39, 0x5A, 0x05, 0xCF)


def pilot_pairs(count):
    bits = [int(x) for x in "0001001000110100"]
    for i in range(16, 4 * count):
        bits.append(bits[i - 4] ^ bits[i - 13] ^ bits[i - 15] ^ bits[i - 16])
    grouped = np.array(bits[:4 * count]).reshape(-1, 2)
    return GRAY[grouped @ [2, 1]].reshape(count, 2)


def decode_section(nibbles):
    if len(nibbles) < 3:
        return None
    values = [0, 0]
    for nibble in nibbles:
        value = int(nibble) ^ 5 ^ CODE[1][values[-1]] ^ CODE[2][values[-2]]
        if value not in INVERSE:
            return None
        values.append(INVERSE[value])
    if values[-2:] != [0, 0]:
        return None
    bits = "".join(f"{value:03b}" for value in values[2:-2])
    return {"bit_count": len(bits), "hex": f"{int(bits, 2):0{(len(bits) + 3) // 4}X}"}


def decode_host_block(section, byte_count):
    """Convert the three trellis coordinates per step back to CML serial bits."""
    code = int(section["hex"], 16)
    size = section["bit_count"]
    data = 0
    for shift in range(size - 3, -1, -3):
        history = code >> shift
        # For trellis coordinates a, b, c, transmit c, a XOR b[t-2], b XOR a[t-1].
        first = history & 1
        second = ((history & 0x84).bit_count() & 1)
        third = ((history & 0x22).bit_count() & 1)
        data = (data << 3) | (first << 2) | (second << 1) | third
    return (data >> (size - 8 * byte_count)).to_bytes(byte_count, "big")


def decode_host_descriptor(header, coded_body_length):
    word = int.from_bytes(decode_host_block(header, 2), "little")
    length = word & 0x7FF
    index = word >> 11
    if not length or index >= len(CML_BLOCK_SIZES):
        return None
    block_bytes = CML_BLOCK_SIZES[index]
    block_count = (length + block_bytes - 1) // block_bytes
    width = (8 * block_bytes + 2) // 3 + 2
    # The last pilot interval rounds the coded body up to eight nibbles.
    if not 0 <= coded_body_length - width * block_count < 8:
        return None
    return {"length_bytes": length, "block_index": index, "block_bytes": block_bytes}, width


def decode_long_body(value):
    # Fixed and repeated coordinates leave 17 distinct bits in the upper 24.
    if value & 0x248000 != 0x008000:
        return None
    for copy, original in ((20, 29), (25, 29), (22, 26), (23, 28)):
        if ((value >> copy) ^ (value >> original)) & 1:
            return None
    word = 0
    check = 0x82
    for index, (position, column) in enumerate(zip(LONG_WORD_BITS, LONG_CHECK_COLUMNS)):
        if value & (1 << position):
            word |= 1 << index
            check ^= column
    observed = sum(((value >> position) & 1) << index for index, position in enumerate(LONG_CHECK_BITS))
    if check == observed:
        return {"word_hex": f"{word:05X}", "flag": (value >> 1) & 1}
    return None


def repair_section(nibbles, soft):
    """Try one weak symbol decision and require a unique terminated codeword."""
    unit = soft / np.maximum(np.abs(soft), 1e-15)
    distances = np.abs(unit[:, None] - POINTS) ** 2
    decisions = GRAY[np.column_stack((nibbles >> 2, nibbles & 3)).ravel()]
    trial = nibbles.copy()
    corrected = None
    for symbol, phase in enumerate(decisions):
        costs = distances[symbol] - distances[symbol, phase]
        index = symbol // 2
        shift = 2 if symbol % 2 == 0 else 0
        for candidate in np.flatnonzero((costs <= MAX_REPAIR_COST) & (np.arange(4) != phase)):
            trial[index] = nibbles[index] ^ ((GRAY[phase] ^ GRAY[candidate]) << shift)
            section = decode_section(trial)
            if section is not None:
                if corrected is not None:
                    return None
                corrected = section
        trial[index] = nibbles[index]
    return corrected


def decode_body(nibbles, width, soft):
    if width is None:
        nonzero = np.flatnonzero(nibbles)
        section = decode_section(nibbles[:nonzero[-1] + 1]) if len(nonzero) else None
        return ([section] if section else []), False
    end = len(nibbles) // width * width
    if np.any(nibbles[end:]):
        return [], False
    sections = nibbles[:end].reshape(-1, width)
    parts = [decode_section(section) for section in sections]
    failed = [i for i, part in enumerate(parts) if part is None]
    if not failed:
        return parts, False
    if len(failed) == 1 and soft is not None:
        index = failed[0]
        fixed = repair_section(sections[index], soft[2 * width * index:2 * width * (index + 1)])
        if fixed is not None:
            parts[index] = fixed
            return parts, True
    return [], False


def decode_frame(symbols, length, soft=None):
    # symbols[0] is aligned symbol 32, the first one in the shared sync.
    if not np.array_equal(symbols[:len(SYNC)], SYNC):
        return None
    periods = (length - 88) // 18
    positions = 24 + 18 * np.arange(periods + 3)
    if not np.array_equal(symbols[positions[:, None] + [0, 1]], pilot_pairs(periods + 3)):
        return None
    data_positions = (positions[:-1, None] + np.arange(2, 18)).ravel()
    gray = GRAY[symbols[data_positions]].reshape(-1, 2)
    nibbles = gray @ [4, 1]
    header = decode_section(nibbles[:8])
    header_corrected = header is None and soft is not None
    if header_corrected:
        header = repair_section(nibbles[:8], soft[data_positions[:16]])
    if header is None:
        return None
    header_word = int(header["hex"], 16)
    # The first bit of this field is its low bit in the capture analysis.
    field = ((header_word >> 2) & 1) | (header_word & 2)
    descriptor = decode_host_descriptor(header, len(nibbles) - 8)
    if header_corrected and descriptor is None:
        return None
    width = descriptor[1] if descriptor else SECTION_WIDTHS.get(length)
    body_soft = soft[data_positions[16:]] if soft is not None and not header_corrected else None
    parts, corrected = decode_body(nibbles[8:], width, body_soft)
    marker = 0
    for symbol in symbols[28:36]:
        marker = (marker << 2) | int(symbol)
    frame = {
        "symbol_count": length, "marker_hex": f"{marker:04X}", "header_hex": header["hex"],
        "header_field": field, "pilot_pairs": len(positions),
        "coded_body_hex": "".join(f"{value:X}" for value in nibbles[8:]),
        "decoded_sections": parts, "body_code_verified": bool(parts), "section_layout_known": width is not None,
    }
    if width is not None and parts:
        # Each CML block carries host bytes in triplets and ends with two tail triplets.
        frame["body_block_bytes"] = (width - 2) * 3 // 8
    if descriptor:
        host = descriptor[0]
        frame["host_descriptor"] = host
        if parts:
            packet = b"".join(decode_host_block(section, host["block_bytes"])
                              for section in parts)[:host["length_bytes"]]
            frame["host_payload_hex"] = packet.hex().upper()
            mac = decode_orbit_mac(packet)
            frame["mac_crc_verified"] = mac is not None
            if mac is not None:
                frame["orbit_mac"] = mac
                if mac["frame_type"] == 4:
                    ethernet = decode_ethernet(packet)
                    if ethernet is not None:
                        frame["orbit_ethernet"] = ethernet
    if header_corrected:
        if not frame.get("mac_crc_verified"):
            return None
        frame["header_corrected_symbols"] = 1
    if corrected:
        frame["body_corrected_symbols"] = 1
    if length == 106 and len(parts) == 1 and parts[0]["bit_count"] == 33:
        long_body = decode_long_body(int(parts[0]["hex"], 16))
        if long_body is not None:
            frame["long_body"] = long_body
    return frame
