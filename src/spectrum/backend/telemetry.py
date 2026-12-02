"""Public entry point for VHF pulse telemetry decoding."""
from .demodulators.telemetry import (
    BURST_POWER_RATIO, BYTE_WEIGHTS, CHIP_RATES, crc16_modbus, FRAME_BYTES, FRAME_PREFIX, MAX_BURST_WINDOWS,
    MIN_BURST_WINDOWS, QUIET_WINDOWS, TelemetryDecoder, UART_BITS, WINDOW,
)
