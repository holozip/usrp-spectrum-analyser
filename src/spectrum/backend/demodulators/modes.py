"""Channel filter presets and output rates shared by the receiver."""

from ..sweep_plan import FIXED_TUNING_RATE

AUDIO_RATE = 48_000
WIDE_IQ_RATE = 480_000
NARROW_IQ_MAX_FILTER = 40_000
WIDE_IQ_MAX_FILTER = 400_000
DAB_IQ_RATE = 2_048_000
DAB_FILTER = 1_640_000
AIRBAND_RANGE = (117_975_000, 137_000_000)
AIRBAND_SPACING = 25_000 / 3
BROADCAST_FM_MODES = ("wfm", "wfm_stereo")
ZIGBEE_MODE = "zigbee_100k"
SLOW_FSK_MODE = "fsk_4800"
FSK_2000_MODE = "fsk_2000"
RAMSES_MODE = "ramses"
BURST_FSK_MODES = (ZIGBEE_MODE, SLOW_FSK_MODE, FSK_2000_MODE, RAMSES_MODE)
CHANNEL_MODES = {
    "usb": {"default": 2_700, "min": 500, "max": 4_000},
    "lsb": {"default": 2_700, "min": 500, "max": 4_000},
    "am": {"default": 10_000, "min": 3_000, "max": 20_000},
    "acars": {"default": 10_000, "min": 8_000, "max": 20_000},
    "pager": {"default": 20_000, "min": 10_000, "max": 25_000},
    "telemetry": {"default": 20_000, "min": 10_000, "max": 25_000},
    ZIGBEE_MODE: {"default": 200_000, "min": 160_000, "max": 240_000},
    SLOW_FSK_MODE: {"default": 120_000, "min": 100_000, "max": 160_000},
    FSK_2000_MODE: {"default": 70_000, "min": 55_000, "max": 90_000},
    RAMSES_MODE: {"default": 180_000, "min": 160_000, "max": 240_000},
    "vhf_qpsk": {"default": 12_500, "min": 12_500, "max": 25_000},
    "iq": {"default": 25_000, "min": 1_000, "max": int(FIXED_TUNING_RATE)},
    "dab": {"default": DAB_FILTER, "min": DAB_FILTER, "max": DAB_FILTER},
    "nfm": {"default": 12_500, "min": 8_000, "max": 30_000},
    "wfm": {"default": 200_000, "min": 140_000, "max": 240_000},
    "wfm_stereo": {"default": 220_000, "min": 160_000, "max": 300_000},
}

LEGACY_IQ_PRESETS = {
    "iq_wide": {"default": 320_000, "min": 280_000, "max": WIDE_IQ_MAX_FILTER},
    "iq_dab": CHANNEL_MODES["dab"],
}


def channel_filter_preset(mode):
    return LEGACY_IQ_PRESETS.get(mode) or CHANNEL_MODES.get(mode)


def iq_decimation(bandwidth, capture_rate):
    # Leave room above the passband for the anti-alias filter. When even the
    # first decimation would intrude on the passband, keep the native rate.
    return max(1, int(capture_rate / (1.25 * bandwidth)))


def iq_output_rate(bandwidth, capture_rate=None):
    if bandwidth <= NARROW_IQ_MAX_FILTER:
        return AUDIO_RATE
    if bandwidth <= WIDE_IQ_MAX_FILTER:
        return WIDE_IQ_RATE
    if bandwidth <= DAB_FILTER:
        return DAB_IQ_RATE
    return capture_rate / iq_decimation(bandwidth, capture_rate) if capture_rate else None
