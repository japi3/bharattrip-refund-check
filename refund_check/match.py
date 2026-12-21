"""Steps 2 and 3: match the trackers and translate status into one shared meaning."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from . import config
from .clean import clean_finance, clean_support, dedupe

PAID, IN_PROGRESS, DECLINED, UNCLEAR = "paid", "in progress", "declined", "unclear"

PAID_NOTES = {
    "refund given", "done", "customer notified", "refund processed, informed agent",
    "amount credited as per process", "closed - agent informed",
}
DECLINED_NOTES = {
    "past cancellation window", "non-refundable fare", "no-show, not eligible",
    "outside policy", "closed as per policy",
}
FINANCE_MEANING = {"refund done": PAID, "pending payout": IN_PROGRESS, "declined": DECLINED}


def support_meaning(status: str | None, note: str | None) -> str:
    s = (status or "").strip().lower()
    n = (note or "").strip().lower()
    if s == "not eligible":
        return DECLINED
    if s in ("working", "escalated"):
        return IN_PROGRESS
    if s == "closed":
        if n in PAID_NOTES:
            return PAID
        if n in DECLINED_NOTES:
            return DECLINED
    return UNCLEAR


def finance_meaning(status: str | None) -> str:
    return FINANCE_MEANING.get((status or "").strip().lower(), UNCLEAR)


@dataclass
class Reconciled:
    support_all: pd.DataFrame   # every cleaned Support row (duplicates kept)
    finance_all: pd.DataFrame   # every cleaned Finance row (duplicates kept)
    support: pd.DataFrame       # one row per ID
    finance: pd.DataFrame       # one row per ID
    merged: pd.DataFrame        # outer join: columns prefixed s_ / f_, plus refund_id, presence
    support_conflicts: pd.DataFrame  # one row per copy of a tied Support duplicate that disagrees
    finance_conflicts: pd.DataFrame  # same for Finance


# Fields the rules read. Tied copies that differ on any of these cannot be settled by a
# rule. Differences only in wording (e.g. note "done" vs "refund given", both = paid,
# or a Finance remark) do not change any rule, so they are not conflicts.
SUPPORT_CONFLICT_FIELDS = {
    "meaning": "status", "amount": "amount", "agent": "agent", "route": "route",
    "request_date": "request date", "handled_by": "owner",
}
FINANCE_CONFLICT_FIELDS = {
    "meaning": "payout status", "paid": "amount paid", "deduction": "deduction",
    "agent": "agent", "route": "route", "received_on": "received date",
}


def _same(value) -> object:
    """Comparable form: blanks (NaN/NaT/None) are all equal to each other."""
    return None if pd.isna(value) else value


def tied_conflicts(all_rows: pd.DataFrame, latest_col: str, fields: dict) -> pd.DataFrame:
    """Copies of one ID that share the latest `latest_col` but disagree on a rule field.

    Returns one row per conflicting copy, with `differs_on` naming the fields.
    """
    out = []
    for rid, grp in all_rows.groupby("refund_id", sort=True):
        if len(grp) < 2:
            continue
        latest = grp[latest_col].max()
        top = grp if pd.isna(latest) else grp[grp[latest_col] == latest]
        if len(top) < 2:
            continue  # the latest copy is unique: the spec's rule settles it
        differs = [label for col, label in fields.items()
                   if len({_same(v) for v in top[col]}) > 1]
        if differs:
            out.append(top.assign(differs_on=", ".join(differs)))
    if not out:
        return all_rows.iloc[0:0].assign(differs_on=pd.Series(dtype=str))
    return pd.concat(out).sort_values(["refund_id", "row"]).reset_index(drop=True)


def reconcile(support_raw: pd.DataFrame, finance_raw: pd.DataFrame) -> Reconciled:
    support_all = clean_support(support_raw)
    finance_all = clean_finance(finance_raw)
    support_all["meaning"] = [support_meaning(s, n)
                              for s, n in zip(support_all["status"], support_all["note"])]
    finance_all["meaning"] = finance_all["status"].map(finance_meaning)

    support_conflicts = tied_conflicts(support_all, "last_updated", SUPPORT_CONFLICT_FIELDS)
    finance_conflicts = tied_conflicts(finance_all, "processed_on", FINANCE_CONFLICT_FIELDS)

    # Every ID still gets one row for matching; for conflicted IDs that row is only a
    # placeholder, and the rules do not use its values (see rules.evaluate).
    support = dedupe(support_all, "last_updated")
    finance = dedupe(finance_all, "processed_on")

    merged = pd.merge(
        support.add_prefix("s_").rename(columns={"s_refund_id": "refund_id"}),
        finance.add_prefix("f_").rename(columns={"f_refund_id": "refund_id"}),
        on="refund_id", how="outer", indicator="presence",
    )
    merged["presence"] = merged["presence"].map(
        {"both": "both", "left_only": "support_only", "right_only": "finance_only"}
    ).astype(str)
    merged["s_conflict"] = merged["refund_id"].isin(support_conflicts["refund_id"])
    merged["f_conflict"] = merged["refund_id"].isin(finance_conflicts["refund_id"])
    merged = merged.sort_values("refund_id").reset_index(drop=True)
    return Reconciled(support_all, finance_all, support, finance, merged,
                      support_conflicts, finance_conflicts)


SUPPORT_COLUMNS = ["Ticket ID", "Agent", "Route", "Refund Amount (INR)", "Request Date",
                   "Last Updated", "Status", "Handled By", "Channel", "Notes"]
FINANCE_COLUMNS = ["Ref No", "Agent Name", "Sector", "Amount Paid (INR)", "Deduction (INR)",
                   "Received On", "Processed On", "Payout Status", "Approved By", "Remarks"]


class InputError(ValueError):
    """The workbook can't be checked; the message says why in plain words."""


def load(source=config.DATA_FILE) -> Reconciled:
    """Read the workbook (a path or an open file; read-only) and return the matched data."""
    try:
        sheets = pd.read_excel(source, sheet_name=None, dtype=object)
    except Exception as exc:  # not an Excel file, corrupt, password-protected...
        raise InputError(f"Could not open this file as an Excel workbook ({exc}).") from exc

    problems = []
    for sheet, columns in ((config.SUPPORT_SHEET, SUPPORT_COLUMNS),
                           (config.FINANCE_SHEET, FINANCE_COLUMNS)):
        if sheet not in sheets:
            problems.append(f"Missing sheet '{sheet}' (found: {', '.join(sheets) or 'none'}).")
            continue
        found = [str(c).strip() for c in sheets[sheet].columns]
        missing = [c for c in columns if c not in found]
        if missing:
            problems.append(f"Sheet '{sheet}' is missing column(s): {', '.join(missing)}.")
        sheets[sheet].columns = found
    if problems:
        raise InputError(" ".join(problems))

    try:
        return reconcile(sheets[config.SUPPORT_SHEET], sheets[config.FINANCE_SHEET])
    except ValueError as exc:  # unreadable ID or date: clean.py names the cell
        raise InputError(str(exc)) from exc
