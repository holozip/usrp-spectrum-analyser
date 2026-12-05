import tempfile
import unittest
from pathlib import Path

import numpy as np

from src.spectrum.backend.bookmarks import BookmarkStore
from src.spectrum.backend.receiver import Demo
from src.spectrum.backend.survey import Survey, SurveyConflict
from src.spectrum.backend.survey_signal import Observation, Peak, choose_retunes, find_peaks, verify_peak


RF = 100_600_000
MIRROR = 99_400_000
WIDTH = 20_000


def peak(frequency, power):
    return Peak(frequency, WIDTH, power, power + 95)


def observe(lo, *signals, overload=False, dsp=0):
    return Observation(lo, dsp, lo - dsp, 4e6, 1_000, 40_000, 1.4e6, overload, signals)


class VerifyTests(unittest.TestCase):
    def test_wide_digital_channel_is_grouped_and_an_embedded_strong_carrier_survives(self):
        frequency = np.arange(8192) * 3500 + 200e6
        rng = np.random.default_rng(13)
        levels = rng.normal(-91, 0.7, len(frequency))
        channel = slice(2400, 2880)
        levels[channel] = rng.normal(-80, 3, 480)
        levels[2700:2703] = -56
        found = find_peaks(frequency, 10 ** (levels / 10), np.ones(len(frequency), dtype=bool), 13)
        self.assertEqual(len(found), 2)
        wide = next(peak for peak in found if peak.width_hz > 1e6)
        self.assertAlmostEqual(wide.frequency_hz, (frequency[2400] + frequency[2879]) / 2, delta=55_000)
        self.assertAlmostEqual(wide.width_hz, 1.68e6, delta=150_000)
        self.assertTrue(any(abs(peak.frequency_hz - frequency[2701]) < 3501 and peak.width_hz < 15e3 for peak in found))

    def test_rf_stays_put_while_the_mirror_follows_twice_the_lo_shift(self):
        rf, mirror = peak(RF, -38), peak(MIRROR, -70)
        a = observe(100e6, rf, mirror, dsp=15_000)
        b = observe(100.2e6, rf, peak(99.8e6, -70), dsp=-20_000)
        c = observe(100.1e6, rf, peak(99.6e6, -69))
        self.assertEqual(verify_peak(rf, a, [b, c])["frequency_hz"], RF)
        result = verify_peak(mirror, a, [b, c])
        self.assertEqual(result["state"], "mirror")
        self.assertEqual(result["parent_hz"], RF)
        self.assertEqual(result["observations"][1]["dsp_hz"], -20_000)

    def test_burst_absent_on_later_legs_is_unresolved_and_cannot_be_bookmarked(self):
        burst = peak(RF, -38)
        result = verify_peak(burst, observe(100e6, burst), [observe(100.2e6), observe(99.8e6)])
        self.assertEqual(result["state"], "unresolved")

    def test_two_clean_legs_recover_real_signal_under_an_image(self):
        rf, overlap = peak(RF, -38), peak(MIRROR, -65)
        b = observe(100.2e6, rf, peak(99.8e6, -70), overlap)
        c = observe(100.1e6, rf, peak(99.6e6, -69), overlap)
        result = verify_peak(overlap, observe(100e6, rf, overlap), [b, c])
        self.assertEqual(result["state"], "verified")
        self.assertEqual(result["clean_observations"], 2)

    def test_identical_lo_and_overloaded_leg_are_insufficient(self):
        rf = peak(RF, -38)
        result = verify_peak(rf, observe(100e6, rf), [observe(100e6, rf), observe(100.2e6, rf, overload=True)])
        self.assertEqual(result["state"], "unresolved")

    def test_band_edge_retunes_keep_the_candidate_away_from_dc(self):
        for frequency, anchor in [(70.01e6, 70.4e6), (5999.99e6, 5999.6e6)]:
            with self.subTest(frequency=frequency):
                centers = choose_retunes(frequency, WIDTH, observe(anchor))
                self.assertGreaterEqual(len(centers), 2)
                for center in centers:
                    self.assertLessEqual(70e6, center)
                    self.assertLessEqual(center, 6e9)
                    self.assertGreater(abs(frequency - center), 40_000 + WIDTH / 2)


class SurveyTests(unittest.TestCase):
    def setUp(self):
        self.receiver = Demo(56e6)
        self.receiver.random = np.random.default_rng(31)
        self.settings = {"demo": True, "gain": 35}

    def step(self, survey):
        survey.step(self.receiver, True, 8, survey.token)

    def finish(self, survey):
        for _ in range(800):
            if not survey.token:
                break
            self.step(survey)
        self.assertEqual(survey.status()["state"], "complete")

    def test_full_demo_checks_for_images_before_committing_bookmarks(self):
        bookmarks = BookmarkStore(":memory:")
        self.addCleanup(bookmarks.close)
        survey = Survey(bookmarks)
        survey.start({"save_bookmarks": True}, self.settings)
        self.finish(survey)
        report = survey.report()
        self.assertEqual(report["run"]["total_hops"], len(report["run"]["coverage"]))
        self.assertGreater(report["run"]["total_hops"], 200)
        self.assertGreater(max(hop["lo_hz"] for hop in report["run"]["coverage"]), 5.9e9)
        mirrors = [item for item in report["candidates"] if item["status"] == "mirror"]
        self.assertGreaterEqual(len(mirrors), 1)
        for mirror in mirrors:
            with self.assertRaises(SurveyConflict):
                survey.save(mirror["id"])
            self.assertNotIn("bookmark_id", mirror)
        saved = bookmarks.list()["bookmarks"]
        station = next(item for item in saved if abs(item["frequency_hz"] - 98.6e6) < 2e3)
        self.assertEqual(station["modulation"], "wfm_stereo")
        self.assertIn("RDS PI CAFE", station["notes"])
        self.assertEqual(len(saved), survey.status()["counts"]["verified"])

    def test_restart_resumes_persistent_coverage_and_repeated_save_reuses_bookmark(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bookmarks.sqlite3"
            store = BookmarkStore(path)
            survey = Survey(store)
            started = survey.start({"low_hz": 98e6, "high_hz": 99e6}, self.settings)
            self.step(survey)
            old_token = survey.token
            coverage = survey.status()["sampled_hops"]
            store.close()
            resumed_store = BookmarkStore(path)
            try:
                resumed = Survey(resumed_store)
                self.assertEqual(resumed.status()["state"], "paused")
                self.assertEqual(resumed.status()["sampled_hops"], coverage)
                with self.assertRaises(SurveyConflict):
                    resumed.resume({**self.settings, "gain": 38})
                self.assertEqual(resumed.resume(self.settings)["id"], started["id"])
                resumed.step(self.receiver, True, 8, old_token)
                self.assertEqual(resumed.status()["sampled_hops"], coverage)
                self.finish(resumed)
                verified = next(item for item in resumed.report()["candidates"] if item["status"] == "verified")
                self.assertEqual(resumed_store.list()["bookmarks"], [])
                first = resumed.save(verified["id"])["bookmark_id"]
                self.assertEqual(resumed.save(verified["id"])["bookmark_id"], first)
                self.assertEqual(resumed_store.list()["revision"], 1)
                resumed.queue_decoder(verified["id"], "wfm_stereo", None)
                self.assertEqual(resumed.status()["state"], "paused")
                resumed.resume(self.settings)
                self.finish(resumed)
                candidates = resumed.report(limit=1)
                self.assertIsNotNone(candidates["next_after"])
                self.assertEqual(candidates["candidates"][0]["decoder_trial"]["mode"], "wfm_stereo")
                self.assertEqual(resumed_store.list()["revision"], 1)
            finally:
                resumed_store.close()
