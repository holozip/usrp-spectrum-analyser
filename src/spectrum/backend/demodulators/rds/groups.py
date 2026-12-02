"""RDS group decoding and station metadata."""
from collections import defaultdict

from .coding import (
    BIT_RATE, BLOCK_BITS, BLOCK_INDEX, CHECK_MASK, GENERATOR, GROUP_BITS, OFFSETS,
    OFFSET_C_PRIME, OUTGOING_BIT, SINGLE_BIT_ERRORS,
)
from .text import RdsText


AF_BASE_HZ = 87_500_000
AF_STEP_HZ = 100_000


class RdsAlternativeFrequencies:
    """Collect FM frequencies from CRC-verified type 0A groups."""

    def __init__(self, frequency_hz):
        self.tuned = round((frequency_hz - AF_BASE_HZ) / AF_STEP_HZ) if frequency_hz is not None else None
        self.reference = None
        self.lists = {}
        self.paired = defaultdict(set)
        self.method_b = False
        self.skip_am = False
        self.received = False

    def add(self, word):
        first, second = divmod(word, 256)
        if first == 224:
            self.lists.clear()
            self.paired.clear()
            self.reference = None
            self.method_b = self.skip_am = False
            self.received = True
            return
        header = 225 <= first <= 249
        if header:
            self.received = True
            self.reference = second if 1 <= second <= 204 else 0
            self.lists.setdefault(self.reference, set())
            self.skip_am = False
        if self.reference is None:
            return
        codes = []
        for code in (second,) if header else (first, second):
            if self.skip_am:
                self.skip_am = False
            elif code == 250:
                self.skip_am = True
            elif 1 <= code <= 204:
                codes.append(code)
        self.lists[self.reference].update(codes)
        # Method B pairs repeat the reference from their list header.
        if len(codes) == 2 and self.reference in codes and codes[0] != codes[1]:
            self.method_b = True
            self.paired[self.reference].update(codes)

    def snapshot(self):
        if not self.received:
            return None
        if self.method_b:
            reference = self.tuned if self.tuned is not None else self.reference
            codes = self.paired.get(reference, set())
        else:
            codes = self.lists.get(self.tuned, self.lists.get(self.reference, set()))
        return sorted(AF_BASE_HZ + code * AF_STEP_HZ for code in codes if code != self.tuned)


class RdsStation:
    """Decoded metadata for the current station, independent of signal lock."""

    def __init__(self, frequency_hz=None):
        self.frequency_hz = frequency_hz
        self.pi = None
        self.text = RdsText()
        self.alternatives = RdsAlternativeFrequencies(frequency_hz)

    def identify(self, pi):
        if pi != self.pi:
            self.pi = pi
            self.text = RdsText()
            self.alternatives = RdsAlternativeFrequencies(self.frequency_hz)


class RdsGroups:
    def __init__(self):
        self.word = 0
        self.syndrome = 0
        self.position = 0
        self.alignment = None
        self.candidates = {}
        self.last_exact = 0
        self.last_verified = None
        self.valid_groups = 0
        self.blocks = [None] * 4
        self.exact = [False] * 4
        self.third_is_pi = False
        self.clear_station()

    def clear_station(self):
        self.pi = self.pty = self.tp = self.ta = None
        self.text = RdsText()
        self.alternate_pi = None
        self.last_verified = None

    def push(self, bit):
        bit = int(bit)
        self.position += 1
        # Roll the remainder with the word so searching every bit stays cheap.
        self.syndrome = self.syndrome << 1 | bit
        if self.word >> (BLOCK_BITS - 1):
            self.syndrome ^= OUTGOING_BIT
        if self.syndrome & 0x400:
            self.syndrome ^= GENERATOR
        self.word = ((self.word << 1) | bit) & CHECK_MASK
        if self.position < BLOCK_BITS:
            return
        if self.alignment is not None and self.position - self.last_exact > 2 * BIT_RATE:
            self.alignment = None
            self.candidates.clear()
        if self.alignment is None:
            self.acquire()
            return
        index, extra = divmod((self.position - self.alignment) % GROUP_BITS, BLOCK_BITS)
        if not extra:
            self.read_block(index)

    def acquire(self):
        index = BLOCK_INDEX.get(self.syndrome)
        if index is None:
            return
        alignment = (self.position - index * BLOCK_BITS) % GROUP_BITS
        word = self.word >> 10
        is_pi = index == 0 or self.syndrome == OFFSET_C_PRIME
        hits = [hit for hit in self.candidates.get(alignment, ()) if self.position - hit[0] <= 4 * BIT_RATE]
        repeats_pi = is_pi and any(previous_pi and previous_word == word for _, _, previous_word, previous_pi in hits)
        hits.append((self.position, index, word, is_pi))
        self.candidates[alignment] = hits
        start = self.position - index * BLOCK_BITS
        current = [hit for hit in hits if hit[0] >= start]
        identities = {value for _, _, value, pi in current if pi}
        # Require either repeated PI or a group with three exact blocks and a
        # consistent PI. A coincidental CRC match alone cannot acquire sync.
        if not repeats_pi and (len(current) < 3 or len(identities) != 1):
            return
        pi = word if repeats_pi else identities.pop()
        if self.pi != pi:
            self.clear_station()
            self.pi = pi
        self.last_verified = self.last_exact = self.position
        self.alignment = alignment
        self.candidates.clear()
        self.reset_group()
        for _, block, value, has_pi in current:
            self.blocks[block] = value
            self.exact[block] = True
            if block == 2:
                self.third_is_pi = has_pi
        if index == 3:
            self.finish_group()

    def reset_group(self):
        self.blocks = [None] * 4
        self.exact = [False] * 4
        self.third_is_pi = False

    def read_block(self, index):
        target = OFFSETS[index]
        if index == 2:
            control = self.blocks[1] if self.exact[1] else None
            self.third_is_pi = bool(control & 0x800) if control is not None else self.syndrome == OFFSET_C_PRIME
            if self.third_is_pi:
                target = OFFSET_C_PRIME
        exact = self.syndrome == target
        error = 0 if exact else SINGLE_BIT_ERRORS.get(self.syndrome ^ target)
        self.blocks[index] = (self.word ^ error) >> 10 if error is not None else None
        self.exact[index] = exact
        if exact:
            self.last_exact = self.position
        if index == 3:
            self.finish_group()

    def finish_group(self):
        first, control, third, fourth = self.blocks
        exact_a, exact_b, exact_c, exact_d = self.exact
        exact_count = sum(self.exact)
        third_is_pi = self.third_is_pi
        self.reset_group()

        pi = first if exact_a else None
        # In a version B group C' repeats the PI. It can stand in for a
        # damaged A block, or corroborate a station change.
        repeated = third if exact_c and third_is_pi else None
        if pi is not None and repeated is not None and pi != repeated:
            return
        identity = pi if pi is not None else repeated
        if identity is not None and identity != self.pi:
            recent_match = self.alternate_pi is not None and self.alternate_pi[0] == identity \
                and self.position - self.alternate_pi[1] <= 4 * BIT_RATE
            if exact_count < 3 and pi != repeated and not recent_match:
                self.alternate_pi = (identity, self.position)
                return
            self.clear_station()
            self.pi = identity
        if identity is not None:
            self.alternate_pi = None
            self.last_verified = self.position
        if not self.has_station or control is None or (not exact_b and exact_count < 3):
            return
        if identity is None and not (exact_b and (exact_c or exact_d)):
            return
        # Only use a one-bit correction when every other block checks out.
        if not exact_c and exact_count < 3:
            third = None
        if not exact_d and exact_count < 3:
            fourth = None
        self.decode(control, third, fourth, exact_b, exact_c, exact_d, identity is not None)
        self.valid_groups += 1
        if exact_count >= 3:
            self.last_verified = self.position

    def decode(self, control, third, fourth, exact_b, exact_c, exact_d, pi_exact):
        self.pty = (control >> 5) & 31
        self.tp = bool(control & 0x400)
        if control >> 12 == 0 or control >> 11 == 31:
            self.ta = bool(control & 0x10)
        self.text.add(control, third, fourth, exact_b, exact_c, exact_d, pi_exact=pi_exact)

    @property
    def locked(self):
        return self.alignment is not None and self.last_verified is not None \
            and self.position - self.last_verified < 3 * BIT_RATE

    @property
    def has_station(self):
        return self.last_verified is not None and self.position - self.last_verified < 15 * BIT_RATE

    def snapshot(self):
        if not self.has_station:
            return {"locked": False, "pi": None, "ps": None, "radiotext": None, "radiotext_partial": False,
                    "radiotext_field": None, "pty": None, "tp": None, "ta": None}
        return {"locked": self.locked, "pi": f"{self.pi:04X}",
                "pty": self.pty, "tp": self.tp, "ta": self.ta, **self.text.snapshot()}
