"""Public entry point for ACARS decoding."""
from .demodulators.acars import (
    acars_crc, AcarsDecoder, BIT_RATE, display_text, END_OF_BLOCK, END_OF_TEXT, HEADER_LENGTH,
    MAX_BODY_LENGTH, odd_parity, read_block, START_OF_TEXT, SYNC_BYTES, TIMING_MARGIN,
)
