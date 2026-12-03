"""Channel filter presets and output rates shared by the receiver."""

AUDIO_RATE = 48_000
WIDE_IQ_RATE = 480_000
DAB_IQ_RATE = 2_048_000
DAB_FILTER = 1_640_000
DAB_MODES = ("dab", "iq_dab")
IQ_RATES = {"iq": AUDIO_RATE, "iq_wide": WIDE_IQ_RATE, "iq_dab": DAB_IQ_RATE}
AIRBAND_RANGE = (117_975_000, 137_000_000)
AIRBAND_SPACING = 25_000 / 3
BROADCAST_FM_MODES = ("wfm", "wfm_stereo")
CHANNEL_MODES = {
    "usb": {"default": 2_700, "min": 500, "max": 4_000},
    "lsb": {"default": 2_700, "min": 500, "max": 4_000},
    "am": {"default": 10_000, "min": 3_000, "max": 20_000},
    "acars": {"default": 10_000, "min": 8_000, "max": 20_000},
    "pager": {"default": 20_000, "min": 10_000, "max": 25_000},
    "telemetry": {"default": 20_000, "min": 10_000, "max": 25_000},
    "vhf_qpsk": {"default": 12_500, "min": 12_500, "max": 25_000},
    "iq": {"default": 25_000, "min": 1_000, "max": 40_000},
    "iq_wide": {"default": 320_000, "min": 280_000, "max": 400_000},
    "iq_dab": {"default": DAB_FILTER, "min": DAB_FILTER, "max": DAB_FILTER},
    "dab": {"default": DAB_FILTER, "min": DAB_FILTER, "max": DAB_FILTER},
    "nfm": {"default": 12_500, "min": 8_000, "max": 30_000},
    "wfm": {"default": 200_000, "min": 140_000, "max": 240_000},
    "wfm_stereo": {"default": 220_000, "min": 160_000, "max": 300_000},
}
