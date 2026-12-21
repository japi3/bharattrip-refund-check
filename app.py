"""Refund check - daily screen for the ops team.

    ./.venv/bin/streamlit run app.py
"""
import hashlib

import pandas as pd
import streamlit as st

from refund_check import config
from refund_check.match import InputError
from refund_check import ui_ai
from refund_check.views import (ALL_RULES, CheckResult, diff_columns, filter_exceptions,
                                rule_label, run_check, table_height)

st.set_page_config(page_title="Refund check", page_icon="🧾", layout="wide")

# Short columns first so priority, owner and age are visible without scrolling
SCREEN_COLUMNS = ["Refund ID", "Priority", "Rule", "Exception", "Owner name", "Owner team",
                  "Days open", "Problem in plain words", "Support says", "Finance says", "Tags"]
PRIORITY_STYLE = {"High": "background-color: #F8CBAD; color: #000",
                  "Medium": "background-color: #FFE699; color: #000",
                  "Low": "background-color: #E2EFDA; color: #000"}


@st.cache_data(show_spinner=False, max_entries=8)
def cached_check(data: bytes, source_name: str, snapshot: str) -> CheckResult:
    return run_check(data, source_name, snapshot)


st.title("Refund check: Support vs Finance")
st.caption("Compares the two trackers and lists every place they disagree, with an owner "
           "for each. Read-only: nothing in your file is changed and nothing is sent.")

# ---------- 1. Inputs ----------
left, right = st.columns([3, 1])
uploaded = left.file_uploader(
    "Tracker workbook (.xlsx with 'Support_Tracker' and 'Finance_Tracker' sheets)",
    type=["xlsx"], key="upload")
snapshot = right.date_input(
    "Count days up to", value=config.SNAPSHOT_DATE.date(), key="snapshot", format="DD/MM/YYYY",
    help="'Days open' and waiting periods are counted to this date. Use today's date for "
         "live data; the sample file is a snapshot from 30 Jun 2026.")
if uploaded is None:
    left.caption(f"No file uploaded - the sample file ({config.DATA_FILE.name}) will be used.")

if uploaded is not None:
    data, name = uploaded.getvalue(), uploaded.name
else:
    data, name = config.DATA_FILE.read_bytes(), config.DATA_FILE.name
current = (hashlib.sha256(data).hexdigest(), str(snapshot))  # what is on screen now

if st.button("Run check", type="primary", key="run"):
    try:
        with st.spinner("Checking..."):
            st.session_state["result"] = cached_check(data, name, str(snapshot))
        st.session_state.pop("error", None)
    except InputError as exc:
        st.session_state.pop("result", None)
        st.session_state["error"] = str(exc)
    st.session_state["ran_with"] = current

# An error belongs to the file and date it came from: once either changes, it is stale.
if "error" in st.session_state and current == st.session_state.get("ran_with"):
    st.error(f"This file can't be checked. {st.session_state['error']}")
    st.stop()

result: CheckResult | None = st.session_state.get("result")
if result is None:
    st.info("Upload the trackers (or use the sample file) and press **Run check**.")
    st.stop()

# Warn if the inputs on screen are not the ones the results came from
if current != st.session_state.get("ran_with"):
    st.warning("The file or date has changed since the last run. Press **Run check** to update.")

# ---------- 2. Overview ----------
f = result.facts
st.subheader(f"Results for {result.source_name}, days counted to "
             f"{result.snapshot:%d %b %Y}")
m = st.columns(5)
m[0].metric("Refunds checked", f["refunds"],
            help=f"Support {f['support_rows']} rows → {f['support_refunds']} refunds; "
                 f"Finance {f['finance_rows']} rows → {f['finance_refunds']} refunds")
m[1].metric("In both trackers", f["in_both"],
            help=f"Support only: {f['support_only']} · Finance only: {f['finance_only']}")
m[2].metric("Refunds needing action", f["refunds_flagged"])
m[3].metric("Exception rows", f["exception_rows"])
m[4].metric("High priority rows", f["high_rows"])

st.download_button(
    "⬇ Download Excel report", data=result.xlsx, key="download_xlsx",
    file_name=f"exceptions_{result.snapshot:%Y-%m-%d}.xlsx", type="primary",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    help="Summary, the full exceptions worklist with columns to fill in, and the "
         "conflicting duplicates.")

tab_ex, tab_rules, tab_conf, tab_msg, tab_queue = st.tabs(
    ["Exceptions", "Count by rule",
     f"Conflicting duplicates ({result.conflicts['Refund ID'].nunique()})",
     "Agent message (AI)", "Review queue"])

# ---------- 3. Exceptions ----------
with tab_ex:
    ex = result.exceptions
    c = st.columns([1, 2, 1, 1.4, 1.6])
    priorities = c[0].multiselect("Priority", ["High", "Medium", "Low"], key="f_priority",
                                  placeholder="All")
    rules = c[1].multiselect("Rule", [r for r in ALL_RULES if r in set(ex["Rule"])],
                             format_func=rule_label, key="f_rule", placeholder="All")
    teams = c[2].multiselect("Owner team", sorted(ex["Owner team"].unique()), key="f_team",
                             placeholder="All")
    owners = c[3].multiselect("Owner name", sorted(n for n in ex["Owner name"].unique() if n),
                              key="f_owner", placeholder="All")
    search = c[4].text_input("Search", placeholder="Refund ID (e.g. RF1245) or any word",
                             key="f_search")
    shown = filter_exceptions(ex, priorities, rules, teams, owners, search)

    st.caption(f"Showing {len(shown)} of {len(ex)} rows · {shown['Refund ID'].nunique()} "
               f"refunds · sorted High → Low, then oldest first")
    view = shown[SCREEN_COLUMNS].style.apply(
        lambda col: [PRIORITY_STYLE.get(v, "") for v in col], subset=["Priority"])
    st.dataframe(
        view, hide_index=True, width="stretch", height=table_height(len(shown)),
        key="exceptions_table",
        column_config={
            "Refund ID": st.column_config.TextColumn(width="small", pinned=True),
            "Priority": st.column_config.TextColumn(width="small"),
            "Rule": st.column_config.TextColumn(width="small"),
            "Problem in plain words": st.column_config.TextColumn(width="large"),
            "Support says": st.column_config.TextColumn(width="medium"),
            "Finance says": st.column_config.TextColumn(width="medium"),
            "Days open": st.column_config.NumberColumn(width="small"),
        })
    st.download_button(
        "Download these rows (CSV)", key="download_csv",
        data=shown.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"exceptions_filtered_{result.snapshot:%Y-%m-%d}.csv", mime="text/csv")
    ui_ai.exception_draft(result, shown)

# ---------- 4. Count by rule ----------
with tab_rules:
    st.dataframe(result.counts, hide_index=True, width="stretch", key="counts_table")

# ---------- 5. Conflicting duplicates ----------
with tab_conf:
    conf = result.conflicts
    if conf.empty:
        st.success("No conflicting duplicates in this file.")
    else:
        st.write("These refunds appear more than once in a tracker with the same latest date, "
                 "and the copies disagree (**red cells**). The check can't tell which copy is "
                 "right, so it hasn't judged them on anything that depends on it. Pick the right "
                 "copy, delete the other row in the tracker, then run the check again.")

        def highlight(row: pd.Series):
            red = diff_columns(row["Differs on"])
            return ["background-color: #FFC7CE; color: #9C0006; font-weight: 600"
                    if col in red else "" for col in row.index]

        st.dataframe(
            conf.style.apply(highlight, axis=1).format(
                {"Amount (₹)": "{:,.0f}", "Deduction (₹)": "{:,.0f}",
                 "Request / received": lambda d: "" if pd.isna(d) else f"{d:%d %b %Y}"},
                na_rep=""),
            hide_index=True, width="stretch", key="conflicts_table",
            height=table_height(len(conf), cap=900))

# ---------- 6. Agent message (AI) ----------
with tab_msg:
    ui_ai.agent_message_tab(result)

# ---------- 7. Review queue ----------
with tab_queue:
    ui_ai.review_queue_tab(result)
