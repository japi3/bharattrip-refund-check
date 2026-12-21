"""Step 1: clean both trackers.

Nothing here edits the source workbook; it is only read.
"""
from __future__ import annotations

import re
from datetime import date, datetime

import pandas as pd

ID_RE = re.compile(r"RF\s*-?\s*(\d+)")
TEXT_DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y", "%d-%m-%y")


def clean_id(value) -> tuple[str | None, bool]:
    """'rf 1234 ', 'RF1234', 'RF-1313 (revised)' -> ('RF-1234', revised?)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None, False
    text = str(value).upper()
    match = ID_RE.search(text)
    if not match:
        return None, False
    return f"RF-{match.group(1)}", "REVISED" in text


def parse_date(value) -> pd.Timestamp:
    """Real dates stay as they are; text dates are always read day-first."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return pd.NaT
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(value).normalize()
    text = str(value).strip()
    if not text:
        return pd.NaT
    for fmt in TEXT_DATE_FORMATS:
        try:
            return pd.Timestamp(datetime.strptime(text, fmt))
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {value!r}")


def dates(series: pd.Series, sheet: str, column: str) -> pd.Series:
    """parse_date over a column; an unreadable cell is reported with its Excel row."""
    out = []
    for i, value in zip(series.index, series):
        try:
            out.append(parse_date(value))
        except ValueError:
            raise ValueError(f"{sheet} row {i + 2}, column '{column}': can't read the date "
                             f"{value!r}. Use dd-mm-yyyy or dd/mm/yy.") from None
    return pd.Series(out, index=series.index, dtype="datetime64[ns]")


def clean_agent(value) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = re.sub(r"\s+", " ", str(value).strip().lower())
    return text or None


def clean_text(value) -> str | None:
    """Trim; blank becomes None. Case is kept for display."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = re.sub(r"\s+", " ", str(value).strip())
    return text or None


def to_amount(series: pd.Series) -> pd.Series:
    """Numbers stay numbers, blank stays blank (NaN) - never zero."""
    return pd.to_numeric(series, errors="raise").astype("float64")


def clean_support(raw: pd.DataFrame) -> pd.DataFrame:
    """One cleaned row per raw Support row (duplicates still present)."""
    ids = raw["Ticket ID"].map(clean_id)
    out = pd.DataFrame({
        "row": raw.index + 2,  # Excel row number, for tracing back
        "refund_id": ids.map(lambda t: t[0]),
        "revised": ids.map(lambda t: t[1]),
        "raw_id": raw["Ticket ID"],
        "agent": raw["Agent"].map(clean_agent),
        "agent_display": raw["Agent"].map(clean_text),
        "route": raw["Route"].map(clean_text),
        "amount": to_amount(raw["Refund Amount (INR)"]),
        "request_date": dates(raw["Request Date"], "Support", "Request Date"),
        "last_updated": dates(raw["Last Updated"], "Support", "Last Updated"),
        "status": raw["Status"].map(clean_text),
        "handled_by": raw["Handled By"].map(clean_text),
        "channel": raw["Channel"].map(clean_text),
        "note": raw["Notes"].map(clean_text),
    })
    _require_ids(out, "Support")
    return out


def clean_finance(raw: pd.DataFrame) -> pd.DataFrame:
    """One cleaned row per raw Finance row (duplicates still present)."""
    ids = raw["Ref No"].map(clean_id)
    out = pd.DataFrame({
        "row": raw.index + 2,
        "refund_id": ids.map(lambda t: t[0]),
        "revised": ids.map(lambda t: t[1]),
        "raw_id": raw["Ref No"],
        "agent": raw["Agent Name"].map(clean_agent),
        "agent_display": raw["Agent Name"].map(clean_text),
        "route": raw["Sector"].map(clean_text),
        "paid": to_amount(raw["Amount Paid (INR)"]),
        "deduction": to_amount(raw["Deduction (INR)"]),
        "received_on": dates(raw["Received On"], "Finance", "Received On"),
        "processed_on": dates(raw["Processed On"], "Finance", "Processed On"),
        "status": raw["Payout Status"].map(clean_text),
        "approved_by": raw["Approved By"].map(clean_text),
        "remark": raw["Remarks"].map(clean_text),
    })
    _require_ids(out, "Finance")
    return out


def _require_ids(df: pd.DataFrame, sheet: str) -> None:
    bad = df[df["refund_id"].isna()]
    if len(bad):
        raise ValueError(f"{sheet}: could not read an ID on rows {bad['row'].tolist()}")


def dedupe(df: pd.DataFrame, latest_col: str) -> pd.DataFrame:
    """Keep one row per ID: the one with the latest `latest_col`.

    Blank dates lose to real ones. On a tie, the later row in the sheet wins.
    The `revised` flag is kept if any copy of the ID carried it.
    """
    revised_any = df.groupby("refund_id")["revised"].any()
    ordered = df.sort_values([latest_col, "row"], na_position="first", kind="stable")
    kept = ordered.drop_duplicates("refund_id", keep="last").copy()
    kept["revised"] = kept["refund_id"].map(revised_any)
    return kept.sort_values("refund_id").reset_index(drop=True)
