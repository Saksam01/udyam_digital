"""The accuracy test must itself be trustworthy: repeatable, with no overlap between practice and final sets."""
from collections import Counter
import pytest

pytest.importorskip("PIL")
from evals.kyc import generate, run


def test_applicants_are_repeatable():
    assert generate.applicant("test", 7) == generate.applicant("test", 7)


def test_practice_and_final_sets_share_no_business():
    names = [{r["business_name"] for r in generate._pool(s)} for s in ("dev", "test")]
    assert names[0] and names[1] and not names[0] & names[1]


def test_with_perfect_reading_the_rules_approve_every_genuine_and_no_defective_applicant():
    seen = Counter()
    for i in range(400):
        a = generate.applicant("dev", i)
        seen[a["defect"]] += 1
        assert (run.rules_only(a) == "PASS") == (a["defect"] is None), (a["id"], a["defect"])
    assert set(seen) == {None, *generate.DEFECTS}


def test_scoring_is_strict_on_numbers_and_dates():
    assert run.same("legal_name", "NEHA KAUR (Prop Vindhya Tours)", "Neha Kaur (Prop. Vindhya Tours)")
    assert not run.same("gstin", "37IHKXV5167L1Z5", "37IHKXV5167L1ZS") and not run.same("bill_date", None, "2026-05-01")
