"""Minute-by-minute peak increases in the recorded frequency bins."""
import math
import os
import struct
from pathlib import Path

import numpy as np

from .sweep_plan import HIGH, LOW

MINUTE_MS = 60_000
STRIDES = (1, 16, 256)
MISSING = 65_535
EVENT = np.dtype([('rise', 'u1'), ('offset', '<u2')])
HEADER = struct.Struct('<I')


def summarize(segment, captures, read, stopped):
    """The first capture can be the preceding minute's final baseline sweep."""
    count = captures[-1][3]
    result = np.zeros(count, dtype=EVENT)
    result['offset'].fill(MISSING)
    delta = np.empty(count, dtype=np.int16)
    previous = None
    for row in captures:
        if stopped.is_set():
            return None
        timestamp, minute, _, bins, duration, _ = row
        values = read(row)
        if minute == segment and bins == count:
            offset = timestamp - minute * MINUTE_MS
            valid = values != 0
            if previous is not None and values.size == previous.size and timestamp - last <= max(1000, duration * 2500):
                np.subtract(values, previous, out=delta, dtype=np.int16)
                improved = (delta > result['rise']) & (previous != 0)
                np.copyto(result['rise'], delta, where=improved, casting='unsafe')
            else:
                improved = False
            np.copyto(result['offset'], offset, where=improved | (valid & (result['offset'] == MISSING)))
        previous = values
        last = timestamp
    # Rank by rise, then by earliest observation. Missing bins have rank zero.
    rank = (result['rise'].astype(np.uint32) << 16) + (MISSING - result['offset'])
    levels = [result]
    for stride in STRIDES[1:]:
        starts = np.arange(0, count, stride)
        indices = starts + rank.reshape(-1, stride).argmax(axis=1)
        levels.append(result[indices])
    return HEADER.pack(count) + b''.join(level.tobytes() for level in levels)


def exact_groups(first, last):
    """Use coarse bins only for groups wholly within the requested band."""
    ranges = [(first, last)]
    for stride in reversed(STRIDES):
        edges = []
        for low, high in ranges:
            start, end = (low + stride - 1) // stride, high // stride
            if start < end:
                yield stride, start, end
                edges.extend((edge for edge in ((low, start * stride), (end * stride, high)) if edge[0] < edge[1]))
            else:
                edges.append((low, high))
        ranges = edges


class ActivityIndex:
    def __init__(self, archive_directory):
        self.directory = Path(archive_directory) / 'activity-v1'
        self.directory.mkdir(exist_ok=True)
        self.sizes = {}
        for file in self.directory.glob('*.activity'):
            if file.stem.isascii() and file.stem.isdigit() and str(int(file.stem)) == file.stem:
                self.sizes[int(file.stem)] = file.stat().st_size
        self.bytes = sum(self.sizes.values())

    def path(self, segment):
        return self.directory / f'{segment}.activity'

    def remove(self, segment):
        if segment in self.sizes:
            self.path(segment).unlink(missing_ok=True)
            self.bytes -= self.sizes.pop(segment)

    def save(self, segment, data):
        target = self.path(segment)
        staged = target.with_suffix('.building')
        staged.write_bytes(data)
        staged.replace(target)
        self.bytes += len(data) - self.sizes.get(segment, 0)
        self.sizes[segment] = len(data)

    def peak(self, segment, low, high):
        with self.path(segment).open('rb') as file:
            count, = HEADER.unpack(file.read(HEADER.size))
            scale = count / (HIGH - LOW)
            first = math.floor((low - LOW) * scale)
            last = min(count, math.ceil((high - LOW) * scale))
            levels = {stride: HEADER.size + EVENT.itemsize * sum(count // finer for finer in STRIDES if finer < stride)
                      for stride in STRIDES}
            best = None
            for stride, start, end in exact_groups(first, last):
                size = (end - start) * EVENT.itemsize
                data = os.pread(file.fileno(), size, levels[stride] + start * EVENT.itemsize)
                if len(data) != size:
                    raise OSError('Incomplete archive activity index')
                events = np.frombuffer(data, dtype=EVENT)
                rise = int(events['rise'].max())
                offset = int(events['offset'][events['rise'] == rise].min())
                if offset != MISSING and (best is None or (rise, -offset) > (best[0], -best[1])):
                    best = (rise, offset)
        if best is not None:
            return [segment * MINUTE_MS, best[0], segment * MINUTE_MS + best[1]]
