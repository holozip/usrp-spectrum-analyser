import unittest
from types import SimpleNamespace

from src.spectrum.backend.transcription import CLEAR_CONFIDENCE, transcript_candidate


class TranscriptCandidateTests(unittest.TestCase):
    def test_accepts_plausible_quiet_words_and_labels_partial_results(self):
        quiet = SimpleNamespace(text="  Roger.  ", probability=0.43)
        clear = SimpleNamespace(text="Contact tower.", probability=0.75)
        rejected = SimpleNamespace(text="Something garbled", probability=0.22)
        self.assertEqual(transcript_candidate([quiet], 0.4), (0.43, "Roger."))
        self.assertEqual(transcript_candidate([clear], 1.2), (0.75, "Contact tower."))
        confidence, text = transcript_candidate([clear, rejected], 2.5)
        self.assertEqual(text, "Contact tower.")
        self.assertLess(confidence, CLEAR_CONFIDENCE)

    def test_rejects_high_confidence_repetition_and_non_speech(self):
        repeated = SimpleNamespace(text=" ".join(["nine"] * 100), probability=0.95)
        within_rate = SimpleNamespace(text=" ".join(["roger"] * 16), probability=0.85)
        noise = SimpleNamespace(text="[Radio noise]", probability=0.99)
        self.assertEqual(transcript_candidate([repeated], 2.7), (0, ""))
        self.assertEqual(transcript_candidate([within_rate], 5), (0, ""))
        self.assertEqual(transcript_candidate([noise], 4), (0, ""))
