"""The verdict rules around misreading: no rejection on one reading, and no approval from a wrong address."""
import copy
import pytest
from udyam import data_loader, kyc_engine, kyc_extract as KX, kyc_service


@pytest.fixture()
def good():
    fx = data_loader.fixtures()["K02"]
    docs = {}
    for t in ("gst", "udyam", "sig", "bill"):
        fields = {k: v for k, v in fx[t].items() if k != "image_quality"}
        docs[t] = {"ok": True, "doctype": t, "fields": fields, "quality": 1000.0, "slot": KX.DOC_SLOT[t], "conf": {f: 95 for f in fields}}
    return docs


def _verify(monkeypatch, first, second):
    calls = []

    def fake(files, keys, second_pass=False, **kw):
        again = kw.get("second", second_pass)
        calls.append(again)
        return {"docs": copy.deepcopy(second if again else first), "problems": []}
    monkeypatch.setattr(KX, "available", lambda: True)
    monkeypatch.setattr(KX, "process_many", fake)
    return kyc_service.verify_upload({d["slot"]: b"x" for d in first.values()}), calls


def _codes(res):
    return {f["code"] for f in res["raw_findings"]}


def test_clean_documents_are_read_once(monkeypatch, good):
    res, calls = _verify(monkeypatch, good, good)
    assert res["verdict"] == "PASS" and calls == [False]


def test_one_misread_name_does_not_turn_a_customer_away(monkeypatch, good):
    bad = copy.deepcopy(good)
    bad["sig"]["fields"]["name"] = "Jo5e p"
    res, calls = _verify(monkeypatch, bad, good)
    assert res["verdict"] == "PASS" and calls == [False, True]


def test_rejection_stands_when_both_readings_agree(monkeypatch, good):
    good["sig"]["fields"]["name"] = "Meera Pillai"
    res, _ = _verify(monkeypatch, good, good)
    assert res["verdict"] == "REJECT" and "R24" in _codes(res)


def test_rejection_on_a_field_the_reader_was_unsure_of_goes_to_a_person(monkeypatch, good):
    good["sig"]["fields"]["name"] = "Meera Pillai"
    good["sig"]["conf"]["name"] = 20
    res, _ = _verify(monkeypatch, good, good)
    assert res["verdict"] == "REVIEW" and "R24" in _codes(res)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("doc,field,expired,code", [("sig", "valid_till", "2026-01-10", "R22"), ("bill", "bill_date", "2025-12-01", "R27"),
                                                    ("bill", "bill_date", "2026-09-30", "R27b")])
def test_a_date_that_differs_between_readings_is_never_approved(monkeypatch, good, order, doc, field, expired, code):
    late = copy.deepcopy(good)
    late[doc]["fields"][field] = expired
    pair = [late, good]
    # the first reading only leads to a second one when something is wrong with it
    for d in pair:
        d["bill"]["fields"]["billed_to"] = "Harmony Dentl Car"
    res, _ = _verify(monkeypatch, pair[order[0]], pair[order[1]])
    assert res["verdict"] == "REVIEW" and code in _codes(res)


def test_missing_field_is_filled_from_the_second_reading(monkeypatch, good):
    bad = copy.deepcopy(good)
    bad["bill"]["fields"]["billed_to"] = ""
    res, _ = _verify(monkeypatch, bad, good)
    assert res["status"] == "verdict" and res["verdict"] == "PASS"


def test_a_different_shop_number_is_a_different_address():
    a = "Shop/Unit 199, Station Road, Kolkata, West Bengal - 347550"
    assert kyc_engine.match_address(a, a.upper())["ok"]
    assert not kyc_engine.match_address(a, a.replace("199", "19"))["ok"]
    assert not kyc_engine.match_address(a, a.replace("347550", "347560"))["ok"]


def test_misread_state_is_tolerated_but_another_state_is_not():
    assert kyc_engine.same_place("Andhra Pradesh", "Visakhapatnam, Aadhra Pradesh - 602123")
    assert not kyc_engine.same_place("Madhya Pradesh", "Visakhapatnam, Andhra Pradesh - 602123")


@pytest.mark.parametrize("printed,want", [("UDYAM-MH-00-9516696", "UDYAM-MH-00-9516696"), ("UDYAM-MH-@@-95O6696", "UDYAM-MH-00-9506696"),
                                          ("UDYAM MH OO 9516696", "UDYAM-MH-00-9516696"), ("UDYAM-MH-00-951669", ""), ("UDYAM-MH-00-95166961", "")])
def test_slashed_zeros_in_udyam_numbers(printed, want):
    assert KX._udyam_no(printed) == want


def test_impossible_years_are_unreadable_not_future_dates():
    assert KX._date("2926-05-18") is None and KX._date("18/05/2026") == "2026-05-18"


def test_a_number_that_cannot_exist_goes_to_a_person(monkeypatch, good):
    good["gst"]["fields"]["gstin"] = "J" + good["gst"]["fields"]["gstin"][1:]
    res, _ = _verify(monkeypatch, good, good)
    assert res["verdict"] == "REVIEW" and "R1" in _codes(res)


def test_letters_with_the_same_shape_are_not_a_mismatch():
    assert kyc_engine.match_name("Venkat lyer", "Venkat Iyer", "person")["band"] == "PASS"
    assert kyc_engine.match_name("Venkat Nair", "Venkat Iyer", "person")["band"] != "PASS"
