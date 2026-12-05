"""Rolling full-band power archive with bounded, frequency-sliced reads."""
import fcntl
import json
import math
import os
import queue
import shutil
import sqlite3
import struct
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from .archive_activity import ActivityIndex, MINUTE_MS, STRIDES, summarize
from .sweep_plan import HIGH, LOW

POWER_OFFSET = 201


class SpectrumArchive:
    def __init__(self, directory, hours, max_bytes):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.duration_ms = int(hours * 3_600_000)
        self.max_bytes = max_bytes
        self.lockfile = (self.directory / 'writer.lock').open('a')
        self.lock = threading.Lock()
        self.pending = queue.Queue(maxsize=4)
        self.dropped = 0
        self.error = None
        self.stopped = threading.Event()
        try:
            fcntl.flock(self.lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(self.directory / 'index.sqlite3', check_same_thread=False)
        except (OSError, sqlite3.Error):
            self.lockfile.close()
            raise
        try:
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('''CREATE TABLE IF NOT EXISTS sweeps (
                time INTEGER PRIMARY KEY, segment INTEGER NOT NULL, offset INTEGER NOT NULL,
                bins INTEGER NOT NULL, duration REAL NOT NULL, hops INTEGER NOT NULL)''')
            self.db.execute('CREATE INDEX IF NOT EXISTS sweep_segment ON sweeps(segment)')
            self.db.commit()
            self.segments = {}
            for path in self.directory.glob('sweep-*.power'):
                key = path.stem.removeprefix('sweep-')
                if key.isascii() and key.isdigit() and str(int(key)) == key:
                    self.segments[int(key)] = path.stat().st_size
            self.bytes = sum(self.segments.values())
            self.activity = ActivityIndex(self.directory)
            for segment in self.activity.sizes.keys() - self.segments.keys():
                self.activity.remove(segment)
            self.prune(self.now())
        except (OSError, sqlite3.Error):
            self.db.close()
            self.lockfile.close()
            raise
        self.worker = threading.Thread(target=self.record, daemon=True)
        self.worker.start()
        self.indexer = threading.Thread(target=self.index_activity, daemon=True)
        self.indexer.start()

    @staticmethod
    def now():
        return time.time_ns() // 1_000_000

    def segment_path(self, segment):
        return self.directory / f'sweep-{segment}.power'

    def submit(self, frame):
        if self.stopped.is_set() or frame['low'] != LOW or frame['high'] != HIGH or frame['continuous']:
            return
        try:
            self.pending.put_nowait((self.now(), frame['detail'], frame['seconds'], frame['hops']))
        except queue.Full:
            self.dropped += 1

    def prune(self, now, incoming=0):
        with self.db:
            self.db.execute('DELETE FROM sweeps WHERE time < ?', (now - self.duration_ms,))
        for segment in sorted(self.segments):
            if ((segment + 1) * MINUTE_MS >= now - self.duration_ms
                    and self.bytes + self.activity.bytes + incoming <= self.max_bytes):
                break
            with self.db:
                self.db.execute('DELETE FROM sweeps WHERE segment = ?', (segment,))
            self.segment_path(segment).unlink(missing_ok=True)
            self.bytes -= self.segments.pop(segment)
            self.activity.remove(segment)

    def record(self):
        while not self.stopped.is_set() or not self.pending.empty():
            try:
                sample = self.pending.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self.append(*sample)
                self.error = None
            except (OSError, ValueError, sqlite3.Error):
                self.error = 'Could not write the spectrum archive'
                self.dropped += 1

    def append(self, timestamp, detail, duration, hops):
        values = np.frombuffer(detail, dtype='<f4')
        if not values.size or values.size % STRIDES[-1]:
            raise ValueError('Unexpected full-band sweep grid')
        packed = np.zeros(values.size, dtype=np.uint8)
        measured = np.isfinite(values)
        packed[measured] = np.clip(np.round(values[measured]) + POWER_OFFSET, 1, 255)
        levels = [packed, *(packed.reshape(-1, stride).max(axis=1) for stride in STRIDES[1:])]
        size = sum(level.size for level in levels)
        if size > self.max_bytes:
            raise ValueError('Archive cannot hold one sweep')
        with self.lock:
            self.prune(timestamp, size)
            if shutil.disk_usage(self.directory).free < size + (1 << 30):
                raise OSError('Spectrum archive needs 1 GiB of free disk space')
            while self.db.execute('SELECT 1 FROM sweeps WHERE time = ?', (timestamp,)).fetchone():
                timestamp += 1
            segment = timestamp // MINUTE_MS
            path = self.segment_path(segment)
            offset = self.segments.get(segment, 0)
            with path.open('a+b') as file:
                file.truncate(offset)
                try:
                    for level in levels:
                        file.write(level)
                    file.flush()
                    getattr(os, 'fdatasync', os.fsync)(file.fileno())
                    with self.db:
                        self.db.execute('INSERT INTO sweeps VALUES (?, ?, ?, ?, ?, ?)',
                                        (timestamp, segment, offset, values.size, duration, hops))
                except (OSError, sqlite3.Error):
                    file.truncate(offset)
                    raise
            self.segments[segment] = offset + size
            self.bytes += size

    def bounds(self):
        with self.lock:
            first = self.db.execute('SELECT time FROM sweeps ORDER BY time LIMIT 1').fetchone()
            last = self.db.execute('SELECT time, bins FROM sweeps ORDER BY time DESC LIMIT 1').fetchone()
            size = self.bytes + self.activity.bytes
        return {'first': first[0] if first else None, 'last': last[0] if last else None,
                'bin_hz': (HIGH - LOW) / last[1] if last else None,
                'bytes': size, 'limit': self.max_bytes, 'dropped': self.dropped, 'error': self.error}

    def index_activity(self):
        failed = set()
        while not self.stopped.is_set():
            with self.lock:
                closed = self.now() // MINUTE_MS
                recorded = [number for number in self.segments if number < closed and number not in failed]
                newest = max(recorded, default=None)
                missing = [number for number in recorded if number not in self.activity.sizes]
                # Index new minutes promptly and fill older coverage at spaced intervals first.
                segment = newest if newest in missing else max(missing, key=lambda number: (number & -number, number), default=None)
            if segment is None or self.pending.qsize() > 1:
                self.stopped.wait(2)
                continue
            try:
                if not self.index_minute(segment):
                    self.stopped.wait(2)
            except (OSError, ValueError, sqlite3.Error):
                failed.add(segment)

    def index_minute(self, segment):
        with ExitStack() as files:
            with self.lock:
                rows = self.db.execute('SELECT * FROM sweeps WHERE segment = ? ORDER BY time', (segment,)).fetchall()
                if not rows:
                    raise ValueError('No recorded sweeps in this segment')
                previous = self.db.execute('SELECT * FROM sweeps WHERE time < ? ORDER BY time DESC LIMIT 1',
                                           (rows[0][0],)).fetchone()
                if previous and previous[1] == segment - 1:
                    rows.insert(0, previous)
                handles = {minute: files.enter_context(self.segment_path(minute).open('rb'))
                           for minute in {row[1] for row in rows}}

            def read(row):
                _, minute, offset, count, _, _ = row
                packed = os.pread(handles[minute].fileno(), count, offset)
                if len(packed) != count:
                    raise OSError('Incomplete spectrum archive row')
                return np.frombuffer(packed, dtype=np.uint8)

            data = summarize(segment, rows, read, self.stopped)
        if data is not None and not self.stopped.is_set():
            with self.lock:
                if (segment in self.segments and self.bytes + self.activity.bytes + len(data) <= self.max_bytes
                        and shutil.disk_usage(self.directory).free >= len(data) + (1 << 30)):
                    self.activity.save(segment, data)
                    return True
        return False

    def activity_overview(self, low, high):
        with self.lock:
            first = self.db.execute('SELECT time FROM sweeps ORDER BY time LIMIT 1').fetchone()
            last = self.db.execute('SELECT time FROM sweeps ORDER BY time DESC LIMIT 1').fetchone()
            if first is None:
                return {'points': [], 'pending': 0}
            closed = self.now() // MINUTE_MS
            valid = [number for number in self.segments
                     if first[0] // MINUTE_MS <= number <= last[0] // MINUTE_MS and number < closed]
            available = sorted(number for number in valid if number in self.activity.sizes)
        points = []
        for segment in available:
            try:
                point = self.activity.peak(segment, low, high)
            except FileNotFoundError:
                continue  # Retention can remove a minute concurrently.
            if point and first[0] <= point[2] <= last[0]:
                points.append(point)
        return {'points': points, 'pending': len(valid) - len(available)}

    @staticmethod
    def bins(file, row, low, high, target):
        _, _, offset, count, _, _ = row
        span = (high - low) * count / (HIGH - LOW)
        stride = max(stride for stride in STRIDES if stride <= max(1, span / target))
        start = offset + sum(count // finer for finer in STRIDES if finer < stride)
        step = (HIGH - LOW) * stride / count
        first = max(0, math.floor((low - LOW) / step))
        last = min(count // stride, math.ceil((high - LOW) / step))
        data = os.pread(file.fileno(), last - first, start + first)
        if len(data) != last - first:
            raise OSError('Incomplete spectrum archive row')
        return np.frombuffer(data, dtype=np.uint8), LOW + first * step, step

    @classmethod
    def raster(cls, file, row, edges):
        samples, low, step = cls.bins(file, row, edges[0], edges[-1], len(edges) - 1)
        indices = np.clip(np.floor((edges[:-1] - low) / step).astype(np.int64), 0, len(samples) - 1)
        # Repeated indices represent adjacent pixels inside one captured bin.
        stops = np.clip(np.ceil((edges[1:] - low) / step).astype(np.int64), indices + 1, len(samples))
        powers = np.zeros(len(indices), dtype=np.uint8)
        for delta in range(int(np.max(stops - indices))):
            active = indices + delta < stops
            powers[active] = np.maximum(powers[active], samples[indices[active] + delta])
        return powers

    def view(self, timestamp, low, high, rows, width):
        with ExitStack() as files:
            with self.lock:
                before = self.db.execute('SELECT * FROM sweeps WHERE time <= ? ORDER BY time DESC LIMIT 1',
                                         (timestamp,)).fetchone()
                after = self.db.execute('SELECT * FROM sweeps WHERE time > ? ORDER BY time LIMIT 1',
                                        (timestamp,)).fetchone()
                selected = min((row for row in (before, after) if row is not None),
                               key=lambda row: abs(row[0] - timestamp), default=None)
                if selected is None:
                    return None
                previous = self.db.execute('SELECT time FROM sweeps WHERE time < ? ORDER BY time DESC LIMIT 1',
                                           (selected[0],)).fetchone()
                following = self.db.execute('SELECT time FROM sweeps WHERE time > ? ORDER BY time LIMIT 1',
                                            (selected[0],)).fetchone()
                captures = self.db.execute('SELECT * FROM sweeps WHERE time <= ? ORDER BY time DESC LIMIT ?',
                                           (selected[0], rows)).fetchall()
                continuous = captures[:1]
                for row in captures[1:]:
                    newer = continuous[-1]
                    if newer[0] - row[0] > max(1000, newer[4] * 2500):
                        break
                    continuous.append(row)
                handles = {segment: files.enter_context(self.segment_path(segment).open('rb'))
                           for segment in {row[1] for row in continuous}}

            samples, first_hz, step = self.bins(handles[selected[1]], selected, low, high, 4096)
            edges = np.linspace(low, high, width + 1)
            waterfall = b''.join(self.raster(handles[row[1]], row, edges).tobytes() for row in continuous)
            header = json.dumps({'time': selected[0], 'previous': previous[0] if previous else None,
                                 'next': following[0] if following else None, 'seconds': selected[4],
                                 'hops': selected[5], 'bin_hz': (HIGH - LOW) / selected[3],
                                 'trace_low': first_hz, 'trace_step': step, 'trace_count': samples.size,
                                 'rows': len(continuous), 'width': width}).encode()
            return struct.pack('<I', len(header)) + header + samples.tobytes() + waterfall

    def close(self):
        self.stopped.set()
        self.worker.join()
        self.indexer.join()
        with self.lock:
            self.db.close()
            self.lockfile.close()
