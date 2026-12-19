"""Require the exact Offer acceptance cases to succeed in either profile."""
from collections import Counter
from pathlib import Path
import sys
import unittest


# Keep this reviewed list independent of discovery and shared by both CI profiles.
REQUIRED_IDS = (
    "test_offer.Offer.test_abandoned_dispatch_update",
    "test_offer.Offer.test_after_delivery",
    "test_offer.Offer.test_after_dispatch",
    "test_offer.Offer.test_after_final_checkpoint",
    "test_offer.Offer.test_after_guardian",
    "test_offer.Offer.test_after_hands",
    "test_offer.Offer.test_after_intent",
    "test_offer.Offer.test_after_receipt",
    "test_offer.Offer.test_checks_on_new_process",
    "test_offer.Offer.test_conflicting_receipt",
    "test_offer.Offer.test_conflicting_target",
    "test_offer.Offer.test_corrupt_status",
    "test_offer.Offer.test_damaged_host_journal",
    "test_offer.Offer.test_evidence",
    "test_offer.Offer.test_existing_receipt",
    "test_offer.Offer.test_failed_repair",
    "test_offer.Offer.test_false_success",
    "test_offer.Offer.test_final_checkpoint_changed_recipient",
    "test_offer.Offer.test_final_checkpoint_changed_reference",
    "test_offer.Offer.test_final_checkpoint_extra_revision",
    "test_offer.Offer.test_final_checkpoint_missing_proof",
    "test_offer.Offer.test_generation",
    "test_offer.Offer.test_grant_binds_exact_supported_cortex_version",
    "test_offer.Offer.test_grant_binds_exact_supported_hands_version",
    "test_offer.Offer.test_lost_core",
    "test_offer.Offer.test_mismatched_delivery",
    "test_offer.Offer.test_missing_delivery_intent",
    "test_offer.Offer.test_missing_status_and_candidate",
    "test_offer.Offer.test_no_repair_reset",
    "test_offer.Offer.test_no_replay_on_ambiguous_delivery",
    "test_offer.Offer.test_non_object_journal",
    "test_offer.Offer.test_other_job_evidence",
    "test_offer.Offer.test_output",
    "test_offer.Offer.test_prior_grant",
    "test_offer.Offer.test_receipt_with_changed_recipient",
    "test_offer.Offer.test_rejected_price_stays_rejected",
    "test_offer.Offer.test_repair_once",
    "test_offer.Offer.test_revoked",
    "test_offer.Offer.test_rolled_back_started",
    "test_offer.Offer.test_source",
    "test_offer.Offer.test_stale_pending",
    "test_offer.Offer.test_terminal_fault_is_visible_and_stable",
    "test_offer.Offer.test_truncated_observation",
    "test_offer.Offer.test_unsupported_cortex_version",
    "test_offer.Offer.test_unsupported_hands_version",
)


class OfferResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.successful_ids = Counter()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.successful_ids[test.id()] += 1


def run_gate(suite, stream=None):
    if stream is None:
        stream = sys.stderr
    result = unittest.TextTestRunner(
        stream=stream, verbosity=2, resultclass=OfferResult
    ).run(suite)
    expected = Counter(REQUIRED_IDS)
    missing = expected - result.successful_ids
    unexpected = result.successful_ids - expected
    print(f"tests={result.testsRun} successes={sum(result.successful_ids.values())} "
          f"required={len(REQUIRED_IDS)} skips={len(result.skipped)}", file=stream)
    if missing:
        print("Missing successful Offer IDs:", sorted(missing.elements()), file=stream)
    if unexpected:
        print("Unexpected successful Offer IDs:", sorted(unexpected.elements()), file=stream)
    return (result.wasSuccessful() and not result.skipped
            and result.testsRun == len(REQUIRED_IDS) and not missing and not unexpected)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    suite = unittest.defaultTestLoader.discover(str(root / "tests"), "test_offer.py")
    if not run_gate(suite):
        raise SystemExit("Offer requires every exact acceptance ID to pass with zero skips")
