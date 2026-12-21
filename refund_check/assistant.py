"""Part 2: the agent message assistant.

  1. AI reads the message into fixed fields          (read_message)
  2. Rules check what the AI read                     (validate_reading)
  3. Rules find the refund - never the AI            (find_refund)
  4. Rules build the facts; AI drafts a reply         (build_facts, draft_reply)
  5. Rules fact-check the draft                       (fact_check)
A person approves and sends. Nothing is sent from here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from . import config
from .ai import AIClient
from .clean import clean_agent, clean_id
from .match import Reconciled
from .rules import RULES, _blank, build_exceptions, inr

INTENTS = ["new_request", "status_chase", "amount_dispute", "decline_query", "other"]
LANGUAGES = ["english", "hindi", "hinglish", "other"]
FIELDS = ["agent_name", "refund_id", "route", "cancel_date_from", "cancel_date_to",
          "amount_mentioned", "intent", "language", "missing"]

_STR_OR_NULL = {"type": ["string", "null"]}
READ_SCHEMA = {
    "type": "object",
    "properties": {
        "agent_name": _STR_OR_NULL,
        "refund_id": _STR_OR_NULL,
        "route": _STR_OR_NULL,
        "cancel_date_from": _STR_OR_NULL,
        "cancel_date_to": _STR_OR_NULL,
        "amount_mentioned": {"type": ["number", "null"]},
        "intent": {"type": "string", "enum": INTENTS},
        "language": {"type": "string", "enum": LANGUAGES},
        "missing": {"type": "array", "items": {"type": "string"}},
    },
    "required": FIELDS,
}

READ_SYSTEM = """You read messages that travel agents send to BharatTrip's refund team and fill in fixed fields. You only read; you never decide anything.

Fill only what the message (or its sender line) actually says. Use null for anything not stated. Never invent or guess.
- agent_name: the travel agency that sent it (from the sender line or a signature). null if the sender is not a travel agency, e.g. an internal BharatTrip staff note.
- refund_id: only if a refund/ticket number like RF-1234 is written in the message. Copy it exactly. Never make one up.
- route: the trip as two 3-letter airport codes, e.g. BLR-MAA. null if no route is written.
- cancel_date_from / cancel_date_to: the date range (YYYY-MM-DD) when the booking was cancelled or the refund was asked for, worked out from the message's words and the received date. Examples, if received on 2026-06-10 (a Wednesday): "last week" -> 2026-06-01 to 2026-06-07; "2 hafte ho gaye" / "2 weeks ago" -> 2026-05-27 to 2026-05-27; "kal" / "yesterday" -> 2026-06-09 to 2026-06-09; "last month" -> 2026-05-01 to 2026-05-31. Never after the received date. null if the message gives no timing.
- amount_mentioned: a rupee amount written in the message, as a number. null if none.
- intent: new_request (asking for a refund for the first time), status_chase (asking where an existing refund is), amount_dispute (amount received or quoted is wrong or less), decline_query (asking why it was refused), other.
- language: english if the sentences are English (names, codes and IDs don't count); hinglish only if it contains Hindi words written in Latin letters, like "kya", "hua", "bhai", "nahi", "kab", "aaya"; hindi if written in Devanagari; other for anything else.
- missing: which of agent_name, refund_id, route the message did not give.
Messages may be in Hinglish and may have typos. Return only the JSON object."""


# ---------- 1-2. read and validate ----------

@dataclass
class Reading:
    fields: dict                       # cleaned fields after the rules' checks
    raw: dict | None                   # exactly what the AI returned (parsed), for display
    issues: list[str] = field(default_factory=list)  # what the rules rejected or doubted
    needs_review: bool = False         # set when the AI output can't be trusted at all


def message_prompt(text: str, channel: str, received: date, sender: str | None) -> str:
    return (f"Sender: {sender or '(not given)'}\nChannel: {channel}\n"
            f"Received on: {received:%Y-%m-%d}\n\nMessage:\n{text.strip()}")


def read_message(client: AIClient, text: str, channel: str, received: date,
                 sender: str | None, known_agents: dict[str, str]) -> Reading:
    reply = client.ask("read_message", READ_SYSTEM,
                       message_prompt(text, channel, received, sender), READ_SCHEMA,
                       max_tokens=400)
    if reply.data is None:
        return Reading(fields=_empty_fields(), raw=None, needs_review=True,
                       issues=[f"The AI's answer could not be read ({reply.error}). "
                               "A person needs to read this message."])
    return validate_reading(reply.data, text, sender, received, known_agents)


def _empty_fields() -> dict:
    return {k: None for k in FIELDS} | {"intent": "other", "language": "other",
                                       "missing": ["agent_name", "refund_id", "route"]}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def validate_reading(data: dict, text: str, sender: str | None, received: date,
                     known_agents: dict[str, str]) -> Reading:
    """Rules applied to what the AI read. Anything not backed by the message is dropped."""
    f = _empty_fields()
    issues: list[str] = []
    source = f"{sender or ''}\n{text}"
    squashed_source = _squash(source)

    # Agent: must be written in the message/sender and be a known agent
    agent = data.get("agent_name")
    if isinstance(agent, str) and agent.strip():
        key = clean_agent(agent)
        if _squash(agent) not in squashed_source:
            issues.append(f"AI named agent '{agent}', which is not in the message. Ignored.")
        elif key not in known_agents:
            f["agent_name"] = agent.strip()
            issues.append(f"Agent '{agent.strip()}' is not a known agent in the trackers.")
        else:
            f["agent_name"] = known_agents[key]

    # Refund ID: RF-#### and the digits must be in the message (never invented)
    rid_raw = data.get("refund_id")
    if isinstance(rid_raw, str) and rid_raw.strip():
        rid, _ = clean_id(rid_raw)
        if not rid or not re.fullmatch(r"RF-\d{4}", rid):
            issues.append(f"'{rid_raw}' is not a refund ID (RF-####). Ignored.")
        elif not re.search(rf"\bRF\W*{rid[3:]}\b", source, re.IGNORECASE):
            issues.append(f"AI gave ID {rid}, which is not written in the message. Ignored.")
        else:
            f["refund_id"] = rid

    # Route: AAA-AAA and both codes written in the message
    route_raw = data.get("route")
    if isinstance(route_raw, str) and route_raw.strip():
        route = re.sub(r"\s*(?:-|–|—|/|\bTO\b|\s)\s*", "-", route_raw.strip().upper())
        if not re.fullmatch(r"[A-Z]{3}-[A-Z]{3}", route):
            issues.append(f"Route '{route_raw}' is not two airport codes (AAA-AAA). Ignored.")
        elif not all(re.search(rf"\b{code}\b", source, re.IGNORECASE) for code in route.split("-")):
            issues.append(f"AI gave route {route}, which is not written in the message. Ignored.")
        else:
            f["route"] = route

    # Dates: real dates, not after the message date
    for key in ("cancel_date_from", "cancel_date_to"):
        value = data.get(key)
        if value in (None, ""):
            continue
        try:
            d = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
        except ValueError:
            issues.append(f"{key} '{value}' is not a date. Ignored.")
            continue
        if d > received:
            issues.append(f"{key} {d:%d %b %Y} is after the message date. Ignored.")
            continue
        f[key] = d
    if f["cancel_date_from"] and f["cancel_date_to"] and f["cancel_date_from"] > f["cancel_date_to"]:
        f["cancel_date_from"], f["cancel_date_to"] = f["cancel_date_to"], f["cancel_date_from"]

    # Amount: a number that appears in the message
    amount = data.get("amount_mentioned")
    if isinstance(amount, (int, float)) and amount > 0:
        if _number_in_text(float(amount), text):
            f["amount_mentioned"] = float(amount)
        else:
            issues.append(f"AI gave amount {amount:,.0f}, which is not in the message. Ignored.")

    f["intent"] = data.get("intent") if data.get("intent") in INTENTS else "other"
    f["language"] = data.get("language") if data.get("language") in LANGUAGES else "other"
    f["missing"] = [k for k in ("agent_name", "refund_id", "route") if not f[k]]
    return Reading(fields=f, raw=data, issues=issues)


def _numbers(text: str) -> list[float]:
    out = []
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakh|lac)?\b", text, re.IGNORECASE):
        try:
            value = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        value *= {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lac": 1e5}.get(unit, 1)
        out.append(value)
    return out


def _number_in_text(value: float, text: str) -> bool:
    return any(abs(n - value) < 0.5 for n in _numbers(text))


# ---------- 3. find the refund (rules only) ----------

MATCHED, SUGGESTED_MATCH, SUGGESTED_NEW, NEEDS_REVIEW = (
    "Matched", "Suggested match", "Suggested: new request", "Needs review")


@dataclass
class Outcome:
    status: str
    reason: str
    refund_id: str | None = None            # matched or suggested refund
    candidates: pd.DataFrame | None = None  # shown to the person to pick from
    new_ticket: dict | None = None          # pre-filled row for a new request
    info_request: str | None = None         # template asking the agent for what's missing

    @property
    def automatic(self) -> bool:
        return self.status == MATCHED


def known_agents(rec: Reconciled) -> dict[str, str]:
    """cleaned name -> display name, from both trackers."""
    names: dict[str, str] = {}
    for df in (rec.support, rec.finance):
        for key, display in zip(df["agent"], df["agent_display"]):
            if key and key not in names:
                names[key] = " ".join(w if w.isupper() and len(w) > 1 else w
                                      for w in str(display).split()).strip()
    return names


def next_ticket_id(rec: Reconciled) -> str:
    return f"RF-{max(int(r[3:]) for r in rec.merged['refund_id']) + 1}"


def find_refund(reading: Reading, rec: Reconciled, received: date, channel: str,
                cfg=config) -> Outcome:
    f = reading.fields
    if reading.needs_review:
        return Outcome(NEEDS_REVIEW, reading.issues[0])

    if f["refund_id"]:
        rid = f["refund_id"]
        row = rec.merged[rec.merged["refund_id"] == rid]
        if row.empty:
            return Outcome(NEEDS_REVIEW, f"{rid} is not in either tracker.")
        r = row.iloc[0]
        record_agent = r["s_agent"] if isinstance(r["s_agent"], str) else r["f_agent"]
        if f["agent_name"] and clean_agent(f["agent_name"]) != record_agent:
            return Outcome(NEEDS_REVIEW, f"{rid} belongs to a different agent "
                                         f"({_display(r)}) than the sender "
                                         f"({f['agent_name']}). Check before replying.",
                           refund_id=rid)
        return Outcome(MATCHED, f"{rid} is written in the message and found in the trackers.",
                       refund_id=rid)

    agent_known = bool(f["agent_name"]) and clean_agent(f["agent_name"]) in known_agents(rec)
    missing = [k for k in ("agent_name", "route") if not f[k]]
    if not agent_known or missing:
        words = {"agent_name": "which agency sent it", "route": "the route (e.g. DEL-DXB)"}
        parts = []
        if f["agent_name"] and not agent_known:
            parts.append(f"'{f['agent_name']}' is not a known travel agent in the trackers.")
        if missing:
            parts.append("No refund ID, and the message doesn't say "
                         + " or ".join(words[k] for k in missing) + ".")
        if not agent_known:
            parts.append("If this is an internal note (e.g. Support saying Finance never got "
                         "refunds they closed), check the 'Missing in Finance' list (rule 1) "
                         "on the daily check instead.")
        ask = [k for k in ("agent_name", "route") if k in missing or
               (k == "agent_name" and not agent_known)]
        return Outcome(NEEDS_REVIEW, " ".join(parts),
                       info_request=info_request_draft(
                           f | {"agent_name": f["agent_name"] if agent_known else None}, ask))

    agent_key = clean_agent(f["agent_name"])

    start = pd.Timestamp(received) - pd.Timedelta(days=cfg.MATCH_WINDOW_DAYS)
    end = pd.Timestamp(received)
    s = rec.support
    cands = s[(s["agent"] == agent_key) & (s["route"].str.upper() == f["route"])
              & (s["request_date"] >= start) & (s["request_date"] <= end)]
    table = candidate_table(cands, rec)
    window = f"{start:%-d %b} and {end:%-d %b %Y}"

    if cands.empty:
        return Outcome(SUGGESTED_NEW,
                       f"No {f['route']} refund for {f['agent_name']} requested between "
                       f"{window}. Looks like a request that was never logged.",
                       candidates=table,
                       new_ticket=new_ticket_row(f, rec, received, channel))
    if len(cands) == 1:
        rid = cands["refund_id"].iloc[0]
        return Outcome(SUGGESTED_MATCH,
                       f"One {f['route']} refund for {f['agent_name']} requested between "
                       f"{window}: {rid}. Confirm it is the same refund.",
                       refund_id=rid, candidates=table)
    return Outcome(NEEDS_REVIEW,
                   f"{len(cands)} {f['route']} refunds for {f['agent_name']} requested between "
                   f"{window}. Pick the right one.", candidates=table)


def _display(r) -> str:
    return r["s_agent_display"] if isinstance(r["s_agent_display"], str) else r["f_agent_display"]


def candidate_table(cands: pd.DataFrame, rec: Reconciled) -> pd.DataFrame:
    fin = rec.finance.set_index("refund_id")
    rows = []
    for c in cands.sort_values("request_date", ascending=False).itertuples():
        f = fin.loc[c.refund_id] if c.refund_id in fin.index else None
        rows.append({
            "Refund ID": c.refund_id, "Requested": c.request_date.strftime("%d %b %Y"),
            "Support status": f"{c.status} · {c.note}", "Amount": inr(c.amount),
            "Finance status": "no record" if f is None else f"{f['status']} · {f['remark']}",
        })
    return pd.DataFrame(rows, columns=["Refund ID", "Requested", "Support status", "Amount",
                                       "Finance status"])


def new_ticket_row(f: dict, rec: Reconciled, received: date, channel: str) -> dict:
    """Pre-filled Support row for a person to confirm and paste into the tracker."""
    return {
        "Ticket ID": next_ticket_id(rec), "Agent": f["agent_name"], "Route": f["route"],
        "Refund Amount (INR)": f["amount_mentioned"],
        "Request Date": received.strftime("%d-%m-%Y"),
        "Last Updated": received.strftime("%d-%m-%Y"), "Status": "Working",
        "Handled By": "", "Channel": channel,
        "Notes": f"logged from {channel} message; amount to confirm with agent"
                 if f["amount_mentioned"] is None else f"logged from {channel} message",
    }


def info_request_draft(f: dict, missing: list[str]) -> str:
    """Template (no AI): ask the agent for what is missing. Contains no numbers or dates."""
    hinglish = f.get("language") in ("hinglish", "hindi")
    asks = {"agent_name": ("your agency name", "aapki agency ka naam"),
            "route": ("the route of the cancelled booking (for example DEL-DXB)",
                      "cancel booking ka route (jaise DEL-DXB)"),
            "refund_id": ("the refund ticket ID, if you have one",
                          "refund ticket ID, agar aapke paas hai")}
    items = [asks[k][1 if hinglish else 0] for k in missing + ["refund_id"]]
    greeting = f"Hi {f['agent_name']}," if f.get("agent_name") else "Hi,"
    if hinglish:
        return (f"{greeting} aapke message ke liye thanks. Refund dhoondhne ke liye please "
                f"yeh share kijiye: " + "; ".join(items) + ". - BharatTrip Refunds")
    return (f"{greeting} thanks for your message. So we can find this refund, please send us: "
            + "; ".join(items) + ". - BharatTrip Refunds")


# ---------- 4. facts and draft ----------

@dataclass
class Facts:
    values: dict              # passed to the AI, exactly
    allowed_amounts: set
    allowed_ids: set
    allowed_dates: set        # date objects
    blocked: str | None = None  # why no draft may be written for this refund


def build_facts(rec: Reconciled, refund_id: str | None, language: str,
                new_ticket: dict | None = None, exceptions: pd.DataFrame | None = None,
                cfg=config) -> Facts:
    """Rules pick the facts. The AI sees nothing else."""
    if new_ticket is not None:
        values = {"new_ticket_id": new_ticket["Ticket ID"], "agent": new_ticket["Agent"],
                  "route": new_ticket["Route"], "status": "new request logged, Support will "
                  "send it to Finance", "agent_language": language}
        amounts = {new_ticket["Refund Amount (INR)"]} - {None}
        return Facts(values, amounts, {new_ticket["Ticket ID"]}, set())

    row = rec.merged[rec.merged["refund_id"] == refund_id]
    if row.empty:
        raise KeyError(refund_id)
    r = row.iloc[0]
    if r["s_conflict"] or r["f_conflict"]:
        return Facts({}, set(), set(), set(),
                     blocked=f"{refund_id} has duplicate copies that disagree (rule 13). "
                             "Resolve them before replying, so the reply uses the right numbers.")
    exceptions = build_exceptions(rec, cfg) if exceptions is None else exceptions
    open_ex = exceptions.loc[exceptions["Refund ID"] == refund_id, "Rule"].tolist()

    s_amt = None if _blank(r["s_amount"]) else float(r["s_amount"])
    ded = None if _blank(r["f_deduction"]) else float(r["f_deduction"])
    paid = None if _blank(r["f_paid"]) else float(r["f_paid"])
    in_finance = r["presence"] in ("both", "finance_only")
    expected = None if s_amt is None else s_amt - (ded or 0.0)  # computed by rules
    processed = None if _blank(r["f_processed_on"]) else r["f_processed_on"].date()

    values = {
        "ticket_id": refund_id,
        "agent": _display(r),
        "route": r["s_route"] if isinstance(r["s_route"], str) else r["f_route"],
        "support_amount": s_amt,
        "finance_status": (r["f_status"] if in_finance else "not yet received by Finance"),
        "paid_amount": paid if (in_finance and r["f_meaning"] == "paid") else None,
        "deduction": ded if ded else None,
        "deduction_reason": ("not recorded - Finance will confirm the reason" if ded else None),
        "finance_remark": r["f_remark"] if in_finance else None,
        "processed_date": processed.strftime("%d %b %Y") if processed else None,
        "expected_payout": expected,
        "open_issues": [RULES[x][0] for x in open_ex],
        "agent_language": language,
    }
    amounts = {v for v in (s_amt, ded, paid, expected) if v}
    return Facts(values, amounts, {refund_id}, {processed} if processed else set())


DRAFT_BASE = """You draft short replies from BharatTrip's refund team to a travel agent. A person checks and sends your draft.

Use only the facts given in FACTS. Do not add anything else.
- Never promise or guess a date or a number of days.
- Write amounts as ₹ with commas, e.g. ₹26,800. Do not write any other numbers.
- 2 to 4 short sentences. Polite and plain. Start with "Hi <agent>,". {language}
- Do not add a sign-off; it is added for you.
What to say for this refund:
{situation}
Return JSON: {{"sentences": [the reply, one sentence per item]}}."""

# Rules pick which of these the model sees, so it is never told about cases that don't apply
SITUATION = {
    "new": "- It is a new request: confirm it is logged under new_ticket_id and is being sent "
           "to Finance.",
    "not_in_finance": "- Finance has not received it yet: say the team is sending it to Finance "
                      "and will update them.",
    "processing": "- Finance is still processing it: say so, and say what it is waiting on, "
                  "from finance_remark (in plain words, don't quote the field name).",
    "deduction": "- There is a deduction: state the deduction amount and the expected_payout. "
                 "No reason is recorded, so say Finance will confirm the reason. Never invent one.",
    "paid": "- It was paid: say so with paid_amount, and processed_date if given.",
    "declined": "- Finance declined it: say it was declined and that the team will share the "
                "reason. Do not invent a reason.",
}


def draft_instructions(values: dict) -> str:
    if "new_ticket_id" in values:
        keys = ["new"]
    else:
        status = str(values.get("finance_status", "")).lower()
        keys = {"pending payout": ["processing"], "refund done": ["paid"],
                "declined": ["declined"]}.get(status, ["not_in_finance"])
        if values.get("deduction") and "declined" not in keys:
            keys.append("deduction")
    language = ("Reply in simple Hinglish." if values.get("agent_language") in
                ("hinglish", "hindi") else "Reply in plain English.")
    return DRAFT_BASE.format(language=language,
                             situation="\n".join(SITUATION[k] for k in keys))


DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"sentences": {"type": "array", "items": {"type": "string"},
                                 "minItems": 1, "maxItems": 6}},
    "required": ["sentences"],
}
SIGN_OFF = "BharatTrip Refunds"


@dataclass
class Check:
    ok: bool
    found: list[dict]      # every value pulled out of the draft and whether it matched
    problems: list[str]


@dataclass
class Draft:
    text: str | None
    facts: Facts
    check: Check | None
    attempts: int
    status: str            # "ok" | "write manually" | "blocked"
    message: str


def draft_reply(client: AIClient, facts: Facts, agent_message: str | None = None) -> Draft:
    """AI writes, rules check. One regeneration on failure, then a person writes it."""
    if facts.blocked:
        return Draft(None, facts, None, 0, "blocked", facts.blocked)
    user = "FACTS:\n" + json.dumps(facts.values, ensure_ascii=False, indent=1, default=str)
    if agent_message:
        user += ("\n\nThe agent's message (for tone and language only - do not copy numbers "
                 "or dates from it):\n" + agent_message.strip())
    text, check = None, None
    for attempt in (1, 2):
        prompt = user if attempt == 1 else (
            user + "\n\nYour previous draft was rejected because it contained values not in "
                   "FACTS: " + "; ".join(check.problems) + ". Write it again using only FACTS.")
        reply = client.ask("draft_reply", draft_instructions(facts.values), prompt, DRAFT_SCHEMA,
                           max_tokens=400)
        text = _assemble(reply.data)
        check = fact_check(text, facts) if text else Check(
            False, [], [f"no usable draft ({reply.error or 'empty answer'})"])
        if check.ok:
            return Draft(text, facts, check, attempt, "ok", "Draft passed the fact check.")
    return Draft(text, facts, check, 2, "write manually",
                 "The draft failed the fact check twice. Write this one manually.")


def _assemble(data: dict | None) -> str | None:
    """Join the AI's sentences and add the fixed sign-off (rules, not AI)."""
    sentences = [str(x).strip() for x in (data or {}).get("sentences", []) if str(x).strip()]
    sentences = [x for x in sentences if SIGN_OFF.lower() not in x.lower() or len(x) > 40]
    if not sentences:
        return None
    return " ".join(sentences) + f"\n\n- {SIGN_OFF}"


# ---------- 5. fact check (rules only) ----------

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b"), "dmy"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MON}(?:,?\s+(\d{{4}}))?", re.I), "d_mon"),
    (re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I), "mon_d"),
]
ID_PATTERN = re.compile(r"\bRF\s*-?\s*\d+\b", re.I)
UTR_PATTERN = re.compile(r"\bUTR\b|payment reference|transaction (?:id|reference)", re.I)
AMOUNT_PATTERN = re.compile(
    r"(?:₹|\brs\.?|\binr)\s*(\d(?:[\d,]*\d)?(?:\.\d+)?)|(\d(?:[\d,]*\d)?(?:\.\d+)?)", re.I)


def _parse_date(kind: str, groups: tuple) -> tuple[int, int, int | None] | None:
    try:
        if kind == "ymd":
            y, m, d = int(groups[0]), int(groups[1]), int(groups[2])
        elif kind == "dmy":
            d, m, y = int(groups[0]), int(groups[1]), int(groups[2])
            y = y + 2000 if y < 100 else y
        elif kind == "d_mon":
            d, m, y = int(groups[0]), MONTHS[groups[1][:3].lower()], groups[2]
        else:
            m, d, y = MONTHS[groups[0][:3].lower()], int(groups[1]), groups[2]
        y = int(y) if y else None
        date(y or 2000, m, d)  # validity check
        return d, m, y
    except (ValueError, KeyError, TypeError):
        return None


def fact_check(draft: str, facts: Facts) -> Check:
    """Every RF-ID, date and number in the draft must be one of the facts."""
    found, problems = [], []
    text = draft or ""

    def blank_out(span):
        nonlocal text
        text = text[:span[0]] + " " * (span[1] - span[0]) + text[span[1]:]

    for m in list(ID_PATTERN.finditer(text)):
        rid, _ = clean_id(m.group(0))
        ok = rid in facts.allowed_ids
        found.append({"kind": "refund ID", "text": m.group(0), "ok": ok})
        if not ok:
            problems.append(f"refund ID {m.group(0)}")
        blank_out(m.span())

    for pattern, kind in DATE_PATTERNS:
        for m in list(pattern.finditer(text)):
            parsed = _parse_date(kind, m.groups())
            if not parsed:
                continue
            d, mo, y = parsed
            ok = any(fd.day == d and fd.month == mo and (y is None or fd.year == y)
                     for fd in facts.allowed_dates)
            found.append({"kind": "date", "text": m.group(0).strip(), "ok": ok})
            if not ok:
                problems.append(f"date {m.group(0).strip()}")
            blank_out(m.span())

    for m in AMOUNT_PATTERN.finditer(text):
        raw = m.group(1) or m.group(2)
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        ok = any(abs(value - a) < 0.5 for a in facts.allowed_amounts)
        kind = "amount" if m.group(1) else "number"
        found.append({"kind": kind, "text": m.group(0).strip(), "ok": ok})
        if not ok:
            problems.append(f"{kind} {m.group(0).strip()}")
    # No payment reference exists in the data, so a draft must not talk about one (spec)
    for m in UTR_PATTERN.finditer(draft or ""):
        found.append({"kind": "payment reference", "text": m.group(0), "ok": False})
        problems.append(f"mentions a payment reference ('{m.group(0)}'), which the data "
                        "doesn't have")
    return Check(ok=not problems, found=found, problems=problems)


# ---------- Part 1b: note reader ----------

# reason comes first on purpose: the model explains, then answers (answering first made it
# pick "paid" for declined notes while its own reason said "declined")
NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "meaning": {"type": "string", "enum": ["paid", "declined", "in progress", "unclear"]},
        "confident": {"type": "boolean"},
    },
    "required": ["reason", "meaning", "confident"],
}
NOTE_SYSTEM = """Support staff close refund tickets with a short free-text note. Decide what the note says happened to the refund:
- paid: the note says the money was refunded or the work was completed.
- declined: the note says the refund was refused, or gives a reason the booking does not qualify for a refund under the rules.
- in progress: the note says it is still being worked on or checked.
- unclear: the note does not say which.
(The notes used to check this reader are deliberately not quoted here.)
First write a one-sentence reason, then the meaning, then confident: true if the note's words clearly point to that meaning, false if you are guessing."""


def read_note(client: AIClient, status: str, note: str) -> dict:
    """AI suggestion for an unclear Support note. Never changes rule results."""
    reply = client.ask("read_note", NOTE_SYSTEM,
                       f"Ticket status: {status}\nNote: {note}", NOTE_SCHEMA, max_tokens=200)
    data = reply.data or {}
    if data.get("meaning") not in ("paid", "in progress", "declined", "unclear"):
        return {"meaning": "unclear", "confident": False,
                "reason": f"AI answer unreadable ({reply.error})"}
    return {"meaning": data["meaning"], "confident": bool(data.get("confident")),
            "reason": str(data.get("reason", ""))}


def unclear_notes(rec: Reconciled) -> pd.DataFrame:
    """Support rows that came out 'unclear', grouped by note (one AI call per note)."""
    s = rec.support[rec.support["meaning"] == "unclear"]
    if s.empty:
        return pd.DataFrame(columns=["Status", "Note", "Refunds", "Refund IDs"])
    g = s.groupby(["status", "note"], dropna=False)["refund_id"]
    return pd.DataFrame({
        "Status": [k[0] for k in g.groups], "Note": [k[1] for k in g.groups],
        "Refunds": g.size().values, "Refund IDs": g.apply(lambda x: ", ".join(sorted(x))).values,
    })
