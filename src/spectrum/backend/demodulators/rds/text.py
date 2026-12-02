"""RDS station names and radio text assembled from received fragments."""
import numpy as np

from .coding import BIT_WEIGHTS, OFFSETS, checkword


def display_text(data, *, trim=True):
    # RDS Annex E's default Latin repertoire. Control bytes are not displayed.
    extended = (
        "áàéèíìóòúùÑÇŞß¡Ĳ"
        "âäêëîïôöûüñçşğıĳ"
        "ªα©‰Ğěňőπ€£$←↑→↓"
        "º¹²³±İńűµ¿÷°¼½¾§"
        "ÁÀÉÈÍÌÓÒÚÙŘČŠŽÐŁ"
        "ÂÄÊËÎÏÔÖÛÜřčšžðł"
        "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŦð"
        "ãåæœŵýõøþŋŕćśźŧ "
    )
    special = {0x24: "¤", 0x5E: "―", 0x60: "‖", 0x7E: "¯"}
    text = "".join(special.get(byte, chr(byte)) if 32 <= byte < 127 else
                   extended[byte - 128] if byte >= 128 else " " for byte in data)
    return text.strip() if trim else text


class RdsText:
    """Assemble verified two-character blocks from any repetition of a message."""

    def __init__(self):
        self.ps = {}
        self.rt = {}
        self.ps_pending = {}
        self.rt_pending = {}
        self.version = None
        self.next_version = None
        self.combined = {}

    @staticmethod
    def observe(confirmed, pending, slot, word, exact):
        data = word.to_bytes(2, "big")
        if confirmed.get(slot) == data:
            pending.pop(slot, None)
        elif pending.get(slot) == data or (exact and slot not in confirmed):
            confirmed[slot] = data
            pending.pop(slot, None)
        else:
            pending[slot] = data

    def add(self, control, third, fourth, control_exact=True, third_exact=True, fourth_exact=True, *,
            pi_exact=True, soft=None):
        group = control >> 12
        if group == 0:
            if fourth is not None:
                self.observe(self.ps, self.ps_pending, control & 3, fourth, control_exact and fourth_exact)
            return
        if group != 2:
            return

        version_b = bool(control & 0x800)
        version = version_b, bool(control & 0x10)
        if version != self.version:
            if not control_exact:
                return
            exact_payload = (fourth is not None and fourth_exact) or (not version_b and third is not None and third_exact)
            if self.version is not None and version != self.next_version and not (pi_exact and exact_payload):
                self.next_version = version
                return
            self.version = version
            self.rt.clear()
            self.rt_pending.clear()
            self.combined.clear()
        self.next_version = None
        address = control & 15
        if version_b:
            blocks = ((address, fourth, fourth_exact, OFFSETS[3], None if soft is None else soft[1]),)
        else:
            blocks = ((2 * address, third, third_exact, OFFSETS[2], None if soft is None else soft[0]),
                      (2 * address + 1, fourth, fourth_exact, OFFSETS[3], None if soft is None else soft[1]))
        for slot, word, exact, offset, evidence in blocks:
            if word is not None:
                self.observe(self.rt, self.rt_pending, slot, word, control_exact and exact)
            if control_exact and evidence is not None and slot not in self.rt:
                self.combine(slot, offset, evidence, word)

    def combine(self, slot, offset, evidence, word):
        # Average the soft bits from repeat addresses before checking the CRC.
        # A word recovered this way still needs corroboration before display.
        norm = float(np.mean(np.abs(evidence)))
        if norm <= 0:
            return
        current = evidence / norm
        previous, count = self.combined.get(slot, (current, 0))
        count = min(count + 1, 5)
        combined = previous + (current - previous) / count
        self.combined[slot] = combined, count
        value = int((combined < 0) @ BIT_WEIGHTS)
        if count >= 3 and checkword(value) == offset and (value >> 10) != word:
            self.observe(self.rt, self.rt_pending, slot, value >> 10, False)

    def station_name(self):
        if len(self.ps) == 4:
            return display_text(b"".join(self.ps[slot] for slot in range(4))) or None
        return None

    def radio_text_field(self):
        if self.version is None:
            return None
        block_count = 16 if self.version[0] else 32
        cells = [None] * (2 * block_count)
        end = None
        for slot in range(block_count):
            if slot not in self.rt:
                continue
            data, terminator, _ = self.rt[slot].partition(b"\r")
            start = 2 * slot
            cells[start:start + len(data)] = display_text(data, trim=False)
            if terminator:
                end = start + len(data)
                break
        return {"cells": cells, "end": end}

    def radio_text(self):
        if self.version is None:
            return None, False
        block_count = 16 if self.version[0] else 32
        spans = []
        start = 0
        chunk = bytearray()
        for slot in range(block_count):
            if slot in self.rt:
                if not chunk:
                    start = slot
                chunk.extend(self.rt[slot])
                if b"\r" in self.rt[slot]:
                    spans.append((start, bytes(chunk).split(b"\r", 1)[0], True))
                    break
            elif chunk:
                spans.append((start, bytes(chunk), False))
                chunk.clear()
        else:
            if chunk:
                spans.append((start, bytes(chunk), True))
        if not spans:
            return None, False
        if spans[0][0] == 0 and spans[0][2]:
            return display_text(spans[0][1]) or None, False
        readable = [(display_text(data), start, ended) for start, data, ended in spans]
        text, start, ended = max(readable, key=lambda span: len(span[0]))
        if len(text) < 8:
            return None, False
        return f"{'…' if start else ''}{text}{'' if ended else '…'}", True

    def snapshot(self):
        radiotext, partial = self.radio_text()
        return {"ps": self.station_name(), "radiotext": radiotext, "radiotext_partial": partial,
                "radiotext_field": self.radio_text_field()}
