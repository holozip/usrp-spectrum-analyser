import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

from src.spectrum.backend.dashboard_http import DashboardHandler
from src.spectrum.backend.fpga_sweep import BandSweep
from src.spectrum.backend.sweep import Sweep
from src.spectrum.backend.sweep_plan import FFT_SIZE, HIGH, LOW, continuous_plan, fixed_tuning_spans


class FpgaSweepTests(unittest.TestCase):
    @patch("src.spectrum.backend.fpga_sweep.FastLock")
    def test_reduced_clock_uses_uhd_polling_and_return_to_base_checks_mailbox_again(self, fast_lock):
        receiver = Mock(rate=56e6, bandwidth=56e6, base_clock=56e6, master_clock=56e6)
        receiver.tune.side_effect = lambda center: center

        def change_clock(clock, _rate):
            receiver.master_clock = clock

        receiver.change_clock.side_effect = change_clock
        control = fast_lock.return_value
        control.calibration_status.side_effect = [(7, 0, False), (0, 0, False), (1, 4_664_000, False)]
        sweep = BandSweep(receiver, np.array([290e6]))
        operations = Mock()
        operations.attach_mock(receiver, "receiver")
        operations.attach_mock(control, "control")

        sweep.change_clock(40e6, 40e6)
        self.assertEqual(sweep.tune_continuous(290e6), 290e6)
        sweep.change_clock(48e6, 48e6)
        sweep.change_clock(56e6, 28e6)
        self.assertEqual(sweep.tune_continuous(300e6), 300e6)

        self.assertEqual(operations.mock_calls, [
            call.control.leave(), call.control.calibration_polling(False), call.receiver.change_clock(40e6, 40e6),
            call.control.leave(), call.receiver.tune(290e6),
            call.control.leave(), call.receiver.change_clock(48e6, 48e6),
            call.control.leave(), call.receiver.change_clock(56e6, 28e6),
            call.control.calibration_polling(True), call.control.calibration_status(),
            call.control.leave(), call.receiver.tune(300e6), call.control.calibration_status(),
        ])
        self.assertEqual(sweep.calibration_count, 1)

    @patch("src.spectrum.backend.fpga_sweep.FastLock")
    def test_base_clock_reports_a_firmware_calibration_timeout(self, fast_lock):
        receiver = Mock(rate=56e6, bandwidth=56e6, base_clock=56e6, master_clock=56e6)
        receiver.tune.side_effect = lambda center: center
        fast_lock.return_value.calibration_status.side_effect = [(0, 0, False), (1, 5_000_000, True)]
        sweep = BandSweep(receiver, np.array([290e6]))
        with self.assertRaisesRegex(RuntimeError, r"timed out after 50\.00 ms at 290\.000 MHz"):
            sweep.tune_continuous(290e6)


class ContinuousSweepTests(unittest.TestCase):
    @patch("src.spectrum.backend.sweep.threading.Thread")
    @patch("src.spectrum.backend.sweep.ChannelTap")
    def test_waterfall_keeps_a_short_burst_through_a_skipped_update(self, _tap, _thread):
        sweep = Sweep(SimpleNamespace(demo=False, gain=35, antenna="A:RX2", averages=8, fpga_band_sweep=None))
        radio = Mock(rate=56e6, base_clock=56e6, master_clock=56e6, stream_bandwidth=56e6, overload=None)
        focus = (LOW, LOW + 36e6)
        plan = continuous_plan(focus, 56e6, 56e6, 56e6)
        radio.tune.return_value = plan.center
        quiet = np.full(plan.fft_size, 1e-9)
        burst = quiet.copy()
        peak_bin = plan.fft_size // 2 + 10
        burst[peak_bin] = 1e-3

        def capture(measurements, times):
            radio.spectrum.side_effect = measurements
            sweep.focus = focus

            def receive(*_args, **_kwargs):
                if radio.receive.call_count == len(times):
                    sweep.focus = None
                return True

            radio.receive.reset_mock(side_effect=True)
            radio.receive.side_effect = receive
            with patch("src.spectrum.backend.sweep.time.perf_counter", side_effect=times):
                sweep.continuous(radio, focus, plan, 35, 8, "A:RX2")

        def request_detail(frame, query):
            handler = Mock(path=f"/api/detail/{frame}?{query}", receiver_state=sweep)
            DashboardHandler.serve_detail(handler)
            handler.reply.assert_called_once()
            return np.frombuffer(handler.reply.call_args.args[1], dtype="<f4").reshape(-1, plan.fft_size)

        capture([quiet, burst, quiet, quiet], [1.00, 1.01, 1.05, 1.10])
        _, held, row = request_detail(2, "peaks=1&waterfall_after=1")
        np.testing.assert_allclose([held[peak_bin], row[peak_bin]], [-30, -30], atol=1e-4)
        latest, held, row = request_detail(3, "peaks=1&waterfall_after=1")
        np.testing.assert_allclose([latest[peak_bin], held[peak_bin], row[peak_bin]], [-90, -30, -30], atol=1e-4)
        _, _, row = request_detail(3, "peaks=1&waterfall_after=2")
        self.assertAlmostEqual(row[peak_bin], -90)
        self.assertEqual(len(request_detail(3, "peaks=1")), 2)

        capture([quiet], [2.00])
        _, _, row = request_detail(4, "peaks=1&waterfall_after=1")
        self.assertAlmostEqual(row[peak_bin], -90)

    def test_zoom_selects_the_sample_rate_and_fft_size_at_each_boundary(self):
        expected = (1e6, 1.1e6, 1.3e6, 1.6e6, 2e6, 2.6e6, 4e6, 8e6, 22e6, 28e6, 32e6, 36e6, 56e6)
        spans = fixed_tuning_spans(56e6, 56e6, 56e6)
        self.assertEqual(spans, expected)
        self.assertEqual(fixed_tuning_spans(56e6, 7e6, 56e6), (*expected[:7], 7e6))
        self.assertEqual(fixed_tuning_spans(56e6, 56e6, 60e6), (56e6,))
        self.assertEqual(fixed_tuning_spans(40e6, 40e6, 40e6), ())
        rates = [56e6 / divisor for divisor in (16, 14, 12, 10, 8, 6, 4, 2)] + [32e6]
        for limit, rate, next_rate in zip(spans[:8], rates[:-1], rates[1:], strict=True):
            with self.subTest(limit=limit):
                focus = (HIGH - 20e6 - limit, HIGH - 20e6)
                plan = continuous_plan(focus, 56e6, 56e6, 56e6)
                self.assertEqual(plan.rate, rate)
                self.assertEqual(plan.master_clock, 56e6)
                self.assertEqual(plan.fft_size, FFT_SIZE // 2 if rate == 3.5e6 else FFT_SIZE)
                self.assertIsNone(plan.grid)
                self.assertFalse(plan.full_window)
                self.assertGreaterEqual(focus[0] - plan.center, 0.05 * rate)
                self.assertLessEqual(focus[1] - plan.center, 0.35 * rate)
                wider = (focus[0] - 1, focus[1])
                self.assertEqual(continuous_plan(wider, 56e6, 56e6, 56e6).rate, next_rate)
        fine = continuous_plan((HIGH - 500e3, HIGH), 56e6, 56e6, 56e6)
        self.assertEqual(fine.fft_size, FFT_SIZE)

    def test_wide_fixed_tuning_uses_centered_capture_and_changes_clock_at_each_limit(self):
        cases = [(22e6, 32e6, 40e6), (28e6, 40e6, 48e6), (32e6, 48e6, 52e6), (36e6, 52e6, 56e6)]
        for span, clock, wider_clock in cases:
            with self.subTest(span=span):
                focus = (LOW, LOW + span)
                plan = continuous_plan(focus, 56e6, 56e6, 56e6)
                self.assertEqual((plan.rate, plan.master_clock), (clock, clock))
                self.assertTrue(plan.full_window)
                self.assertAlmostEqual(plan.center - clock / (2 * FFT_SIZE), sum(focus) / 2)
                wider = continuous_plan((LOW, LOW + span + 1), 56e6, 56e6, 56e6)
                self.assertEqual(wider.master_clock, wider_clock)

    @patch("src.spectrum.backend.sweep.threading.Thread")
    def test_each_new_focus_extends_settle_time_only_for_a_clock_change(self, _thread):
        sweep = Sweep(SimpleNamespace(demo=False, gain=35, antenna="A:RX2", averages=8, fpga_band_sweep=None))
        radio = SimpleNamespace(rate=56e6, base_clock=56e6, master_clock=56e6)
        with patch("src.spectrum.backend.sweep.time.monotonic", return_value=100):
            sweep.focus = (LOW, LOW + 36e6)
            self.assertTrue(sweep.clock_is_settling(radio, *sweep._focus_state))
        with patch("src.spectrum.backend.sweep.time.monotonic", return_value=100.20):
            sweep.focus = (LOW, LOW + 22e6)
        with patch("src.spectrum.backend.sweep.time.monotonic", return_value=100.31):
            sweep.focus = (LOW, LOW + 22e6)
            self.assertTrue(sweep.clock_is_settling(radio, *sweep._focus_state))
        with patch("src.spectrum.backend.sweep.time.monotonic", return_value=100.51):
            self.assertFalse(sweep.clock_is_settling(radio, *sweep._focus_state))
            sweep.focus = (LOW, LOW + 8e6)
            self.assertFalse(sweep.clock_is_settling(radio, *sweep._focus_state))

    def test_full_window_and_sweep_cutoff(self):
        plan = continuous_plan((LOW, LOW + 56e6), 56e6, 56e6, 56e6)
        self.assertTrue(plan.full_window)
        self.assertEqual(plan.rate, 56e6)
        self.assertIsNone(continuous_plan((LOW, LOW + 56e6 + 1), 56e6, 56e6, 56e6))
        self.assertIsNone(continuous_plan((LOW, LOW + 1e6), 40e6, 40e6, 40e6))

    @patch("src.spectrum.backend.sweep.threading.Thread")
    @patch("src.spectrum.backend.sweep.ChannelTap")
    def test_decimated_capture_publishes_native_bins_at_band_edges(self, tap, _thread):
        sweep = Sweep(SimpleNamespace(demo=False, gain=35, antenna="A:RX2", averages=8, fpga_band_sweep=None))
        radio = Mock(rate=56e6, base_clock=56e6, master_clock=56e6, stream_bandwidth=56e6, overload=None)

        def receive(*_args, **_kwargs):
            sweep.focus = None
            return True

        radio.receive.side_effect = receive
        for focus, group in (((LOW, LOW + 2.6e6), 4), ((HIGH - 500e3, HIGH), 1)):
            with self.subTest(focus=focus):
                plan = continuous_plan(focus, 56e6, 56e6, 56e6)
                width = plan.rate / plan.fft_size
                actual = plan.center + 0.25
                radio.tune.return_value = actual
                peak = round((sum(focus) / 2 - actual) / width) + plan.fft_size // 2
                power = np.full(plan.fft_size, 1e-9)
                power[peak] = 1e-3
                radio.spectrum.return_value = power
                sweep.focus = focus

                sweep.continuous(radio, focus, plan, 35, 8, "A:RX2")

                radio.set_stream_rate.assert_called_with(plan.rate)
                radio.set_fft_size.assert_called_with(plan.fft_size, 8)
                capture = tap.call_args.args[1]
                self.assertEqual(capture.rate_hz, plan.rate)
                self.assertLessEqual(capture.window[0], focus[0])
                self.assertGreaterEqual(capture.window[1], focus[1])
                frame = sweep.snapshot
                self.assertEqual(frame["rate_hz"], plan.rate)
                self.assertIsNone(frame["detail_offset"])
                self.assertLessEqual(frame["low"], focus[0])
                self.assertGreaterEqual(frame["high"], focus[1])
                detail = np.frombuffer(frame["detail"], dtype="<f4")
                self.assertEqual(len(frame["trace"]) * group, len(detail))
                frequency = frame["low"] + (np.argmax(detail) + 0.5) * width
                self.assertAlmostEqual(frequency, actual + (peak - plan.fft_size // 2) * width, places=5)
