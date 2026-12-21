"""Tests for the exceptions.xlsx export."""
import hashlib

import pytest
from openpyxl import load_workbook

from refund_check import config
from refund_check.export import FILL_DIFF, main, write_report
from refund_check.match import load
from refund_check.rules import build_exceptions


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("out") / "exceptions.xlsx"
    rec = load(config.DATA_FILE)
    exceptions = write_report(rec, out, config.DATA_FILE)
    return load_workbook(out), exceptions


def test_three_sheets_in_order(report):
    wb, _ = report
    assert wb.sheetnames == ["Summary", "Exceptions", "Conflicting duplicates"]


def test_exceptions_sheet_has_every_row_and_ops_columns(report):
    wb, exceptions = report
    ws = wb["Exceptions"]
    headers = [c.value for c in ws[1]]
    assert headers[:3] == ["Refund ID", "Priority", "Rule"]
    assert headers[-3:] == ["Action taken", "Done?", "Comment"]
    assert ws.max_row - 1 == len(exceptions)
    assert ws.freeze_panes == "B2" and ws.auto_filter.ref.startswith("A1:")
    # same order as the table: High first
    assert ws["B2"].value == "High"


def test_rule_13_rows_link_to_conflict_sheet(report):
    wb, _ = report
    ws, conflicts = wb["Exceptions"], wb["Conflicting duplicates"]
    linked = 0
    for row in ws.iter_rows(min_row=2):
        if row[2].value == "13":
            link = row[10].hyperlink
            assert link is not None and link.location.startswith("'Conflicting duplicates'!A")
            target_row = int(link.location.split("!A")[1])
            assert conflicts.cell(target_row, 1).value == row[0].value  # lands on that refund
            linked += 1
    assert linked == 10


def test_conflict_sheet_shows_both_copies_and_highlights_difference(report):
    wb, _ = report
    ws = wb["Conflicting duplicates"]
    rows = [r for r in ws.iter_rows(min_row=1) if r[0].value == "RF-1368"]
    assert len(rows) == 2
    header = next(r for r in ws.iter_rows(min_row=1) if r[0].value == "Refund ID")
    col = {c.value: i for i, c in enumerate(header)}
    amounts = {r[col["Amount (₹)"]].value for r in rows}
    assert amounts == {14200, 13700}
    for r in rows:
        assert r[col["Amount (₹)"]].fill.fgColor.rgb.endswith(FILL_DIFF.fgColor.rgb[-6:])
        assert not r[col["Status"]].fill.fgColor.rgb.endswith("FFC7CE")  # same, not red
    outcomes = {r[col["Row in tracker"]].value:
                r[col["If this copy is right, the check would flag"]].value for r in rows}
    assert outcomes[370].startswith("rule 7") and outcomes[525] == "no rule"
    total = sum(1 for r in ws.iter_rows(min_row=1) if (r[0].value or "").startswith("RF-"))
    assert total == 20


def test_summary_counts_match_table(report):
    wb, exceptions = report
    ws = wb["Summary"]
    rule_rows = {r[0].value: r[2].value for r in ws.iter_rows(min_row=1)
                 if r[0].value in {"1", "8", "13"}}
    assert rule_rows == {"1": 69, "8": 32, "13": 10}
    text = " ".join(str(c.value) for r in ws.iter_rows() for c in r if c.value)
    assert "755 rows → 733 refunds" in text and "30 Jun 2026" in text


def test_cli_refuses_to_overwrite_source():
    with pytest.raises(SystemExit):
        main(["--output", str(config.DATA_FILE)])


def test_cli_leaves_source_untouched(tmp_path):
    before = hashlib.sha256(config.DATA_FILE.read_bytes()).hexdigest()
    main(["--output", str(tmp_path / "x.xlsx")])
    assert (tmp_path / "x.xlsx").exists()
    assert hashlib.sha256(config.DATA_FILE.read_bytes()).hexdigest() == before
