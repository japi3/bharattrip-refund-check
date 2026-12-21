"""What the screen needs, kept free of Streamlit so it can be tested directly."""
from __future__ import annotations

import io
from dataclasses import dataclass

import pandas as pd

from . import config
from .clean import clean_id
from .export import report_bytes
from .match import load
from .rules import RULE_ORDER, RULES, build_exceptions, conflict_records, copy_outcomes, rule_counts


@dataclass
class CheckResult:
    source_name: str
    snapshot: pd.Timestamp
    facts: dict
    exceptions: pd.DataFrame
    counts: pd.DataFrame
    conflicts: pd.DataFrame
    xlsx: bytes
    rec: object = None  # the matched data, for the message assistant


def run_check(data: bytes, source_name: str, snapshot) -> CheckResult:
    """Run the whole daily check on a workbook's bytes. Raises match.InputError."""
    cfg = config.settings(snapshot)
    rec = load(io.BytesIO(data))
    exceptions = build_exceptions(rec, cfg)
    presence = rec.merged["presence"].value_counts()
    facts = {
        "support_rows": len(rec.support_all), "support_refunds": len(rec.support),
        "finance_rows": len(rec.finance_all), "finance_refunds": len(rec.finance),
        "refunds": len(rec.merged), "in_both": int(presence.get("both", 0)),
        "support_only": int(presence.get("support_only", 0)),
        "finance_only": int(presence.get("finance_only", 0)),
        "exception_rows": len(exceptions),
        "refunds_flagged": int(exceptions["Refund ID"].nunique()) if len(exceptions) else 0,
        "high_rows": int((exceptions["Priority"] == "High").sum()) if len(exceptions) else 0,
    }
    return CheckResult(
        source_name=source_name, snapshot=cfg.SNAPSHOT_DATE, facts=facts,
        exceptions=exceptions, counts=rule_counts(exceptions),
        conflicts=conflict_table(rec, cfg),
        xlsx=report_bytes(rec, source_name, cfg),
        rec=rec,
    )


def rule_label(rule: str) -> str:
    return f"{rule} · {RULES[rule][0]}"


def filter_exceptions(df: pd.DataFrame, priorities=(), rules=(), teams=(), owners=(),
                      search: str = "") -> pd.DataFrame:
    """Empty selections mean 'all'. Search matches a refund ID in any spelling
    (RF1245, rf 1245) or any text in the problem description."""
    mask = pd.Series(True, index=df.index)
    if priorities:
        mask &= df["Priority"].isin(priorities)
    if rules:
        mask &= df["Rule"].isin(rules)
    if teams:
        mask &= df["Owner team"].isin(teams)
    if owners:
        mask &= df["Owner name"].isin(owners)
    search = (search or "").strip()
    if search:
        rid, _ = clean_id(search)
        if rid:
            mask &= df["Refund ID"] == rid
        else:
            mask &= df["Problem in plain words"].str.contains(search, case=False, regex=False)
    return df[mask]


CONFLICT_COLUMNS = ["Refund ID", "Tracker", "Row in tracker", "Differs on", "Status",
                    "Note / remark", "Amount (₹)", "Deduction (₹)", "Agent", "Route",
                    "Request / received", "Owner / approver",
                    "If this copy is right, the check would flag"]
# conflict field label -> column above, for highlighting
DIFF_TO_COLUMN = {"status": "Status", "payout status": "Status", "amount": "Amount (₹)",
                  "amount paid": "Amount (₹)", "deduction": "Deduction (₹)",
                  "agent": "Agent", "route": "Route", "request date": "Request / received",
                  "received date": "Request / received", "owner": "Owner / approver"}


def conflict_table(rec, cfg=config) -> pd.DataFrame:
    """One row per conflicting copy, Support and Finance in the same columns."""
    records = conflict_records(rec)
    if records.empty:
        return pd.DataFrame(columns=CONFLICT_COLUMNS)
    outcomes = copy_outcomes(rec, cfg)
    rows = []
    for c in records.to_dict("records"):
        support = c["sheet"] == "Support"
        rows.append({
            "Refund ID": c["refund_id"], "Tracker": c["sheet"],
            "Row in tracker": int(c["row"]), "Differs on": c["differs_on"],
            "Status": c["status"],
            "Note / remark": c.get("note") if support else c.get("remark"),
            "Amount (₹)": c.get("amount") if support else c.get("paid"),
            "Deduction (₹)": None if support else c.get("deduction"),
            "Agent": c["agent_display"], "Route": c["route"],
            "Request / received": c.get("request_date") if support else c.get("received_on"),
            "Owner / approver": c.get("handled_by") if support else c.get("approved_by"),
            "If this copy is right, the check would flag":
                outcomes.get((c["refund_id"], c["sheet"], int(c["row"])), ""),
        })
    table = pd.DataFrame(rows, columns=CONFLICT_COLUMNS)
    for col in ("Amount (₹)", "Deduction (₹)"):
        table[col] = pd.to_numeric(table[col])  # blanks become NaN, shown empty
    # A column with nothing in it (e.g. Deduction when only Support copies conflict) is noise
    return table[[c for c in table.columns if table[c].notna().any() or c == "Refund ID"]]


def table_height(rows: int, cap: int = 560) -> int:
    """Pixel height that fits the rows (no empty grid, no inner scroll for short tables)."""
    return min(cap, 38 + 35 * max(rows, 1) + 3)


def diff_columns(differs_on: str) -> set[str]:
    return {DIFF_TO_COLUMN[d.strip()] for d in str(differs_on).split(",")
            if d.strip() in DIFF_TO_COLUMN}


ALL_RULES = RULE_ORDER
