"""Step 5: write exceptions.xlsx for the ops team.

    python -m refund_check.export                       # sample file, default snapshot
    python -m refund_check.export --input file.xlsx --output out.xlsx --snapshot 2026-07-01

Sheets:
  Summary                 - what was checked, counts per rule, per owner, and what to do
  Exceptions              - the worklist: one row per refund per rule, with columns to fill in
  Conflicting duplicates  - copies of the same refund that disagree, side by side
"""
from __future__ import annotations

import argparse
import io
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

from . import config
from .match import Reconciled, load
from .rules import (OWNER_TEAM, RULE_ORDER, RULES, build_exceptions, conflict_records,
                    copy_outcomes, rule_counts)

# What each rule means and what the owner should do. Plain text, written once, no AI.
RULE_GUIDE = {
    "1":  ("Support has the request; Finance has no record of it.",
           "Send the request to Finance today, or record why it was declined."),
    "2":  ("Finance has a refund that Support never logged.",
           "Create the Support ticket so the agent can be kept updated."),
    "3":  ("Support told the agent it was paid, but Finance has not paid yet.",
           "Correct the message to the agent and chase Finance."),
    "4":  ("Support closed it as done, but Finance declined it.",
           "Tell the agent it was declined and why (ask Finance for the reason)."),
    "5":  ("Finance has finished (paid or declined) but Support still shows it open, "
           "or Support declined it while Finance paid.",
           "Update the ticket and tell the agent the real outcome."),
    "6a": ("Finance will deduct money, but the agent was quoted the full amount.",
           "Tell the agent the expected payout before the money arrives."),
    "6b": ("The agent got less than quoted because of a deduction.",
           "Explain the deduction to the agent; Finance confirms the reason."),
    "7":  ("Paid amount does not match the Support amount, and no deduction explains it.",
           "Finance checks which amount is right and corrects it."),
    "7b": ("Finance paid, but Support never recorded an amount.",
           "Fill in the amount on the Support ticket."),
    "8":  (f"Pending in Finance for more than {config.PENDING_LIMIT_DAYS} days.",
           "Clear it or write down what it is waiting on. Over ₹20k needs a named approver."),
    "9":  ("Finance has two 'Refund Done' rows for the same refund - may be paid twice.",
           "Check the bank statement; recover the money if it went out twice."),
    "10": ("The same ticket is logged more than once in Support.",
           "Delete the extra row; if amounts differ, confirm the right one first."),
    "11": ("Support and Finance disagree on the agent or route.",
           "Both teams confirm which is right and fix the other sheet."),
    "12": ("Support closed it with a note that doesn't say paid or declined.",
           "Update the note to say what actually happened."),
    "13": ("Two copies of the same refund, with the same latest date, disagree.",
           "Open 'Conflicting duplicates', pick the right copy, delete the other, rerun."),
}

# ---------- styling ----------
NAVY = "1F3864"
FILL_HEADER = PatternFill("solid", fgColor=NAVY)
FILL_PRIORITY = {"High": PatternFill("solid", fgColor="F8CBAD"),
                 "Medium": PatternFill("solid", fgColor="FFE699"),
                 "Low": PatternFill("solid", fgColor="E2EFDA")}
FILL_INPUT = PatternFill("solid", fgColor="FFF9E6")
FILL_DIFF = PatternFill("solid", fgColor="FFC7CE")
FILL_BAND = PatternFill("solid", fgColor="F2F2F2")
FONT_HEADER = Font(bold=True, color="FFFFFF")
FONT_TITLE = Font(bold=True, size=14, color=NAVY)
FONT_H2 = Font(bold=True, size=12, color=NAVY)
FONT_NOTE = Font(italic=True, color="595959")
FONT_DIFF = Font(bold=True, color="9C0006")
WRAP_TOP = Alignment(wrap_text=True, vertical="top")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
DATE_FMT = "dd-mmm-yyyy"

ACTION_COLUMNS = ["Action taken", "Done?", "Comment"]


def _header(ws, row: int, headers: list[str], widths: list[int] | None = None) -> None:
    for col, text in enumerate(headers, 1):
        cell = ws.cell(row, col, text)
        cell.font, cell.fill, cell.border = FONT_HEADER, FILL_HEADER, BORDER
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        if widths:
            ws.column_dimensions[get_column_letter(col)].width = widths[col - 1]


def _cell(ws, row, col, value, fmt=None, fill=None, font=None):
    if isinstance(value, float) and pd.isna(value):
        value = None
    if value is pd.NaT:
        value = None
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    cell = ws.cell(row, col, value)
    cell.alignment, cell.border = WRAP_TOP, BORDER
    if fmt:
        cell.number_format = fmt
    if fill:
        cell.fill = fill
    if font:
        cell.font = font
    return cell


# ---------- sheet 1: Summary ----------

def _summary(ws, rec: Reconciled, exceptions: pd.DataFrame, source_name: str, cfg) -> None:
    ws.title = "Summary"
    ws.sheet_view.showGridLines = False
    for col, width in zip("ABCDEFG", (8, 44, 22, 12, 10, 58, 58)):
        ws.column_dimensions[col].width = width

    ws["A1"] = "Refund check - Support vs Finance"
    ws["A1"].font = FONT_TITLE
    ws["A2"] = (f"Snapshot date {cfg.SNAPSHOT_DATE:%d %b %Y}  ·  source: {source_name}  ·  "
                f"generated {datetime.now():%d %b %Y %H:%M}")
    ws["A2"].font = FONT_NOTE
    ws["A3"] = ("Read-only check: nothing in the trackers was changed. Work the 'Exceptions' "
                "sheet top to bottom (High first, oldest first) and fill in the yellow columns.")
    ws["A3"].font = FONT_NOTE

    # What was checked
    row = 5
    ws.cell(row, 1, "What was checked").font = FONT_H2
    presence = rec.merged["presence"].value_counts()
    facts = [
        ("Support tracker", f"{len(rec.support_all)} rows → {len(rec.support)} refunds"),
        ("Finance tracker", f"{len(rec.finance_all)} rows → {len(rec.finance)} refunds"),
        ("In both trackers", int(presence.get("both", 0))),
        ("Support only", int(presence.get("support_only", 0))),
        ("Finance only", int(presence.get("finance_only", 0))),
        ("Refunds with at least one exception", exceptions["Refund ID"].nunique()),
        ("Exception rows in total", len(exceptions)),
    ]
    for label, value in facts:
        row += 1
        _cell(ws, row, 2, label)
        _cell(ws, row, 3, value).alignment = Alignment(horizontal="left", vertical="top")

    # Priority totals
    row += 2
    ws.cell(row, 1, "By priority").font = FONT_H2
    row += 1
    _header(ws, row, ["", "Priority", "Rows", "Refunds"])
    for priority in ("High", "Medium", "Low"):
        sub = exceptions[exceptions["Priority"] == priority]
        row += 1
        _cell(ws, row, 2, priority, fill=FILL_PRIORITY[priority])
        _cell(ws, row, 3, len(sub))
        _cell(ws, row, 4, sub["Refund ID"].nunique())

    # Rule table with guide
    row += 2
    ws.cell(row, 1, "By rule - what it means and what to do").font = FONT_H2
    row += 1
    _header(ws, row, ["Rule", "Exception", "Count", "Owner team", "Priority",
                      "What it means", "What to do"])
    ws.row_dimensions[row].height = 20
    counts = rule_counts(exceptions).set_index("Rule")
    for rule in RULE_ORDER:
        row += 1
        title, priority = RULES[rule]
        note = counts.loc[rule, "Note"]
        meaning, action = RULE_GUIDE[rule]
        _cell(ws, row, 1, rule)
        _cell(ws, row, 2, title + (f"\n({note})" if note else ""))
        _cell(ws, row, 3, int(counts.loc[rule, "Count"]))
        _cell(ws, row, 4, OWNER_TEAM[rule] if rule != "13" else "Support / Finance")
        _cell(ws, row, 5, priority, fill=FILL_PRIORITY[priority])
        _cell(ws, row, 6, meaning)
        _cell(ws, row, 7, action)

    # Per-owner workload
    row += 2
    ws.cell(row, 1, "By owner - who has what to do").font = FONT_H2
    row += 1
    _header(ws, row, ["", "Owner", "High", "Medium", "Low", "Total"])
    owner = exceptions.assign(
        Owner=exceptions.apply(
            lambda r: r["Owner name"] or (f"{r['Owner team']} team" if r["Owner team"] != "Support"
                                          else "Support team (no ticket yet, unassigned)"),
            axis=1))
    pivot = (owner.pivot_table(index="Owner", columns="Priority", values="Refund ID",
                               aggfunc="count", fill_value=0)
             .reindex(columns=["High", "Medium", "Low"], fill_value=0))
    pivot["Total"] = pivot.sum(axis=1)
    for name, vals in pivot.sort_values("Total", ascending=False).iterrows():
        row += 1
        _cell(ws, row, 2, name)
        for col, key in enumerate(["High", "Medium", "Low", "Total"], 3):
            _cell(ws, row, col, int(vals[key]))

    row += 2
    ws.cell(row, 1, "Settings used").font = FONT_H2
    for label, value in [
        ("Handoff grace (days before a missing Finance record is flagged)",
         cfg.HANDOFF_GRACE_DAYS),
        ("Pending limit (days Finance can hold a refund)", cfg.PENDING_LIMIT_DAYS),
        ("Approval threshold (₹)", cfg.APPROVAL_THRESHOLD),
    ]:
        row += 1
        _cell(ws, row, 2, label)
        _cell(ws, row, 3, value).alignment = Alignment(horizontal="left", vertical="top")


# ---------- sheet 2: Exceptions ----------

EXCEPTION_LAYOUT = [  # (column in table, header shown, width)
    ("Refund ID", "Refund ID", 11), ("Priority", "Priority", 9), ("Rule", "Rule", 6),
    ("Exception", "Exception", 26), ("Problem in plain words", "Problem in plain words", 60),
    ("Support says", "Support says\n(status · note · amount)", 40),
    ("Finance says", "Finance says\n(status · remark · paid · deduction)", 44),
    ("Owner team", "Owner team", 10), ("Owner name", "Owner name", 16),
    ("Days open", "Days open", 8), ("Tags", "Tags", 14),
]


def _exceptions(ws, exceptions: pd.DataFrame, conflict_first_row: dict) -> None:
    ws.title = "Exceptions"
    headers = [h for _, h, _ in EXCEPTION_LAYOUT] + ACTION_COLUMNS
    widths = [w for _, _, w in EXCEPTION_LAYOUT] + [28, 8, 30]
    _header(ws, 1, headers, widths)
    ws.row_dimensions[1].height = 32
    n_cols = len(headers)

    for i, rec in enumerate(exceptions.to_dict("records"), start=2):
        for col, (key, _, _) in enumerate(EXCEPTION_LAYOUT, 1):
            value = rec[key]
            fill = FILL_PRIORITY.get(value) if key == "Priority" else None
            cell = _cell(ws, i, col, value, fill=fill)
            if key == "Days open":
                cell.alignment = Alignment(horizontal="center", vertical="top")
        for col in range(len(EXCEPTION_LAYOUT) + 1, n_cols + 1):
            _cell(ws, i, col, None, fill=FILL_INPUT)
        # Rule 13 rows link straight to the copies on the conflicts sheet
        if rec["Rule"] == "13" and rec["Refund ID"] in conflict_first_row:
            target = conflict_first_row[rec["Refund ID"]]
            cell = ws.cell(i, headers.index("Tags") + 1)
            cell.value = "→ See both copies"
            cell.hyperlink = Hyperlink(ref=cell.coordinate,
                                       location=f"'Conflicting duplicates'!A{target}")
            cell.font = Font(color="0563C1", underline="single")

    last = len(exceptions) + 1
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(n_cols)}{last}"
    done_col = get_column_letter(headers.index("Done?") + 1)
    dv = DataValidation(type="list", formula1='"Yes,No,Waiting"', allow_blank=True)
    dv.add(f"{done_col}2:{done_col}{max(last, 2)}")
    ws.add_data_validation(dv)
    # Grey out finished rows
    ws.conditional_formatting.add(
        f"A2:{get_column_letter(n_cols)}{max(last, 2)}",
        FormulaRule(formula=[f'${done_col}2="Yes"'], font=Font(color="A6A6A6")))


# ---------- sheet 3: Conflicting duplicates ----------

CONFLICT_SUPPORT = [  # (field, header, width, number format)
    ("raw_id", "ID as written", 13, None), ("agent_display", "Agent", 18, None),
    ("route", "Route", 11, None), ("amount", "Amount (₹)", 11, "#,##0"),
    ("request_date", "Request date", 12, DATE_FMT),
    ("last_updated", "Last updated", 12, DATE_FMT), ("status", "Status", 10, None),
    ("note", "Note", 28, None), ("handled_by", "Handled by", 12, None),
    ("channel", "Channel", 10, None),
]
CONFLICT_FINANCE = [
    ("raw_id", "ID as written", 13, None), ("agent_display", "Agent", 18, None),
    ("route", "Route", 11, None), ("paid", "Amount paid (₹)", 11, "#,##0"),
    ("deduction", "Deduction (₹)", 11, "#,##0"), ("received_on", "Received on", 12, DATE_FMT),
    ("processed_on", "Processed on", 12, DATE_FMT), ("status", "Payout status", 13, None),
    ("remark", "Remark", 24, None), ("approved_by", "Approved by", 12, None),
]
# conflict field label -> column it highlights
DIFF_FIELD = {"status": "status", "amount": "amount", "agent": "agent_display",
              "route": "route", "request date": "request_date", "owner": "handled_by",
              "payout status": "status", "amount paid": "paid", "deduction": "deduction",
              "received date": "received_on"}


def _conflicts(ws, rec: Reconciled, cfg) -> dict:
    """Write the sheet; return refund_id -> first sheet row, for links from Exceptions."""
    ws.title = "Conflicting duplicates"
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Conflicting duplicates - pick the right copy"
    ws["A1"].font = FONT_TITLE
    ws["A2"] = ("Each refund below appears more than once in a tracker with the same latest "
                "date, and the copies disagree (red cells). The check cannot know which copy "
                "is right, so it has not judged these refunds on anything that depends on it.")
    ws["A3"] = ("To resolve: compare the copies, mark the right one 'Keep' in the yellow "
                "column, delete the other row in the tracker, then rerun the check.")
    for c in ("A2", "A3"):
        ws[c].font = FONT_NOTE

    records = conflict_records(rec)
    outcomes = copy_outcomes(rec, cfg)
    first_row: dict = {}
    row = 5
    if records.empty:
        ws.cell(row, 1, "No conflicting duplicates in this file.").font = FONT_H2
        return first_row

    for sheet_name, layout in (("Support", CONFLICT_SUPPORT), ("Finance", CONFLICT_FINANCE)):
        sub = records[records["sheet"] == sheet_name]
        if sub.empty:
            continue
        ws.cell(row, 1, f"{sheet_name} tracker").font = FONT_H2
        row += 1
        headers = (["Refund ID", "Copy", "Row in tracker", "Differs on"]
                   + [h for _, h, _, _ in layout]
                   + ["If this copy is right, the check would flag", "Keep this copy?",
                      "Comment"])
        widths = [11, 6, 9, 14] + [w for _, _, w, _ in layout] + [44, 10, 28]
        _header(ws, row, headers, widths)
        ws.row_dimensions[row].height = 32
        header_row = row
        keep_col = len(headers) - 1

        for band, (rid, grp) in enumerate(sub.groupby("refund_id", sort=True)):
            differs = [d.strip() for d in grp["differs_on"].iloc[0].split(",")]
            diff_cols = {DIFF_FIELD[d] for d in differs if d in DIFF_FIELD}
            base_fill = FILL_BAND if band % 2 else None
            first_row.setdefault(rid, row + 1)
            for copy_no, copy in enumerate(grp.to_dict("records"), start=1):
                row += 1
                _cell(ws, row, 1, rid, fill=base_fill, font=Font(bold=True))
                _cell(ws, row, 2, f"{copy_no} of {len(grp)}", fill=base_fill)
                _cell(ws, row, 3, int(copy["row"]), fill=base_fill)
                _cell(ws, row, 4, copy["differs_on"], fill=base_fill)
                for col, (field, _, _, fmt) in enumerate(layout, 5):
                    is_diff = field in diff_cols
                    _cell(ws, row, col, copy.get(field), fmt=fmt,
                          fill=FILL_DIFF if is_diff else base_fill,
                          font=FONT_DIFF if is_diff else None)
                col = 5 + len(layout)
                _cell(ws, row, col, outcomes.get((rid, sheet_name, int(copy["row"])), ""),
                      fill=base_fill)
                _cell(ws, row, col + 1, None, fill=FILL_INPUT)
                _cell(ws, row, col + 2, None, fill=FILL_INPUT)

        keep_letter = get_column_letter(keep_col)
        dv = DataValidation(type="list", formula1='"Keep,Delete"', allow_blank=True)
        dv.add(f"{keep_letter}{header_row + 1}:{keep_letter}{row}")
        ws.add_data_validation(dv)
        row += 2

    ws.freeze_panes = "B5"
    return first_row


# ---------- entry point ----------

def build_workbook(rec: Reconciled, source_name: str, cfg=config):
    """Build the report in memory. Returns (workbook, exceptions table)."""
    exceptions = build_exceptions(rec, cfg)
    wb = Workbook()
    summary_ws = wb.active
    exceptions_ws = wb.create_sheet()
    conflicts_ws = wb.create_sheet()
    first_row = _conflicts(conflicts_ws, rec, cfg)
    _summary(summary_ws, rec, exceptions, source_name, cfg)
    _exceptions(exceptions_ws, exceptions, first_row)
    return wb, exceptions


def report_bytes(rec: Reconciled, source_name: str, cfg=config) -> bytes:
    """The .xlsx file as bytes, for a download button."""
    wb, _ = build_workbook(rec, source_name, cfg)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def write_report(rec: Reconciled, output: Path, source: Path, cfg=config) -> pd.DataFrame:
    wb, exceptions = build_workbook(rec, Path(source).name, cfg)
    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)
    return exceptions


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Write exceptions.xlsx from the two trackers.")
    parser.add_argument("--input", type=Path, default=config.DATA_FILE)
    parser.add_argument("--output", type=Path,
                        default=config.PROJECT_ROOT / "output" / "exceptions.xlsx")
    parser.add_argument("--snapshot", help="count days to this date (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    if args.output.resolve() == args.input.resolve():
        parser.error("output must not be the input file (the source is read-only)")
    cfg = config.settings(args.snapshot)

    rec = load(args.input)
    exceptions = write_report(rec, args.output, args.input, cfg)
    by_priority = exceptions["Priority"].value_counts()
    print(f"Wrote {args.output}")
    print(f"  {len(exceptions)} exception rows on {exceptions['Refund ID'].nunique()} refunds "
          f"(High {by_priority.get('High', 0)}, Medium {by_priority.get('Medium', 0)}, "
          f"Low {by_priority.get('Low', 0)})")
    print(f"  {len(rec.support_conflicts['refund_id'].unique()) + len(rec.finance_conflicts['refund_id'].unique())}"
          f" refunds with conflicting duplicates")


if __name__ == "__main__":
    main()
