"""DAB+ superframe recovery and thin bindings to standard audio codecs."""
from ctypes import CDLL, POINTER, Structure, byref, c_char_p, c_int, c_long, c_size_t, c_uint, c_void_p
from functools import lru_cache

import numpy as np

from ..dsp import lowpass_resampler
from .fic import crc_ok


def signature(library, name, result, *args):
    func = getattr(library, name)
    func.argtypes = args
    func.restype = result
    return func


@lru_cache(maxsize=None)
def load(name):
    try:
        return CDLL(name)
    except OSError:
        return None


def available_codecs():
    return {"dab": bool(load("libmpg123.so.0")),
            "dab+": bool(load("libfdk-aac.so.2") and load("libfec.so.0"))}


def firecode(data):
    result = 0
    for byte in data:
        result ^= byte << 8
        for _ in range(8):
            result = ((result << 1) ^ (0x782f if result & 0x8000 else 0)) & 0xffff
    return result


class Superframes:
    def __init__(self, bitrate):
        library = load("libfec.so.0")
        initialize = signature(library, "init_rs_char", c_void_p, *([c_int] * 6))
        self.correct = signature(library, "decode_rs_char", c_int, c_void_p, c_void_p, c_void_p, c_int)
        self.free = signature(library, "free_rs_char", None, c_void_p)
        self.handle = initialize(8, 0x11d, 0, 1, 10, 135)
        if not self.handle:
            raise ValueError("Could not initialize DAB+ Reed–Solomon decoder")
        self.columns = bitrate // 8
        self.frames = []

    def close(self):
        if self.handle:
            self.free(self.handle)
            self.handle = None

    def push(self, frame):
        self.frames.append(frame)
        if len(self.frames) < 5:
            return None
        matrix = np.frombuffer(b"".join(self.frames), dtype=np.uint8).reshape(120, self.columns)
        words = matrix.T.copy()
        for column in words:
            self.correct(self.handle, column.ctypes.data, None, 0)
        superframe = words[:, :110].T.tobytes()
        if firecode(superframe[2:11]) != int.from_bytes(superframe[:2], "big"):
            self.frames.pop(0)
            return None
        flags = superframe[2]
        rate48, sbr, stereo, ps = (bool(flags & mask) for mask in (64, 32, 16, 8))
        count, first = {(False, True): (2, 5), (True, True): (3, 6),
                        (False, False): (4, 8), (True, False): (6, 11)}[rate48, sbr]
        positions = [first]
        offsets = int.from_bytes(superframe[3:first], "big")
        for index in range(count - 1):
            positions.append((offsets >> ((first - 3) * 8 - 12 * (index + 1))) & 0xfff)
        positions.append(len(superframe))
        if any(end - start <= 2 for start, end in zip(positions, positions[1:])):
            self.frames.pop(0)
            return None
        units = [superframe[start:end] for start, end in zip(positions, positions[1:])]
        valid = [unit[:-2] if crc_ok(unit) else None for unit in units]
        if not any(valid):
            self.frames.pop(0)
            return None
        self.frames.clear()
        return (rate48, sbr, stereo, ps), valid


def aac_config(rate48, sbr, stereo, ps):
    core_index = (6 if rate48 else 8) if sbr else (3 if rate48 else 5)
    output_index = 3 if rate48 else 5
    channel_config = 2 if stereo else 1
    if sbr:
        object_type = 29 if ps else 5
        flags = f"{object_type:05b}{core_index:04b}{channel_config:04b}{output_index:04b}{2:05b}100"
    else:
        flags = f"{2:05b}{core_index:04b}{channel_config:04b}100"
    flags += "0" * (-len(flags) % 8)
    return int(flags, 2).to_bytes(len(flags) // 8, "big")


class StreamInfo(Structure):
    _fields_ = [("rate", c_int), ("samples", c_int), ("channels", c_int)]


class AacDecoder:
    def __init__(self, config):
        library = load("libfdk-aac.so.2")
        open_decoder = signature(library, "aacDecoder_Open", c_void_p, c_int, c_uint)
        configure = signature(library, "aacDecoder_ConfigRaw", c_int, c_void_p, POINTER(c_char_p), POINTER(c_uint))
        self.free = signature(library, "aacDecoder_Close", None, c_void_p)
        self.fill = signature(library, "aacDecoder_Fill", c_int, c_void_p, POINTER(c_char_p), POINTER(c_uint),
                              POINTER(c_uint))
        self.decode = signature(library, "aacDecoder_DecodeFrame", c_int, c_void_p, c_void_p, c_int, c_uint)
        self.info = signature(library, "aacDecoder_GetStreamInfo", POINTER(StreamInfo), c_void_p)
        self.handle = open_decoder(0, 1)
        self.pcm = np.empty(16384, dtype=np.int16)
        if not self.handle or configure(self.handle, byref(c_char_p(config)), byref(c_uint(len(config)))):
            self.close()
            raise ValueError("Could not configure the DAB+ AAC decoder")

    def close(self):
        if self.handle:
            self.free(self.handle)
            self.handle = None

    def push(self, unit):
        if unit is not None:
            if self.fill(self.handle, byref(c_char_p(unit)), byref(c_uint(len(unit))), byref(c_uint(len(unit)))):
                return None
        if self.decode(self.handle, self.pcm.ctypes.data, len(self.pcm), 1 if unit is None else 0):
            return None
        info = self.info(self.handle).contents
        return self.pcm[:info.samples * info.channels].copy().reshape(-1, info.channels), info.rate


class Mp2Decoder:
    def __init__(self):
        library = load("libmpg123.so.0")
        initialize = signature(library, "mpg123_init", c_int)
        create = signature(library, "mpg123_new", c_void_p, c_char_p, c_void_p)
        open_feed = signature(library, "mpg123_open_feed", c_int, c_void_p)
        self.free = signature(library, "mpg123_delete", None, c_void_p)
        self.feed = signature(library, "mpg123_feed", c_int, c_void_p, c_char_p, c_size_t)
        self.read = signature(library, "mpg123_read", c_int, c_void_p, c_void_p, c_size_t, POINTER(c_size_t))
        self.format = signature(library, "mpg123_getformat", c_int, c_void_p, POINTER(c_long),
                                POINTER(c_int), POINTER(c_int))
        self.handle = None if initialize() else create(None, None)
        self.pcm = np.empty(8192, dtype=np.int16)
        self.rate, self.channels, self.encoding = c_long(), c_int(), c_int()
        if not self.handle or open_feed(self.handle):
            self.close()
            raise ValueError("Could not open the DAB MP2 decoder")

    def close(self):
        if self.handle:
            self.free(self.handle)
            self.handle = None

    def push(self, frame):
        if self.feed(self.handle, frame, len(frame)):
            return
        while True:
            size = c_size_t()
            status = self.read(self.handle, self.pcm.ctypes.data, self.pcm.nbytes, byref(size))
            if status == -11:
                self.format(self.handle, byref(self.rate), byref(self.channels), byref(self.encoding))
            if size.value and self.encoding.value == 0xd0 and self.channels.value in (1, 2):
                yield self.pcm[:size.value // 2].copy().reshape(-1, self.channels.value), self.rate.value
            if status not in (0, -11):
                break


class StereoPcm:
    """Adapt DAB audio to the dashboard rate, including AAC core-only output."""

    def __init__(self):
        self.rate = None
        self.filters = None

    def convert(self, samples, rate):
        if rate not in (16_000, 24_000, 32_000, 48_000):
            return b""
        if samples.shape[1] == 1:
            samples = np.repeat(samples, 2, axis=1)
        elif samples.shape[1] != 2:
            return b""
        if rate != self.rate:
            self.rate = rate
            self.filters = ([lowpass_resampler(rate, 48_000, rate * 0.44, rate * 0.1, np.float32)
                             for _ in range(2)] if rate != 48_000 else None)
        if self.filters:
            samples = np.stack([filt.process(samples[:, index].astype(np.float32))
                                for index, filt in enumerate(self.filters)], axis=1)
        return np.clip(samples, -32768, 32767).astype("<i2", copy=False).tobytes()
