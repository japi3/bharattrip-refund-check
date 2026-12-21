"""Streamlit pieces for the AI parts: agent message, draft from an exception, review queue.

Kept apart from app.py so the daily-check page stays simple. Nothing here sends anything.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone

import pandas as pd
import streamlit as st

from . import ai, config
from .ai import AIUnavailable
from .assistant import (MATCHED, NEEDS_REVIEW, SUGGESTED_MATCH, SUGGESTED_NEW, Draft,
                        build_facts, draft_reply, find_refund, known_agents, read_message,
                        read_note, unclear_notes)
from .rules import RULES

DRAFT_RULES = ["3", "4", "5", "6a"]
STATUS_BOX = {MATCHED: st.success, SUGGESTED_MATCH: st.info, SUGGESTED_NEW: st.info,
              NEEDS_REVIEW: st.warning}
FIELD_LABELS = {"agent_name": "Agent", "refund_id": "Refund ID", "route": "Route",
                "cancel_date_from": "Cancelled / asked from", "cancel_date_to": "… to",
                "amount_mentioned": "Amount mentioned", "intent": "What they want",
                "language": "Language", "missing": "Not given"}


def client() -> ai.AIClient:
    if "ai_client" not in st.session_state:
        st.session_state["ai_client"] = ai.default_client()
    return st.session_state["ai_client"]


def ai_status() -> bool:
    ok, msg = client().available()
    if ok and os.environ.get("REFUND_HOSTED") and config.AI_BACKEND == "ollama":
        msg += (" This hosted copy runs it on a free CPU server, so each AI step can take up to "
                "a minute.")
    (st.caption if ok else st.error)(("🟢 " if ok else "") + msg +
                                     ("" if ok else " The daily check still works without it."))
    return ok


def _queue() -> list[dict]:
    return st.session_state.setdefault("queue", [])


def _log_approval(kind: str, refund_id: str | None, text: str) -> None:
    path = config.LOG_DIR / "approved_drafts.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "kind": kind, "refund_id": refund_id, "text": text},
                            ensure_ascii=False) + "\n")


# ---------- shared: show a draft with its facts and fact check ----------

def show_draft(draft: Draft, key: str, refund_id: str | None) -> None:
    if draft.status == "blocked":
        st.warning(draft.message)
        return
    if draft.status == "ok":
        st.success(f"{draft.message} (attempt {draft.attempts})")
    else:
        st.error(draft.message)
    st.text_area("Draft (edit if needed)", draft.text or "", height=140, key=f"{key}_text")
    left, right = st.columns(2)
    with left:
        st.markdown("**Facts the AI was given**")
        st.dataframe(pd.DataFrame(
            [(k, ", ".join(v) if isinstance(v, list) else ("" if v is None else str(v)))
             for k, v in draft.facts.values.items()], columns=["Fact", "Value"]),
            hide_index=True, width="stretch")
    with right:
        st.markdown("**Fact check** (every ₹ amount, number, date and RF-ID in the draft)")
        found = pd.DataFrame(draft.check.found if draft.check else [],
                             columns=["kind", "text", "ok"])
        if found.empty:
            st.caption("No amounts, dates or IDs in the draft.")
        else:
            st.dataframe(found.rename(columns={"kind": "Kind", "text": "In draft",
                                               "ok": "Matches a fact"}),
                         hide_index=True, width="stretch")
    if draft.status == "ok":
        if st.button("✅ Approve & copy", key=f"{key}_approve", type="primary"):
            final = st.session_state.get(f"{key}_text", draft.text)
            _log_approval(key, refund_id, final)
            st.session_state[f"{key}_approved"] = final
        if f"{key}_approved" in st.session_state:
            st.caption("Approved. Copy it (icon at top right) and send it yourself - "
                       "nothing is sent from here.")
            st.code(st.session_state[f"{key}_approved"], language=None, wrap_lines=True)


# ---------- Agent message ----------

def agent_message_tab(result) -> None:
    rec = result.rec
    st.write("Paste an agent's email or WhatsApp. The AI reads it into fixed fields; the rules "
             "find the refund; the AI drafts a reply from the record; the rules fact-check it. "
             "You approve and send it yourself.")
    ready = ai_status()
    with st.form("message_form"):
        c = st.columns([2, 1, 1])
        sender = c[0].text_input("From (agency or person)", key="msg_sender")
        channel = c[1].selectbox("Channel", ["email", "whatsapp", "phone note"], key="msg_channel")
        received = c[2].date_input("Received on", value=result.snapshot.date(), key="msg_date",
                                   format="DD/MM/YYYY")
        text = st.text_area("Message", height=120, key="msg_text",
                            placeholder="e.g. Bhai refund ka kya hua? BLR-MAA wala...")
        submitted = st.form_submit_button("Read message", type="primary", disabled=not ready)
    if submitted:
        if not text.strip():
            st.warning("Paste a message first.")
        else:
            try:
                with st.spinner("AI is reading the message..."):
                    reading = read_message(client(), text, channel, received, sender or None,
                                           known_agents(rec))
            except AIUnavailable as exc:
                st.error(str(exc))
                return
            outcome = find_refund(reading, rec, received, channel)
            item = {"id": len(_queue()) + 1, "received": received, "sender": sender,
                    "channel": channel, "text": text, "reading": reading, "outcome": outcome,
                    "confirmed": outcome.refund_id if outcome.status == MATCHED else None,
                    "new_ticket_ok": False, "draft": None}
            _queue().append(item)
            st.session_state["current_msg"] = item["id"]

    item = next((q for q in _queue() if q["id"] == st.session_state.get("current_msg")), None)
    if item:
        show_message(item, rec, result)


def show_message(item: dict, rec, result) -> None:
    reading, outcome = item["reading"], item["outcome"]
    st.markdown("#### 1. What the AI read")
    st.caption("Read by AI, then checked by rules. Anything not written in the message is "
               "dropped.")
    shown = {FIELD_LABELS[k]: (", ".join(v) if isinstance(v, list) else v)
             for k, v in reading.fields.items()}
    st.dataframe(pd.DataFrame([(k, "" if v is None else str(v)) for k, v in shown.items()],
                              columns=["Field", "Value"]), hide_index=True, width="content",
                 key=f"fields_{item['id']}")
    for issue in reading.issues:
        st.warning(issue)

    st.markdown("#### 2. Which refund (decided by rules)")
    STATUS_BOX[outcome.status](f"**{outcome.status}** - {outcome.reason}")
    if outcome.candidates is not None and len(outcome.candidates):
        st.dataframe(outcome.candidates, hide_index=True, width="stretch",
                     key=f"cands_{item['id']}")
    if outcome.info_request:
        st.markdown("Draft asking the agent for what's missing (template, no AI):")
        st.code(outcome.info_request, language=None, wrap_lines=True)

    k = f"m{item['id']}"
    if outcome.status == SUGGESTED_MATCH and not item["confirmed"]:
        if st.button(f"Confirm {outcome.refund_id} is this refund", key=f"{k}_confirm"):
            item["confirmed"] = outcome.refund_id
            st.rerun()
    if outcome.status == NEEDS_REVIEW and outcome.candidates is not None \
            and len(outcome.candidates) and not item["confirmed"]:
        pick = st.selectbox("Pick the right refund", outcome.candidates["Refund ID"].tolist(),
                            key=f"{k}_pick")
        if st.button("Confirm this refund", key=f"{k}_confirm_pick"):
            item["confirmed"] = pick
            st.rerun()
    if outcome.status == SUGGESTED_NEW:
        st.markdown("Pre-filled Support row (check it, then add it to the tracker yourself):")
        st.dataframe(pd.DataFrame([outcome.new_ticket]).fillna(""), hide_index=True,
                     width="stretch",
                     key=f"new_{item['id']}")
        if not item["new_ticket_ok"] and st.button("Confirm new ticket", key=f"{k}_new"):
            item["new_ticket_ok"] = True
            st.rerun()

    st.markdown("#### 3. Draft reply")
    can_draft = bool(item["confirmed"]) or item["new_ticket_ok"]
    if not can_draft:
        st.caption("A reply is drafted only after an exact ID match, or after you confirm the "
                   "refund or the new ticket above.")
        return
    if item["confirmed"]:
        st.caption(f"Replying about {item['confirmed']}"
                   + (" (confirmed by you)" if outcome.status != MATCHED else ""))
    if st.button("Draft reply", key=f"{k}_draft", type="primary"):
        try:
            with st.spinner("AI is drafting; rules will check it..."):
                facts = build_facts(rec, item["confirmed"], reading.fields["language"],
                                    new_ticket=None if item["confirmed"] else outcome.new_ticket,
                                    exceptions=result.exceptions)
                item["draft"] = draft_reply(client(), facts, item["text"])
            for suffix in ("_reply_text", "_reply_approved"):  # fresh draft, fresh box
                st.session_state.pop(k + suffix, None)
        except AIUnavailable as exc:
            st.error(str(exc))
    if item["draft"]:
        show_draft(item["draft"], f"{k}_reply", item["confirmed"] or
                   outcome.new_ticket["Ticket ID"])


# ---------- Draft from an exception row ----------

# What each draftable problem means, in the words an ops user would use
DRAFT_REASONS = {
    "3": "Agent was told it's paid, but Finance hasn't paid it yet",
    "4": "Ticket closed as done, but Finance declined the refund",
    "5": "Finance has finished it, but the ticket still shows it open",
    "6a": "Agent was quoted more than Finance will pay (a deduction applies)",
}


def exception_draft(result, shown: pd.DataFrame) -> None:
    eligible = shown[shown["Rule"].isin(DRAFT_RULES)]
    n = eligible["Refund ID"].nunique()
    title = (f"✉️ Draft a message to the agent: {n} refund{'s' if n != 1 else ''} in this view "
             f"need{'s' if n == 1 else ''} one")
    with st.expander(title):
        if eligible.empty:
            st.caption("No refunds in the current filter need a message to the agent.")
            return
        lines = [f"- {DRAFT_REASONS[r]}: **{eligible.loc[eligible['Rule'] == r, 'Refund ID'].nunique()}**"
                 for r in DRAFT_RULES if (eligible["Rule"] == r).any()]
        st.markdown(f"Showing **{n}** refund{'s' if n != 1 else ''} where the agent needs a "
                    "correction or an update:\n" + "\n".join(lines))
        options = sorted(eligible["Refund ID"].unique())
        labels = {rid: rid + " - " + "; ".join(
            DRAFT_REASONS[r] for r in eligible.loc[eligible["Refund ID"] == rid, "Rule"])
            for rid in options}
        rid = st.selectbox("Refund", options, format_func=labels.get, key="exdraft_pick")
        if not ai_status():
            return
        if st.button("Draft message to agent", key="exdraft_go"):
            try:
                with st.spinner("AI is drafting; rules will check it..."):
                    facts = build_facts(result.rec, rid, "english", exceptions=result.exceptions)
                    st.session_state["exdraft"] = (rid, draft_reply(client(), facts))
                for suffix in ("_text", "_approved"):
                    st.session_state.pop(f"ex_{rid}{suffix}", None)
            except AIUnavailable as exc:
                st.error(str(exc))
        saved = st.session_state.get("exdraft")
        if saved and saved[0] == rid:
            show_draft(saved[1], f"ex_{rid}", rid)


# ---------- Review queue ----------

def review_queue_tab(result) -> None:
    st.write("Everything waiting for a person. Kept for this session only (v1 writes nothing "
             "back to the trackers).")

    waiting = [q for q in _queue() if not (q["confirmed"] or q["new_ticket_ok"])
               or (q["draft"] and q["draft"].status == "write manually")]
    st.markdown(f"#### Agent messages waiting ({len(waiting)})")
    if waiting:
        rows = [{"#": q["id"], "Received": q["received"].strftime("%d %b"),
                 "From": q["sender"] or "-", "Channel": q["channel"],
                 "Status": ("Draft failed - write manually" if q["draft"] and
                            q["draft"].status == "write manually" else q["outcome"].status),
                 "Why": q["outcome"].reason, "Message": q["text"][:80]} for q in waiting]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", key="queue_msgs")
        pick = st.selectbox("Open message", [q["id"] for q in waiting], key="queue_open")
        if st.button("Open in Agent message tab", key="queue_open_go"):
            st.session_state["current_msg"] = pick
            st.info("Opened - switch to the Agent message tab.")
    else:
        st.caption("No agent messages waiting.")

    n_conf = result.conflicts["Refund ID"].nunique()
    st.markdown(f"#### Conflicting duplicates ({n_conf})")
    st.caption("Pick the right copy for each - see the 'Conflicting duplicates' tab." if n_conf
               else "None.")

    notes = unclear_notes(result.rec)
    st.markdown(f"#### Unclear Support notes ({int(notes['Refunds'].sum()) if len(notes) else 0}"
                " refunds)")
    st.caption("Closed tickets whose note doesn't say paid or declined. The AI can suggest a "
               "meaning; the rows stay flagged until a person confirms. Suggestions never "
               "change the check's results.")
    if notes.empty:
        return
    if st.button("Get AI suggestions", key="notes_ai") and ai_status():
        try:
            with st.spinner("AI is reading the notes..."):
                st.session_state["note_suggestions"] = {
                    (r.Status, r.Note): read_note(client(), r.Status, r.Note)
                    for r in notes.itertuples()}
        except AIUnavailable as exc:
            st.error(str(exc))
    sugg = st.session_state.get("note_suggestions", {})
    table = notes.copy()
    table["AI suggests"] = [
        (f"{s['meaning']} ({'confident' if s['confident'] else 'not sure'})" if s else "")
        for s in (sugg.get((r.Status, r.Note)) for r in notes.itertuples())]
    table["AI reason"] = [(s or {}).get("reason", "") for s in
                          (sugg.get((r.Status, r.Note)) for r in notes.itertuples())]
    st.dataframe(table, hide_index=True, width="stretch", key="notes_table")
