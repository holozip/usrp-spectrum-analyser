import json
import os
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np

from spectrum.backend.spectrum_archive import POWER_OFFSET, SpectrumArchive
from spectrum.backend.archive_activity import MINUTE_MS
from spectrum.backend.sweep_plan import DETAIL_BINS, DETAIL_WIDTH, HIGH, LOW


def decode(packet):
    length, = struct.unpack_from('<I', packet)
    header = json.loads(packet[4:4 + length])
    values = np.frombuffer(packet, np.uint8, offset=4 + length)
    trace = values[:header['trace_count']]
    return header, trace, values[trace.size:].reshape(header['rows'], header['width'])


class SpectrumArchiveTest(unittest.TestCase):
    def test_activity_selects_the_exact_sweep_in_band_and_ignores_gaps(self):
        start = (SpectrumArchive.now() // MINUTE_MS - 3) * MINUTE_MS
        count = 512
        step = (HIGH - LOW) / count
        floor = np.full(count, -100, dtype='<f4')
        first = floor.copy()
        first[120] = -65
        adjoining = floor.copy()
        adjoining[121] = -10  # Deliberately inside the same coarse activity group.
        with tempfile.TemporaryDirectory() as directory, patch('spectrum.backend.spectrum_archive.shutil.disk_usage') as disk_usage:
            disk_usage.return_value.free = 10 << 30
            archive = SpectrumArchive(directory, 24, 10 << 20)
            try:
                archive.append(start - 500, floor.tobytes(), 1, 208)
                archive.append(start + 200, first.tobytes(), 1, 208)
                archive.append(start + 900, adjoining.tobytes(), 1, 208)
                archive.append(start + MINUTE_MS, adjoining.tobytes(), 1, 208)
                for minute in (start // MINUTE_MS, start // MINUTE_MS + 1):
                    self.assertTrue(archive.index_minute(minute))
                band_low = LOW + 120.1 * step
                band_high = LOW + 120.9 * step
                activity = archive.activity_overview(band_low, band_high)['points']
                self.assertIn([start, 35, start + 200], activity)
                self.assertIn([start + MINUTE_MS, 0, start + MINUTE_MS], activity)
                self.assertIn([start, 90, start + 900], archive.activity_overview(LOW, HIGH)['points'])
            finally:
                archive.close()
            reopened = SpectrumArchive(directory, 24, 10 << 20)
            try:
                self.assertIn([start, 35, start + 200], reopened.activity_overview(band_low, band_high)['points'])
            finally:
                reopened.close()

    def test_native_detail_survives_restart_at_both_ends_of_a_full_band_sweep(self):
        with tempfile.TemporaryDirectory() as directory:
            timestamp = SpectrumArchive.now() - 11 * 3_600_000
            values = np.full(DETAIL_BINS, -100, dtype='<f4')
            for index in (27, DETAIL_BINS - 100):
                values[index:index + 3] = [-28, -80, -52]
            values[10] = -np.inf
            with patch('spectrum.backend.spectrum_archive.shutil.disk_usage') as disk_usage:
                disk_usage.return_value.free = 10 << 30
                archive = SpectrumArchive(directory, 12, 10 << 20)
                try:
                    archive.append(timestamp, values.tobytes(), 1, 208)
                    archive.append(timestamp + 1000, values.tobytes(), 1, 208)
                finally:
                    archive.close()

            archive = SpectrumArchive(directory, 12, 10 << 20)
            try:
                self.assertEqual(archive.bounds()['first'], timestamp)
                read_sizes = []
                pread = os.pread

                def track_read(descriptor, length, offset):
                    if threading.current_thread() is threading.main_thread():
                        read_sizes.append(length)
                    return pread(descriptor, length, offset)

                with patch('spectrum.backend.spectrum_archive.os.pread', side_effect=track_read):
                    for index in (27, DETAIL_BINS - 100):
                        low = LOW + (index - 5) * DETAIL_WIDTH
                        high = LOW + (index + 10) * DETAIL_WIDTH
                        header, trace, waterfall = decode(archive.view(timestamp + 900, low, high, 16, 100))
                        self.assertEqual(header['time'], timestamp + 1000)
                        self.assertEqual(header['previous'], timestamp)
                        self.assertAlmostEqual(header['trace_step'], DETAIL_WIDTH)
                        native_index = round((LOW + index * DETAIL_WIDTH - header['trace_low']) / DETAIL_WIDTH)
                        np.testing.assert_array_equal(trace[native_index:native_index + 3],
                                                      np.array([-28, -80, -52]) + POWER_OFFSET)
                        self.assertEqual(waterfall.shape, (2, 100))
                        self.assertEqual(waterfall[0].max(), -28 + POWER_OFFSET)
                self.assertLess(sum(read_sizes), 1024)
            finally:
                archive.close()

    def test_disk_limit_expires_whole_segments_and_breaks_waterfall_at_gaps(self):
        values = np.full(256, -80, dtype='<f4').tobytes()
        timestamp = SpectrumArchive.now() // 60_000 * 60_000 - 180_000
        with tempfile.TemporaryDirectory() as directory, patch('spectrum.backend.spectrum_archive.shutil.disk_usage') as disk_usage:
            disk_usage.return_value.free = 10 << 30
            archive = SpectrumArchive(directory, 12, 600)
            try:
                for offset in (0, 60_000, 120_000):
                    archive.append(timestamp + offset, values, 1, 208)
                self.assertEqual(archive.bounds()['first'], timestamp + 60_000)
                self.assertLessEqual(archive.bounds()['bytes'], 600)
                header, _, waterfall = decode(archive.view(timestamp + 120_000, LOW, HIGH, 32, 100))
                self.assertEqual(header['previous'], timestamp + 60_000)
                self.assertEqual(waterfall.shape, (1, 100))
            finally:
                archive.close()
