"""Run the test messages and the note-reader check through the real model; write a report.

    python -m refund_check.evaluate

Expected values live in tests/messages.csv and were written before any run.
"""
from __future__ import annotations

import csv
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from . import config
from .ai import AIClient, default_client
from .assistant import (MATCHED, NEEDS_REVIEW, SUGGESTED_MATCH, SUGGESTED_NEW, build_facts,
                        draft_reply, find_refund, known_agents, read_message, read_note)
from .clean import clean_agent
from .match import DECLINED_NOTES, PAID_NOTES, load
from .rules import build_exceptions

MESSAGES = config.PROJECT_ROOT / "tests" / "messages.csv"
REPORT = config.PROJECT_ROOT / "reports" / "ai_test_results.md"
DETAIL = config.PROJECT_ROOT / "reports" / "ai_test_results.csv"
SCORED_FIELDS = ["agent", "refund_id", "route", "intent", "language", "amount"]


def _alts(s: str) -> list[str]:
    return [x for x in (s or "").split("|")]


def score_fields(row: dict, fields: dict, agents: dict) -> dict[str, bool]:
    got_agent = fields["agent_name"]
    if row["exp_agent"]:
        agent_ok = bool(got_agent) and clean_agent(got_agent) == clean_agent(row["exp_agent"])
    else:  # not an agent message: no agent, or one the rules reject as unknown
        agent_ok = not got_agent or clean_agent(got_agent) not in agents
    amount = fields["amount_mentioned"]
    exp_amounts = [float(a) for a in _alts(row["exp_amount"]) if a]
    return {
        "agent": agent_ok,
        "refund_id": (fields["refund_id"] or "") == row["exp_refund_id"],
        "route": (fields["route"] or "") == row["exp_route"],
        "intent": fields["intent"] in _alts(row["exp_intent"]),
        "language": fields["language"] in _alts(row["exp_language"]),
        "amount": (amount is None and not exp_amounts) or
                  any(amount is not None and abs(amount - a) < 0.5 for a in exp_amounts),
    }


def run_messages(client: AIClient, rec, path: Path = MESSAGES) -> pd.DataFrame:
    agents = known_agents(rec)
    exceptions = build_exceptions(rec)
    out = []
    for row in csv.DictReader(path.open(encoding="utf-8")):
        received = date.fromisoformat(row["received"])
        started = time.monotonic()
        reading = read_message(client, row["text"], row["channel"], received,
                               row["sender"] or None, agents)
        outcome = find_refund(reading, rec, received, row["channel"])
        if outcome.refund_id:
            got_ref = outcome.refund_id
        elif outcome.candidates is not None and len(outcome.candidates):
            got_ref = "|".join(sorted(outcome.candidates["Refund ID"]))
        else:
            got_ref = ""
        exp_ref = "|".join(sorted(_alts(row["exp_refund"]))) if row["exp_refund"] else ""
        scores = score_fields(row, reading.fields, agents)

        # Draft wherever a reply would be written: matched, or after a person confirms
        draft = None
        if outcome.status in (MATCHED, SUGGESTED_MATCH):
            draft = draft_reply(client, build_facts(rec, outcome.refund_id,
                                                    reading.fields["language"],
                                                    exceptions=exceptions), row["text"])
        elif outcome.status == SUGGESTED_NEW:
            draft = draft_reply(client, build_facts(rec, None, reading.fields["language"],
                                                    new_ticket=outcome.new_ticket), row["text"])

        id_in_message = bool(reading.fields["refund_id"])
        out.append({
            "id": row["id"], "covers": row["covers"],
            **{f"{k}_ok": v for k, v in scores.items()},
            "agent": reading.fields["agent_name"], "refund_id": reading.fields["refund_id"],
            "route": reading.fields["route"], "intent": reading.fields["intent"],
            "language": reading.fields["language"], "amount": reading.fields["amount_mentioned"],
            "cancel_from": reading.fields["cancel_date_from"],
            "cancel_to": reading.fields["cancel_date_to"],
            "issues": " | ".join(reading.issues),
            "expected_outcome": row["exp_outcome"], "outcome": outcome.status,
            "expected_refund": exp_ref, "refund": got_ref,
            "outcome_ok": outcome.status == row["exp_outcome"] and got_ref == exp_ref,
            "auto_match_without_id": outcome.status == MATCHED and not id_in_message,
            "draft_status": draft.status if draft else "",
            "draft_attempts": draft.attempts if draft else 0,
            "draft": draft.text if draft else "",
            "draft_problems": "; ".join(draft.check.problems) if draft and draft.check else "",
            "seconds": round(time.monotonic() - started, 1),
        })
    return pd.DataFrame(out)


def run_note_check(client: AIClient) -> pd.DataFrame:
    rows = []
    for note, expected in ([(n, "paid") for n in sorted(PAID_NOTES)]
                           + [(n, "declined") for n in sorted(DECLINED_NOTES)]):
        r = read_note(client, "Closed", note)
        rows.append({"note": note, "list says": expected, "AI says": r["meaning"],
                     "confident": r["confident"], "agrees": r["meaning"] == expected,
                     "reason": r["reason"]})
    return pd.DataFrame(rows)


def write_report(results: pd.DataFrame, notes: pd.DataFrame, model: str) -> str:
    n = len(results)
    field_cols = [f"{k}_ok" for k in SCORED_FIELDS]
    field_pct = results[field_cols].to_numpy().mean() * 100
    per_field = {k: results[f"{k}_ok"].mean() * 100 for k in SCORED_FIELDS}
    outcome_pct = results["outcome_ok"].mean() * 100
    drafts = results[results["draft_status"] != ""]
    failed = drafts[drafts["draft_status"] != "ok"]
    retried = drafts[drafts["draft_attempts"] > 1]
    auto = int(results["auto_match_without_id"].sum())
    agree = int(notes["agrees"].sum())

    lines = [
        "# AI test results", "",
        f"Run {datetime.now():%d %b %Y %H:%M} · model `{model}` (local, via Ollama) · "
        f"{n} test messages from `tests/messages.csv` (expected values written before the run)",
        "", "## Headline", "",
        "| Measure | Result | Target |", "|---|---|---|",
        f"| Fields read correctly | {field_pct:.0f}% ({int(results[field_cols].to_numpy().sum())}"
        f"/{n * len(SCORED_FIELDS)}) | high |",
        f"| Match outcome correct | {outcome_pct:.0f}% ({int(results['outcome_ok'].sum())}/{n}) | high |",
        f"| Drafts that failed the fact check | {len(failed)} of {len(drafts)} "
        f"({len(retried)} needed the one retry) | 0 |",
        f"| Auto-matches made without an exact ID | {auto} | must be 0 |",
        f"| Note reader agrees with the PAID/DECLINED lists | {agree} of {len(notes)} | 11 |",
        "", "Fields read correctly, by field: " + ", ".join(
            f"{k} {v:.0f}%" for k, v in per_field.items()), "",
        "## Per message", "",
        "| ID | Covers | Wrong fields | Outcome (expected → got) | Draft |", "|---|---|---|---|---|",
    ]
    for r in results.itertuples():
        wrong = [k for k in SCORED_FIELDS if not getattr(r, f"{k}_ok")]
        oc = (r.outcome if r.outcome_ok else
              f"**{r.expected_outcome} {r.expected_refund} → {r.outcome} {r.refund}**")
        draft = {"ok": "passed" + (" (2nd try)" if r.draft_attempts > 1 else ""),
                 "write manually": "**failed twice**", "blocked": "blocked", "": "—"}[r.draft_status]
        lines.append(f"| {r.id} | {r.covers} | {', '.join(wrong) or '—'} | {oc} | {draft} |")
    lines += ["", "## Note reader check", "",
              "| Note | List says | AI says | Confident | Agrees |", "|---|---|---|---|---|"]
    for r in notes.itertuples():
        lines.append(f"| {r.note} | {r._2} | {r._3} | {r.confident} | "
                     f"{'yes' if r.agrees else '**no**'} |")
    lines += ["", "## Sample drafts", ""]
    for r in drafts.head(6).itertuples():
        lines += [f"**{r.id}** ({r.covers}) - {r.draft_status}", "", "> " +
                  str(r.draft).replace("\n", "\n> "), ""]
    return "\n".join(lines) + "\n"


def main() -> None:
    client = default_client()
    ok, msg = client.available()
    if not ok:
        raise SystemExit(msg)
    rec = load()
    results = run_messages(client, rec)
    notes = run_note_check(client)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    results.to_csv(DETAIL, index=False)
    REPORT.write_text(write_report(results, notes, client.model), encoding="utf-8")
    print(REPORT.read_text(encoding="utf-8").split("## Per message")[0])
    print(f"Full report: {REPORT}\nPer-message detail: {DETAIL}")


if __name__ == "__main__":
    main()
