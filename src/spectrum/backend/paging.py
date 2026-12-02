"""Public entry point for POCSAG and FLEX decoding."""
from .demodulators.pager import (
    find_multimon, MAX_OUTPUT_BYTES, PagerDemodulator, PAGING_RATE, PAGING_SETUP, PagingDecoder, parse_page,
    POCSAG_RATES,
)
