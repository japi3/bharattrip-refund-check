"""Tests for Part 1 (cleaning, matching, rules 1-13) against the spec's expected results.

Where our result differs from the spec's expected number, the difference is listed in
SPEC_DIFFERENCES with the reason, and the test checks our (explained) number.
"""
import hashlib
from datetime import datetime

import pandas as pd
import pytest

from refund_check import config
from refund_check.clean import clean_agent, clean_id, parse_date
from refund_check.match import (DECLINED, IN_PROGRESS, PAID, UNCLEAR, load, reconcile,
                                support_meaning)
from refund_check.rules import build_exceptions, conflict_records, evaluate, rule_counts

SPEC_RULE_COUNTS = {"1": 69, "2": 16, "3": 12, "4": 5, "5": 6, "6a": 24, "6b": 50,
                    "7": 1, "7b": 12, "8": 31, "9": 9, "10": 22, "11": 0, "12": 0,
                    "13": 0}  # rule 13 is ours, not in the spec

# Rule -> (our count, reason).
# Every Support duplicate pair has the SAME 'Last Updated', so "keep the latest" cannot
# choose. The spec's numbers came from pandas' unstable sort, which picks arbitrarily.
# We do not pick: tied copies that disagree on a field the rules read go to rule 13 for
# a person, and only rules that fire whichever copy is right are still reported.
SPEC_DIFFERENCES = {
    "5": (5, "RF-1245 copies disagree on status (Working vs Closed): rule 5 only applies "
              "if the 'Working' copy is right, so it goes to rule 13 instead"),
    "7": (0, "RF-1368 copies disagree on amount (₹14,200 vs ₹13,700): rule 7 only applies "
              "if the ₹14,200 copy is right, so it goes to rule 13 instead"),
    "8": (32, "decided: RF-1219 stays in rule 8. It is pending in Finance since 27 Jun "
               "with no Support ticket; the written rule includes it (it also gets rule 2), "
               "the spec's count of 31 appears to have counted matched refunds only"),
    "13": (10, "tied Support copies that disagree: RF-1041, 1181, 1232, 1241, 1245, "
                "1359, 1368, 1435, 1791, 1847"),
}

SPEC_SPOT_CHECKS = {
    "RF-1018": {"1"}, "RF-1110": {"2"}, "RF-1010": {"3"}, "RF-1054": {"4"},
    "RF-1619": set(), "RF-1245": {"5", "10"}, "RF-1001": {"6a", "8"},
    "RF-1023": {"6b"}, "RF-1368": {"7", "10"}, "RF-1148": {"9"}, "RF-1041": {"10"},
}
SPOT_CHECK_DIFFERENCES = {  # tied copies disagree -> rule 13, see above
    "RF-1245": {"10", "13"}, "RF-1368": {"10", "13"}, "RF-1041": {"10", "13"},
}
CONFLICTED_IDS = {"RF-1041", "RF-1181", "RF-1232", "RF-1241", "RF-1245", "RF-1359",
                  "RF-1368", "RF-1435", "RF-1791", "RF-1847"}


@pytest.fixture(scope="module")
def rec():
    return load(config.DATA_FILE)


@pytest.fixture(scope="module")
def exceptions(rec):
    return build_exceptions(rec)


# ---------- step 1: cleaning ----------

@pytest.mark.parametrize("raw, expected", [
    ("RF-1234", ("RF-1234", False)), ("RF 1234", ("RF-1234", False)),
    ("rf-1234", ("RF-1234", False)), ("RF1234", ("RF-1234", False)),
    ("rf1234", ("RF-1234", False)), ("RF-1234  ", ("RF-1234", False)),
    ("RF-1313 (revised)", ("RF-1313", True)), (" RF-1094 (revised) ", ("RF-1094", True)),
])
def test_clean_id(raw, expected):
    assert clean_id(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("09-06-2026", "2026-06-09"), ("30/05/26", "2026-05-30"),
    ("02/03/26", "2026-03-02"), ("02-03-2026", "2026-03-02"),   # day-first, not 3 Feb
    (datetime(2026, 2, 3), "2026-02-03"),                        # real dates kept as-is
])
def test_parse_date_day_first(raw, expected):
    assert parse_date(raw) == pd.Timestamp(expected)


def test_parse_date_blank_and_bad():
    assert parse_date(float("nan")) is pd.NaT
    with pytest.raises(ValueError):
        parse_date("June 5th")


def test_clean_agent():
    assert clean_agent("WANDER AGENCY") == "wander agency"
    assert clean_agent(" Voyage  Desk") == "voyage desk"
    assert clean_agent("Metro Yatra ") == "metro yatra"


def test_blank_amounts_stay_blank(rec):
    assert rec.support_all["amount"].isna().sum() == 16
    blank_ded = rec.finance_all["deduction"].isna().sum()
    assert blank_ded > 0  # not turned into zero


def test_no_ticket_updated_before_request(rec):
    s = rec.support_all
    assert (s["last_updated"] < s["request_date"]).sum() == 0


def test_source_file_not_modified():
    before = hashlib.sha256(config.DATA_FILE.read_bytes()).hexdigest()
    load(config.DATA_FILE)
    assert hashlib.sha256(config.DATA_FILE.read_bytes()).hexdigest() == before


# ---------- step 2: matching ----------

def test_row_and_refund_counts(rec):
    assert len(rec.support_all) == 755 and len(rec.support) == 733
    assert len(rec.finance_all) == 689 and len(rec.finance) == 680
    assert rec.merged["refund_id"].is_unique
    counts = rec.merged["presence"].value_counts().to_dict()
    assert counts == {"both": 664, "support_only": 69, "finance_only": 16}


# ---------- step 3: status meaning ----------

@pytest.mark.parametrize("status, note, meaning", [
    ("Not Eligible", "anything", DECLINED), ("Working", "done", IN_PROGRESS),
    ("Escalated  ", None, IN_PROGRESS), ("Closed ", "Refund Given ", PAID),
    ("Closed", "closed as per policy", DECLINED), ("Closed", "informed agent", UNCLEAR),
    ("Closed", None, UNCLEAR),
])
def test_support_meaning(status, note, meaning):
    assert support_meaning(status, note) == meaning


# ---------- step 4: rule counts and spot checks ----------

def test_rule_counts(exceptions):
    got = dict(zip(rule_counts(exceptions)["Rule"], rule_counts(exceptions)["Count"]))
    expected = {r: SPEC_DIFFERENCES.get(r, (n,))[0] for r, n in SPEC_RULE_COUNTS.items()}
    assert got == expected


def test_rule_sub_counts(exceptions):
    r8 = exceptions[exceptions["Rule"] == "8"]
    r10 = exceptions[exceptions["Rule"] == "10"]
    assert (r8["Tags"] == "over ₹20k").sum() == 22
    assert (r10["Tags"] == "different amounts").sum() == 7


@pytest.mark.parametrize("refund_id", list(SPEC_SPOT_CHECKS))
def test_spot_checks(exceptions, refund_id):
    expected = SPOT_CHECK_DIFFERENCES.get(refund_id, SPEC_SPOT_CHECKS[refund_id])
    got = set(exceptions.loc[exceptions["Refund ID"] == refund_id, "Rule"])
    assert got == expected


def test_rf1041_shows_both_amounts(exceptions):
    row = exceptions[(exceptions["Refund ID"] == "RF-1041") & (exceptions["Rule"] == "10")]
    assert "₹7,000 vs ₹6,500" in row["Problem in plain words"].iloc[0]


# ---------- step 5: table shape ----------

def test_table_sorted_and_complete(exceptions):
    rank = exceptions["Priority"].map({"High": 0, "Medium": 1, "Low": 2})
    assert rank.is_monotonic_increasing
    for _, grp in exceptions.groupby("Priority"):
        assert grp["Days open"].is_monotonic_decreasing
    assert exceptions["Problem in plain words"].str.len().min() > 0
    assert not exceptions["Days open"].isna().any()


# ---------- rule 13 on the sample ----------

def test_conflicts_found(rec):
    assert set(rec.support_conflicts["refund_id"]) == CONFLICTED_IDS
    assert len(rec.support_conflicts) == 20  # two copies each
    # Finance duplicates differ only in remark wording, which no rule reads
    assert rec.finance_conflicts.empty
    assert len(conflict_records(rec)) == 20


def test_rule_13_shows_both_records(exceptions):
    row = exceptions[(exceptions["Refund ID"] == "RF-1245")
                     & (exceptions["Rule"] == "13")].iloc[0]
    assert row["Priority"] == "High" and row["Owner name"] == "Faizan K."
    assert "Row 649: Working" in row["Support says"]
    assert "Row 726: Closed" in row["Support says"]
    detail = row["Conflicting records"]
    assert "Support row 649:" in detail and "Support row 726:" in detail
    assert "Support copies differ on: status" in detail
    problem = row["Problem in plain words"]
    assert "If Support row 649 is right: rule 5" in problem
    assert "If Support row 726 is right: no rule" in problem


def test_rule_13_amount_conflict_shows_both_amounts(exceptions):
    row = exceptions[(exceptions["Refund ID"] == "RF-1368")
                     & (exceptions["Rule"] == "13")].iloc[0]
    assert "₹14,200" in row["Support says"] and "₹13,700" in row["Support says"]
    assert "differ on: amount" in row["Conflicting records"]


def test_rules_true_for_every_copy_still_reported(exceptions):
    # RF-1791: both copies say paid while Finance is pending with a deduction
    got = set(exceptions.loc[exceptions["Refund ID"] == "RF-1791", "Rule"])
    assert got == {"3", "6a", "10", "13"}
    r6a = exceptions[(exceptions["Refund ID"] == "RF-1791") & (exceptions["Rule"] == "6a")]
    text = r6a["Problem in plain words"].iloc[0]
    assert "row 43" in text and "row 217" in text  # wording differs per copy, both shown
    # RF-1241: missing in Finance whichever copy is right
    assert set(exceptions.loc[exceptions["Refund ID"] == "RF-1241", "Rule"]) == {"1", "10", "13"}


def test_conflict_detail_only_on_rule_13(exceptions):
    assert (exceptions.loc[exceptions["Rule"] != "13", "Conflicting records"] == "").all()
    assert (exceptions.loc[exceptions["Rule"] == "13", "Conflicting records"] != "").all()


def test_blank_owner_is_named(exceptions):
    row = exceptions[exceptions["Refund ID"] == "RF-1085"].iloc[0]
    assert row["Owner name"] == "(no owner in Support)"


def test_blank_deduction_not_shown_as_zero(exceptions):
    row = exceptions[exceptions["Refund ID"] == "RF-1148"].iloc[0]
    assert "deduction —" in row["Finance says"]


# ---------- synthetic data: rules that never fire on the sample ----------

def _support(**over):
    row = {"Ticket ID": "RF-9001", "Agent": "Test Agency", "Route": "DEL-BOM",
           "Refund Amount (INR)": 10000, "Request Date": datetime(2026, 6, 1),
           "Last Updated": datetime(2026, 6, 5), "Status": "Closed",
           "Handled By": "Test Owner", "Channel": "Email", "Notes": "refund given"}
    row.update(over)
    return row


def _finance(**over):
    row = {"Ref No": "RF-9001", "Agent Name": "Test Agency", "Sector": "DEL-BOM",
           "Amount Paid (INR)": 10000, "Deduction (INR)": 0,
           "Received On": datetime(2026, 6, 2), "Processed On": datetime(2026, 6, 4),
           "Payout Status": "Refund Done", "Approved By": None, "Remarks": "settled"}
    row.update(over)
    return row


def _rules_for(support_rows, finance_rows):
    rec = reconcile(pd.DataFrame(support_rows, columns=list(_support())),
                    pd.DataFrame(finance_rows, columns=list(_finance())))
    return {(h["refund_id"], h["rule"]) for h in evaluate(rec)}


def test_clean_match_has_no_rules():
    assert _rules_for([_support()], [_finance()]) == set()


def test_rule_11_agent_or_route_mismatch():
    assert ("RF-9001", "11") in _rules_for([_support()], [_finance(Sector="DEL-GOI")])
    assert ("RF-9001", "11") in _rules_for([_support()], [_finance(**{"Agent Name": "Other"})])
    # case and spacing alone are not a mismatch
    assert _rules_for([_support()], [_finance(**{"Agent Name": " TEST  AGENCY"})]) == set()


def test_rule_12_only_when_nothing_else_fires():
    unclear = _support(Notes="informed agent")
    assert _rules_for([unclear], [_finance()]) == {("RF-9001", "12")}
    # unclear + Finance declined -> rule 4, so no rule 12
    assert _rules_for([unclear], [_finance(**{"Payout Status": "Declined",
                                              "Amount Paid (INR)": 0})]) == {("RF-9001", "4")}


def test_rule_1_grace_period():
    young = _support(Status="Working", Notes="with finance team",
                     **{"Request Date": config.SNAPSHOT_DATE - pd.Timedelta(days=4)})
    old = _support(Status="Working", Notes="with finance team",
                   **{"Request Date": config.SNAPSHOT_DATE - pd.Timedelta(days=5)})
    assert _rules_for([young], []) == set()
    assert _rules_for([old], []) == {("RF-9001", "1")}


def test_rule_8_pending_limit():
    pending = {"Payout Status": "Pending Payout", "Amount Paid (INR)": None,
               "Processed On": None, "Remarks": "in queue"}
    on_limit = _finance(**pending, **{"Received On": config.SNAPSHOT_DATE - pd.Timedelta(days=2)})
    over = _finance(**pending, **{"Received On": config.SNAPSHOT_DATE - pd.Timedelta(days=3)})
    assert ("RF-9001", "8") not in _rules_for([_support(Status="Working")], [on_limit])
    assert ("RF-9001", "8") in _rules_for([_support(Status="Working")], [over])


# ---------- synthetic data: rule 13 ----------

def _table_for(support_rows, finance_rows):
    rec = reconcile(pd.DataFrame(support_rows, columns=list(_support())),
                    pd.DataFrame(finance_rows, columns=list(_finance())))
    return build_exceptions(rec)


def test_tied_status_conflict_goes_to_review():
    a = _support(Status="Working", Notes="with finance team")
    b = _support()  # Closed, refund given; same Last Updated
    assert _rules_for([a, b], [_finance()]) == {("RF-9001", "10"), ("RF-9001", "13")}
    row = _table_for([a, b], [_finance()]).set_index("Rule").loc["13"]
    assert "Row 2: Working" in row["Support says"] and "Row 3: Closed" in row["Support says"]
    assert "If Support row 2 is right: rule 5" in row["Problem in plain words"]
    assert "If Support row 3 is right: no rule" in row["Problem in plain words"]


def test_tied_copies_that_only_differ_in_wording_are_not_a_conflict():
    a = _support(Notes="done")
    b = _support(Notes="refund given")  # both mean paid
    assert _rules_for([a, b], [_finance()]) == {("RF-9001", "10")}


def test_later_copy_wins_when_dates_differ():
    old = _support(Status="Working", **{"Last Updated": datetime(2026, 6, 3)})
    new = _support()  # Last Updated 5 Jun, Closed
    assert _rules_for([new, old], [_finance()]) == {("RF-9001", "10")}


def test_rule_true_for_every_copy_reported_alongside_13():
    pending = _finance(**{"Payout Status": "Pending Payout", "Amount Paid (INR)": None,
                          "Processed On": None, "Remarks": "in queue",
                          "Received On": config.SNAPSHOT_DATE - pd.Timedelta(days=1)})
    a = _support(**{"Refund Amount (INR)": 10000})
    b = _support(**{"Refund Amount (INR)": 10500})
    got = _rules_for([a, b], [pending])
    assert got == {("RF-9001", "3"), ("RF-9001", "10"), ("RF-9001", "13")}


def test_finance_conflict_owned_by_finance_and_both_shown():
    a = _finance(**{"Amount Paid (INR)": 10000})
    b = _finance(**{"Amount Paid (INR)": 9000})
    table = _table_for([_support()], [a, b])
    row = table.set_index("Rule").loc["13"]
    assert row["Owner team"] == "Finance"
    assert "Row 2: Refund Done" in row["Finance says"] and "paid ₹9,000" in row["Finance says"]
    assert "Finance copies differ on: amount paid" in row["Conflicting records"]
    # paid twice is about raw rows, so it is still reported
    assert "9" in set(table["Rule"])


def test_conflict_on_both_sheets_owned_by_both():
    s = [_support(Status="Working"), _support()]
    f = [_finance(**{"Amount Paid (INR)": 10000}), _finance(**{"Amount Paid (INR)": 9000})]
    row = _table_for(s, f).set_index("Rule").loc["13"]
    assert row["Owner team"] == "Both"
    assert row["Problem in plain words"].count("If Support row") == 4  # 2 x 2 combinations


def test_finance_only_pending_refund_is_stuck(exceptions):
    # Decision: a Finance-only pending refund past the limit gets rule 8 as well as rule 2.
    got = set(exceptions.loc[exceptions["Refund ID"] == "RF-1219", "Rule"])
    assert got == {"2", "8"}
