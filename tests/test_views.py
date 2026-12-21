"""Tests for the logic behind the screen (no Streamlit involved)."""
import io

import pytest
from openpyxl import load_workbook

from refund_check.match import InputError
from refund_check.views import (conflict_table, diff_columns, filter_exceptions, run_check)
from refund_check.match import load
from refund_check import config
from tests.helpers import sample_bytes, workbook_bytes


@pytest.fixture(scope="module")
def result():
    return run_check(sample_bytes(), "sample.xlsx", "2026-06-30")


def test_run_check_facts(result):
    f = result.facts
    assert (f["support_rows"], f["support_refunds"]) == (755, 733)
    assert (f["finance_rows"], f["finance_refunds"]) == (689, 680)
    assert (f["in_both"], f["support_only"], f["finance_only"]) == (664, 69, 16)
    assert f["refunds"] == 749
    assert f["exception_rows"] == len(result.exceptions) == 266
    assert f["refunds_flagged"] == 225 and f["high_rows"] == 129


def test_run_check_excel_bytes_open(result):
    wb = load_workbook(io.BytesIO(result.xlsx))
    assert wb.sheetnames == ["Summary", "Exceptions", "Conflicting duplicates"]
    assert wb["Exceptions"].max_row - 1 == 266
    assert "source: sample.xlsx" in wb["Summary"]["A2"].value


def test_snapshot_date_changes_results_without_touching_config():
    later = run_check(sample_bytes(), "sample.xlsx", "2026-07-10")
    assert later.snapshot.strftime("%Y-%m-%d") == "2026-07-10"
    rf = later.exceptions[later.exceptions["Refund ID"] == "RF-1042"]
    assert rf["Days open"].iloc[0] == 150  # 140 at 30 Jun + 10 days
    assert config.SNAPSHOT_DATE.strftime("%Y-%m-%d") == "2026-06-30"  # global unchanged
    wb = load_workbook(io.BytesIO(later.xlsx))
    assert "10 Jul 2026" in wb["Summary"]["A2"].value


# ---------- filters ----------

def test_no_filters_returns_everything(result):
    assert len(filter_exceptions(result.exceptions)) == 266


def test_filter_priority_rule_team_owner(result):
    ex = result.exceptions
    assert len(filter_exceptions(ex, priorities=["High"])) == 129
    assert len(filter_exceptions(ex, rules=["13"])) == 10
    assert len(filter_exceptions(ex, rules=["1", "2"])) == 69 + 16
    assert set(filter_exceptions(ex, teams=["Finance"])["Owner team"]) == {"Finance"}
    mine = filter_exceptions(ex, owners=["Faizan K."], priorities=["High"])
    assert len(mine) > 0 and set(mine["Owner name"]) == {"Faizan K."}
    assert set(mine["Priority"]) == {"High"}


@pytest.mark.parametrize("text", ["RF-1245", "rf1245", "RF 1245", " rf-1245 "])
def test_search_by_id_any_spelling(result, text):
    got = filter_exceptions(result.exceptions, search=text)
    assert set(got["Refund ID"]) == {"RF-1245"} and set(got["Rule"]) == {"10", "13"}


def test_search_by_word(result):
    got = filter_exceptions(result.exceptions, search="hold - amount mismatch")
    assert len(got) > 0
    assert got["Problem in plain words"].str.contains("hold - amount mismatch").all()


def test_filters_that_match_nothing(result):
    assert filter_exceptions(result.exceptions, search="RF-9999").empty
    assert filter_exceptions(result.exceptions, rules=["11"]).empty


# ---------- conflicts table ----------

def test_conflict_table(result):
    conf = result.conflicts
    assert len(conf) == 20 and conf["Refund ID"].nunique() == 10
    row = conf[(conf["Refund ID"] == "RF-1368") & (conf["Row in tracker"] == 370)].iloc[0]
    assert row["Amount (₹)"] == 14200 and row["Tracker"] == "Support"
    assert row["If this copy is right, the check would flag"].startswith("rule 7")


def test_diff_columns():
    assert diff_columns("status, amount") == {"Status", "Amount (₹)"}
    assert diff_columns("amount paid") == {"Amount (₹)"}


def test_conflict_table_empty_when_no_conflicts():
    def drop_dupes(sheets):
        sheets["Support_Tracker"] = sheets["Support_Tracker"].drop_duplicates("Ticket ID")
    rec = load(io.BytesIO(workbook_bytes(drop_dupes)))
    assert conflict_table(rec).empty


# ---------- bad input gives a plain message ----------

def test_not_an_excel_file():
    with pytest.raises(InputError, match="Could not open this file as an Excel workbook"):
        run_check(b"this is not excel", "notes.xlsx", "2026-06-30")


def test_missing_sheet():
    with pytest.raises(InputError, match="Missing sheet 'Finance_Tracker'"):
        run_check(workbook_bytes(drop_sheet="Finance_Tracker"), "x.xlsx", "2026-06-30")


def test_missing_column():
    data = workbook_bytes(drop_column=("Support_Tracker", "Handled By"))
    with pytest.raises(InputError, match="'Support_Tracker' is missing column.*Handled By"):
        run_check(data, "x.xlsx", "2026-06-30")


def test_unreadable_date_names_the_row():
    def bad_date(sheets):
        sheets["Support_Tracker"].loc[4, "Request Date"] = "31/31/26"
    with pytest.raises(InputError, match="Support row 6, column 'Request Date'.*31/31/26"):
        run_check(workbook_bytes(bad_date), "x.xlsx", "2026-06-30")


def test_header_with_extra_spaces_is_accepted():
    def spaced(sheets):
        sheets["Finance_Tracker"] = sheets["Finance_Tracker"].rename(
            columns={"Ref No": " Ref No "})
    assert run_check(workbook_bytes(spaced), "x.xlsx", "2026-06-30").facts["finance_rows"] == 689


def test_conflict_table_hides_empty_columns(result):
    # only Support copies conflict in the sample, so Finance's deduction column is noise
    assert "Deduction (₹)" not in result.conflicts.columns
    assert result.conflicts["Amount (₹)"].dtype.kind == "f"


def test_table_height():
    from refund_check.views import table_height
    assert table_height(2) < table_height(10) <= 560
    assert table_height(500) == 560
