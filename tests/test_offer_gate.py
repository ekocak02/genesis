"""The Offer gate must reject incomplete or unsuccessful test runs."""
import io
import unittest

from scripts.check_offer import REQUIRED_IDS, run_gate


def named_case(name, outcome="success"):
    # Synthetic names avoid running the Offer pipeline in the gate unit tests.
    class NamedCase(unittest.TestCase):
        def id(self):
            return name

        def runTest(self):
            if outcome == "skip":
                self.skipTest("dependency unavailable")
            if outcome == "failure":
                self.fail("case failed")

    return NamedCase()


class OfferGate(unittest.TestCase):
    def check(self, cases, expected):
        stream = io.StringIO()
        self.assertEqual(run_gate(unittest.TestSuite(cases), stream=stream), expected,
                         stream.getvalue())
        return stream.getvalue()

    def test_all_required_ids_pass(self):
        self.assertEqual(len(REQUIRED_IDS), 43)
        self.assertEqual(len(set(REQUIRED_IDS)), 43)
        self.check([named_case(name) for name in REQUIRED_IDS], True)

    def test_missing_required_id_rejected(self):
        log = self.check([named_case(name) for name in REQUIRED_IDS[:-1]], False)
        self.assertIn(REQUIRED_IDS[-1], log)

    def test_replacement_with_same_total_rejected(self):
        cases = [named_case(name) for name in REQUIRED_IDS[:-1]]
        cases.append(named_case("test_offer.Offer.test_unrelated"))
        log = self.check(cases, False)
        self.assertIn(REQUIRED_IDS[-1], log)
        self.assertIn("test_offer.Offer.test_unrelated", log)

    def test_duplicate_with_same_total_rejected(self):
        cases = [named_case(name) for name in REQUIRED_IDS[:-1]]
        cases.append(named_case(REQUIRED_IDS[0]))
        self.check(cases, False)

    def test_extra_id_rejected(self):
        cases = [named_case(name) for name in REQUIRED_IDS]
        cases.append(named_case("test_offer.Offer.test_unrelated"))
        self.check(cases, False)

    def test_required_skip_rejected(self):
        cases = [named_case(name) for name in REQUIRED_IDS[:-1]]
        cases.append(named_case(REQUIRED_IDS[-1], "skip"))
        self.check(cases, False)

    def test_required_failure_rejected(self):
        cases = [named_case(name) for name in REQUIRED_IDS[:-1]]
        cases.append(named_case(REQUIRED_IDS[-1], "failure"))
        self.check(cases, False)
