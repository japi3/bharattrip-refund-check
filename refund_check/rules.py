"""Step 4 and 5: exception rules 1-13 and the exceptions table.

Rules decide everything here. "Problem in plain words" comes from templates.

Rule 13 (added): when copies of a refund tie on the date used to pick the latest copy
and disagree on a field the rules read, no rule picks a copy. The refund goes to a person
with every conflicting copy shown, plus what each copy would trigger. The value-based
rules (1, 3-8, 11, 12) are not reported for it until a person resolves it. Rules 9 and 10
count raw rows, so they do not depend on the choice and are still reported.
"""
from __future__ import annotations

import itertools
import math
from types import SimpleNamespace

import pandas as pd

from . import config
from .match import DECLINED, IN_PROGRESS, PAID, UNCLEAR, Reconciled

RULES = {
    "1":  ("Missing in Finance", "High"),
    "2":  ("Missing in Support", "Low"),
    "3":  ("Told paid, not paid", "High"),
    "4":  ("Closed, but Finance declined", "High"),
    "5":  ("Finance finished, Support still open", "Medium"),
    "6a": ("Agent quoted more than will be paid (before payout)", "High"),
    "6b": ("Agent paid less than quoted (after payout)", "Medium"),
    "7":  ("Amounts disagree, no deduction explains it", "Medium"),
    "7b": ("Can't compare amounts", "Low"),
    "8":  ("Stuck in Finance", "Medium"),
    "9":  ("Possibly paid twice", "High"),
    "10": ("Logged twice in Support", "Low"),
    "11": ("Same ID, different agent or route", "High"),
    "12": ("Unclear Support status", "Low"),
    "13": ("Duplicate copies disagree - pick the right one", "High"),
}
RULE_ORDER = list(RULES)
OWNER_TEAM = {
    "1": "Support", "2": "Support", "3": "Support", "4": "Support", "5": "Support",
    "6a": "Support", "6b": "Support", "7": "Finance", "7b": "Support", "8": "Finance",
    "9": "Finance", "10": "Support", "11": "Both", "12": "Support",
    "13": "Support",  # set per refund: Support, Finance or Both, by which sheet conflicts
}
PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}

COLUMNS = [
    "Refund ID", "Rule", "Exception", "Problem in plain words", "Support says",
    "Finance says", "Conflicting records", "Owner team", "Owner name", "Priority",
    "Days open", "Tags",
]


# ---------- small formatting helpers (blank stays blank, never 0) ----------

def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT


def inr(v) -> str:
    return "blank" if _blank(v) else f"₹{v:,.0f}"


def day(v) -> str:
    return "?" if _blank(v) else f"{v.day} {v:%b}"


def _num0(v) -> float:
    return 0.0 if _blank(v) else float(v)


def days_between(start, end=None) -> int | None:
    end = config.SNAPSHOT_DATE if end is None else end
    return None if _blank(start) else int((end - start).days)


# ---------- rules that read one matched refund's values ----------

def _row_hits(r, cfg) -> list[dict]:
    """Rules 1-8, 11 and 12 for one matched refund (a merged row)."""
    hits: list[dict] = []
    snapshot = cfg.SNAPSHOT_DATE
    in_s = r.presence in ("both", "support_only")
    in_f = r.presence in ("both", "finance_only")
    sm = r.s_meaning if in_s else None
    fm = r.f_meaning if in_f else None
    s_amt, paid, ded = r.s_amount, r.f_paid, r.f_deduction
    ded0 = _num0(ded)

    def hit(rule, problem, tags=""):
        hits.append({"refund_id": r.refund_id, "rule": rule, "problem": problem, "tags": tags})

    # 1 Missing in Finance
    if in_s and not in_f:
        age = (snapshot - r.s_request_date).days
        if sm in (PAID, DECLINED, UNCLEAR):
            hit("1", f'Support marked "{r.s_note}" on {day(r.s_last_updated)}; '
                     f"Finance has no record.")
        elif age > cfg.HANDOFF_GRACE_DAYS:
            hit("1", f"Requested {day(r.s_request_date)} ({age} days ago), still "
                     f"'{r.s_status}' in Support; Finance has no record.")

    # 2 Missing in Support
    if in_f and not in_s:
        hit("2", f"Finance logged it on {day(r.f_received_on)} ({r.f_status}, "
                 f'"{r.f_remark}"); Support has no ticket.')

    if in_s and in_f:
        # 3 Told paid, not paid
        if sm == PAID and fm == IN_PROGRESS:
            hit("3", f'Support marked "{r.s_note}" on {day(r.s_last_updated)}; '
                     f'Finance still pending ("{r.f_remark}").')
        # 4 Closed, but Finance declined
        if sm in (PAID, UNCLEAR) and fm == DECLINED:
            hit("4", f'Support closed it as "{r.s_note}"; Finance declined it '
                     f'("{r.f_remark}").')
        # 5 Finance finished, Support still open (or Support declined, Finance paid)
        if sm == IN_PROGRESS and fm in (PAID, DECLINED):
            hit("5", f"Finance marked it {r.f_status} on {day(r.f_processed_on)}; "
                     f"Support still shows '{r.s_status}'.")
        elif sm == DECLINED and fm == PAID:
            hit("5", f'Support declined it ("{r.s_note}"), but Finance paid '
                     f"{inr(paid)} on {day(r.f_processed_on)}.")
        # 11 Same ID, different agent or route
        diffs = []
        if r.s_agent and r.f_agent and r.s_agent != r.f_agent:
            diffs.append(f"agent '{r.s_agent_display}' vs '{r.f_agent_display}'")
        if r.s_route and r.f_route and r.s_route.upper() != r.f_route.upper():
            diffs.append(f"route {r.s_route} vs {r.f_route}")
        if diffs:
            hit("11", "Support and Finance disagree: " + "; ".join(diffs) + ".")

    if in_f:
        # 6a / 6b deductions
        if ded0 > 0 and fm == IN_PROGRESS and in_s and not _blank(s_amt):
            hit("6a", f"Agent was told {inr(s_amt)}; Finance will deduct {inr(ded)}, "
                      f"so payout will be {inr(s_amt - ded0)}.")
        if ded0 > 0 and fm == PAID and in_s and not _blank(s_amt) \
                and math.isclose(s_amt, _num0(paid) + ded0):
            hit("6b", f"Agent was quoted {inr(s_amt)}; Finance paid {inr(paid)} "
                      f"after a {inr(ded)} deduction.")
        # 7 / 7b amounts
        if fm == PAID and in_s:
            if _blank(s_amt):
                hit("7b", f"Finance paid {inr(paid)}, but Support has no amount recorded.")
            elif not math.isclose(s_amt, _num0(paid) + ded0):
                gap = s_amt - (_num0(paid) + ded0)
                hit("7", f"Support amount {inr(s_amt)}; Finance paid {inr(paid)} with "
                         f"deduction {inr(ded)}. {inr(abs(gap))} unexplained.")
        # 8 Stuck in Finance
        if fm == IN_PROGRESS:
            waited = (snapshot - r.f_received_on).days
            if waited > cfg.PENDING_LIMIT_DAYS:
                tag = "over ₹20k" if in_s and not _blank(s_amt) \
                    and s_amt > cfg.APPROVAL_THRESHOLD else ""
                hit("8", f"Pending in Finance for {waited} days since "
                         f'{day(r.f_received_on)} ("{r.f_remark}").', tag)

    # 12 Unclear Support status, only when nothing else above flagged it
    if in_s and sm == UNCLEAR and not hits:
        hit("12", f"Support status '{r.s_status}' with note \"{r.s_note}\" does not "
                  f"say paid or declined.")
    return hits


# ---------- rule 13: tied copies that disagree ----------

def _copies(conflicts: pd.DataFrame, rid: str) -> list[dict]:
    return conflicts[conflicts["refund_id"] == rid].to_dict("records")


def _candidates(r, s_copies: list[dict], f_copies: list[dict]):
    """One merged-like row per possible combination of conflicting copies."""
    base = r._asdict()
    for s_copy, f_copy in itertools.product(s_copies or [None], f_copies or [None]):
        row = dict(base)
        labels = []
        for prefix, copy, sheet in (("s_", s_copy, "Support"), ("f_", f_copy, "Finance")):
            if copy is None:
                continue
            row.update({prefix + k: v for k, v in copy.items()
                        if k not in ("refund_id", "differs_on")})
            labels.append(f"{sheet} row {copy['row']}")
        yield " + ".join(labels), SimpleNamespace(**row)


def _rule_names(rules: list[str]) -> str:
    if not rules:
        return "no rule"
    return ", ".join(f"rule {x} ({RULES[x][0]})" for x in rules)


def _conflict_hits(r, s_copies, f_copies, cfg) -> list[dict]:
    """Rule 13 for a conflicted refund, plus any rule that fires whichever copy is right.

    A rule that fires on every copy does not depend on the choice, so it is reported as
    a normal row. If its wording differs between copies, each copy's wording is shown.
    """
    sides, owner_team = [], []
    for sheet, copies, date_col in (("Support", s_copies, "last_updated"),
                                    ("Finance", f_copies, "processed_on")):
        if copies:
            rows = ", ".join(str(c["row"]) for c in copies)
            when = day(copies[0][date_col])
            sides.append(f"{sheet} has {len(copies)} copies (rows {rows}) with the same "
                         f"latest date ({when}) that disagree on {copies[0]['differs_on']}.")
            owner_team.append(sheet)

    per_copy = []  # (label, {rule: hit})
    for label, cand in _candidates(r, s_copies, f_copies):
        per_copy.append((label, {h["rule"]: h for h in _row_hits(cand, cfg)}))
    outcomes = [(label, sorted(h, key=RULE_ORDER.index)) for label, h in per_copy]
    certain = sorted(set.intersection(*(set(h) for _, h in per_copy)), key=RULE_ORDER.index)
    certain = [x for x in certain if x != "12"]  # 12 can't stand next to rule 13

    if all(o == outcomes[0][1] for _, o in outcomes):
        effect = f"Whichever copy is right: {_rule_names(certain)}."
    else:
        effect = " ".join(f"If {label} is right: {_rule_names(o)}." for label, o in outcomes)
        if certain:
            effect += f" Either way: {_rule_names(certain)}."

    hits = [{
        "refund_id": r.refund_id, "rule": "13", "tags": "",
        "problem": " ".join(sides) + " The other checks that depend on the choice are "
                   "held back until a person picks the right copy. " + effect,
        "owner_team": "Both" if len(owner_team) == 2 else owner_team[0],
    }]
    for rule in certain:
        texts = [h[rule]["problem"] for _, h in per_copy]
        tags = {h[rule]["tags"] for _, h in per_copy}
        problem = texts[0] if len(set(texts)) == 1 else " / ".join(
            f"If {label} is right: {t}" for (label, _), t in zip(per_copy, texts))
        hits.append({"refund_id": r.refund_id, "rule": rule, "problem": problem,
                     "tags": tags.pop() if len(tags) == 1 else "depends on copy"})
    return hits


# ---------- all rules ----------

def evaluate(rec: Reconciled, cfg=config) -> list[dict]:
    """Return one hit per refund per rule: {refund_id, rule, tags, problem, ...}."""
    hits: list[dict] = []

    # Rules 9 and 10 count raw rows, before de-duplication.
    done = rec.finance_all[rec.finance_all["status"].str.lower() == "refund done"]
    paid_twice = done.groupby("refund_id").size()
    paid_twice = paid_twice[paid_twice >= 2]
    s_counts = rec.support_all.groupby("refund_id").size()
    s_dupes = s_counts[s_counts >= 2]

    for r in rec.merged.itertuples(index=False):
        rid = r.refund_id
        if r.s_conflict or r.f_conflict:
            hits.extend(_conflict_hits(r, _copies(rec.support_conflicts, rid),
                                       _copies(rec.finance_conflicts, rid), cfg))
        else:
            hits.extend(_row_hits(r, cfg))

        # 9 Possibly paid twice
        if rid in paid_twice.index:
            amounts = done.loc[done["refund_id"] == rid, "paid"]
            hits.append({"refund_id": rid, "rule": "9", "tags": "",
                         "problem": f"Finance has {int(paid_twice[rid])} rows marked Refund "
                                    f"Done for this ID ({' + '.join(inr(a) for a in amounts)})."})
        # 10 Logged twice in Support
        if rid in s_dupes.index:
            amts = rec.support_all.loc[rec.support_all["refund_id"] == rid, "amount"]
            distinct = sorted({a for a in amts if not _blank(a)}, reverse=True)
            n = int(s_dupes[rid])
            if len(distinct) > 1:
                hits.append({"refund_id": rid, "rule": "10", "tags": "different amounts",
                             "problem": f"Logged {n} times in Support with different amounts "
                                        f"({' vs '.join(inr(a) for a in distinct)})."})
            else:
                hits.append({"refund_id": rid, "rule": "10", "tags": "",
                             "problem": f"Logged {n} times in Support (same amount)."})

    # Rule 12 only stands when no other rule (9 and 10 included) flagged the refund.
    flagged = {h["refund_id"] for h in hits if h["rule"] != "12"}
    return [h for h in hits if h["rule"] != "12" or h["refund_id"] not in flagged]


# ---------- step 5: the table ----------

def _support_copy(c) -> str:
    return f"{c['status']} · {c['note'] or 'no note'} · {inr(c['amount'])}"


def _finance_copy(c) -> str:
    ded = "—" if _blank(c["deduction"]) else inr(c["deduction"])
    return (f"{c['status']} · {c['remark'] or 'no remark'} · paid {inr(c['paid'])}"
            f" · deduction {ded}")


def _side(r, prefix: str) -> dict:
    return {k[len(prefix):]: v for k, v in r._asdict().items() if k.startswith(prefix)}


def _says(r, sheet: str, copies: list[dict]) -> str:
    """One line per copy when the sheet's copies conflict, else the kept row."""
    fmt = _support_copy if sheet == "Support" else _finance_copy
    if copies:
        return "\n".join(f"Row {c['row']}: {fmt(c)}" for c in copies)
    present = r.presence in (("both", "support_only") if sheet == "Support"
                             else ("both", "finance_only"))
    if not present:
        return "no ticket" if sheet == "Support" else "no record"
    return fmt(_side(r, "s_" if sheet == "Support" else "f_"))


def _conflict_detail(s_copies, f_copies) -> str:
    """Full side-by-side record of every conflicting copy, for the person resolving it."""
    lines = []
    for c in s_copies:
        lines.append(
            f"Support row {c['row']}: {c['raw_id']} · {c['agent_display']} · {c['route']} · "
            f"{inr(c['amount'])} · requested {day(c['request_date'])} · updated "
            f"{day(c['last_updated'])} · {c['status']} · \"{c['note']}\" · "
            f"{c['handled_by'] or 'no owner'} · {c['channel']}")
    for c in f_copies:
        ded = "—" if _blank(c["deduction"]) else inr(c["deduction"])
        lines.append(
            f"Finance row {c['row']}: {c['raw_id']} · {c['agent_display']} · {c['route']} · "
            f"paid {inr(c['paid'])} · deduction {ded} · received {day(c['received_on'])} · "
            f"processed {day(c['processed_on'])} · {c['status']} · \"{c['remark']}\" · "
            f"{c['approved_by'] or 'no approver'}")
    if s_copies:
        lines.append(f"Support copies differ on: {s_copies[0]['differs_on']}")
    if f_copies:
        lines.append(f"Finance copies differ on: {f_copies[0]['differs_on']}")
    return "\n".join(lines)


def build_exceptions(rec: Reconciled, cfg=config) -> pd.DataFrame:
    hits = evaluate(rec, cfg)
    by_id = {r.refund_id: r for r in rec.merged.itertuples(index=False)}
    rows = []
    for h in hits:
        r = by_id[h["refund_id"]]
        s_copies = _copies(rec.support_conflicts, r.refund_id) if r.s_conflict else []
        f_copies = _copies(rec.finance_conflicts, r.refund_id) if r.f_conflict else []
        team = h.get("owner_team") or OWNER_TEAM[h["rule"]]
        name = ""
        if team in ("Support", "Both") and r.presence != "finance_only":
            owners = sorted({c["handled_by"] for c in s_copies if not _blank(c["handled_by"])}) \
                or ([r.s_handled_by] if not _blank(r.s_handled_by) else [])
            name = " / ".join(owners) or "(no owner in Support)"
        opened = r.s_request_date if r.presence != "finance_only" else r.f_received_on
        if s_copies:
            opened = min(c["request_date"] for c in s_copies)
        title, priority = RULES[h["rule"]]
        rows.append({
            "Refund ID": h["refund_id"], "Rule": h["rule"], "Exception": title,
            "Problem in plain words": h["problem"],
            "Support says": _says(r, "Support", s_copies),
            "Finance says": _says(r, "Finance", f_copies),
            "Conflicting records": _conflict_detail(s_copies, f_copies)
                                   if h["rule"] == "13" else "",
            "Owner team": team, "Owner name": name, "Priority": priority,
            "Days open": days_between(opened, cfg.SNAPSHOT_DATE), "Tags": h["tags"],
        })
    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        return df
    df = df.assign(
        _p=df["Priority"].map(PRIORITY_RANK),
        _r=df["Rule"].map(RULE_ORDER.index),
    ).sort_values(["_p", "Days open", "Refund ID", "_r"],
                  ascending=[True, False, True, True], kind="stable")
    return df.drop(columns=["_p", "_r"]).reset_index(drop=True)


def conflict_records(rec: Reconciled) -> pd.DataFrame:
    """Every conflicting copy as its own row, for a review sheet / review queue."""
    keep_s = ["refund_id", "row", "raw_id", "agent_display", "route", "amount",
              "request_date", "last_updated", "status", "note", "meaning", "handled_by",
              "channel", "differs_on"]
    keep_f = ["refund_id", "row", "raw_id", "agent_display", "route", "paid", "deduction",
              "received_on", "processed_on", "status", "remark", "meaning", "approved_by",
              "differs_on"]
    parts = [rec.support_conflicts[keep_s].assign(sheet="Support"),
             rec.finance_conflicts[keep_f].assign(sheet="Finance")]
    parts = [p for p in parts if len(p)]
    if not parts:
        return pd.DataFrame(columns=["sheet", *keep_s])
    out = pd.concat(parts, ignore_index=True)
    return out[["sheet"] + [c for c in out.columns if c != "sheet"]]


def rule_counts(exceptions: pd.DataFrame) -> pd.DataFrame:
    """Second sheet: count per rule, with the sub-counts the spec asks for."""
    out = []
    for rule in RULE_ORDER:
        sub = exceptions[exceptions["Rule"] == rule]
        note = ""
        if rule == "8":
            note = f"{(sub['Tags'] == 'over ₹20k').sum()} over ₹20k"
        if rule == "10":
            note = f"{(sub['Tags'] == 'different amounts').sum()} with different amounts"
        if rule == "13":
            note = "rules that depend on which copy is right are held back until resolved"
        out.append({"Rule": rule, "Exception": RULES[rule][0], "Priority": RULES[rule][1],
                    "Owner team": OWNER_TEAM[rule], "Count": len(sub), "Note": note})
    return pd.DataFrame(out)


def copy_outcomes(rec: Reconciled, cfg=config) -> dict:
    """(refund_id, sheet, row) -> what the rules would say if that copy is the right one."""
    out: dict = {}
    for r in rec.merged.itertuples(index=False):
        if not (r.s_conflict or r.f_conflict):
            continue
        s_copies = _copies(rec.support_conflicts, r.refund_id) if r.s_conflict else []
        f_copies = _copies(rec.finance_conflicts, r.refund_id) if r.f_conflict else []
        combos = len(s_copies or [None]) * len(f_copies or [None])
        for label, cand in _candidates(r, s_copies, f_copies):
            rules = sorted({h["rule"] for h in _row_hits(cand, cfg)}, key=RULE_ORDER.index)
            parts = label.split(" + ")
            for part in parts:
                sheet, _, row = part.partition(" row ")
                key = (r.refund_id, sheet, int(row))
                others = [p for p in parts if p != part]
                text = _rule_names(rules)
                if combos > 1 and others:
                    text = f"with {' + '.join(others)}: {text}"
                out.setdefault(key, []).append(text)
    return {k: "; ".join(v) for k, v in out.items()}
