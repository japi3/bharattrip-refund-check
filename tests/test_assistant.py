"""Part 2 with a scripted model: validation, matching, facts, drafting, fact check, logging."""
import json
from datetime import date

import pytest

from refund_check import config
from refund_check.ai import ScriptedClient
from refund_check.assistant import (
    MATCHED, NEEDS_REVIEW, SUGGESTED_MATCH, SUGGESTED_NEW, Facts, build_facts, draft_reply,
    fact_check, find_refund, known_agents, read_message, read_note, validate_reading)
from refund_check.match import load


@pytest.fixture(scope="module")
def rec():
    return load(config.DATA_FILE)


@pytest.fixture(scope="module")
def agents(rec):
    return known_agents(rec)


def ai_fields(**over):
    base = {"agent_name": None, "refund_id": None, "route": None, "cancel_date_from": None,
            "cancel_date_to": None, "amount_mentioned": None, "intent": "status_chase",
            "language": "english", "missing": []}
    return base | over


def reading(agents, text, sender=None, received=date(2026, 6, 5), **fields):
    return validate_reading(ai_fields(**fields), text, sender, received, agents)


# ---------- validation of what the AI read ----------

def test_invented_id_is_dropped(agents):
    r = reading(agents, "where is my refund?", refund_id="RF-1001")
    assert r.fields["refund_id"] is None
    assert any("not written in the message" in i for i in r.issues)


def test_id_in_any_spelling_is_kept(agents):
    r = reading(agents, "update on rf 1001 please", refund_id="rf 1001")
    assert r.fields["refund_id"] == "RF-1001"


def test_route_normalised_and_must_be_in_message(agents):
    assert reading(agents, "blr to maa wala", route="blr to maa").fields["route"] == "BLR-MAA"
    r = reading(agents, "my Chennai booking", route="BLR-MAA")
    assert r.fields["route"] is None and r.issues


def test_bad_route_shape(agents):
    r = reading(agents, "Bangalore Chennai", route="Bangalore-Chennai")
    assert r.fields["route"] is None


def test_agent_must_be_known_and_present(agents):
    r = reading(agents, "hi", sender="PEAK JOURNEYS", agent_name="Peak Journeys")
    assert r.fields["agent_name"] == "Peak Journeys"
    r = reading(agents, "hi from Sky High Tours", agent_name="Sky High Tours")
    assert r.fields["agent_name"] == "Sky High Tours"
    assert any("not a known travel agent" in i or "not a known agent" in i for i in r.issues)
    r = reading(agents, "hi", sender="someone", agent_name="Peak Journeys")
    assert r.fields["agent_name"] is None  # not in the message: invented


def test_dates_after_message_are_dropped(agents):
    r = reading(agents, "cancelled last week", received=date(2026, 6, 5),
                cancel_date_from="2026-05-25", cancel_date_to="2026-06-10")
    assert r.fields["cancel_date_from"] == date(2026, 5, 25)
    assert r.fields["cancel_date_to"] is None
    assert any("after the message date" in i for i in r.issues)


def test_amount_must_be_in_message(agents):
    assert reading(agents, "we got 11,400 only", amount_mentioned=11400).fields[
        "amount_mentioned"] == 11400
    assert reading(agents, "15k refund pending", amount_mentioned=15000).fields[
        "amount_mentioned"] == 15000
    assert reading(agents, "refund pending", amount_mentioned=5000).fields[
        "amount_mentioned"] is None


def test_bad_enums_fall_back(agents):
    r = reading(agents, "hi", intent="complaint", language="tamil")
    assert r.fields["intent"] == "other" and r.fields["language"] == "other"


def test_invalid_json_needs_review(agents, rec):
    client = ScriptedClient("this is not json")
    r = read_message(client, "hello", "email", date(2026, 6, 5), "Peak Journeys", agents)
    assert r.needs_review
    assert find_refund(r, rec, date(2026, 6, 5), "email").status == NEEDS_REVIEW


# ---------- matching: the spec's expected results ----------

def outcome(rec, agents, received, text="msg", sender=None, **fields):
    r = validate_reading(ai_fields(**fields), text, sender, received, agents)
    return find_refund(r, rec, received, "email")


def test_peak_journeys_5_june_is_new_request(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 5), "cancelled DEL-DXB last week",
                "Peak Journeys", agent_name="Peak Journeys", route="DEL-DXB")
    assert o.status == SUGGESTED_NEW and not o.automatic
    assert o.candidates.empty
    assert o.new_ticket["Ticket ID"] == "RF-1861"
    assert o.new_ticket["Agent"] == "Peak Journeys" and o.new_ticket["Route"] == "DEL-DXB"
    assert o.refund_id not in ("RF-1023", "RF-1145")


def test_nomad_8_june_is_new_request(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 8), "BLR-MAA wala", "Nomad Travel",
                agent_name="Nomad Travel", route="BLR-MAA")
    assert o.status == SUGGESTED_NEW and o.refund_id is None  # not RF-1539


def test_nomad_1_may_one_candidate(rec, agents):
    o = outcome(rec, agents, date(2026, 5, 1), "BLR-MAA refund, no update", "Nomad Travel",
                agent_name="Nomad Travel", route="BLR-MAA")
    assert o.status == SUGGESTED_MATCH and o.refund_id == "RF-1539" and not o.automatic


def test_peak_journeys_15_may_three_candidates(rec, agents):
    o = outcome(rec, agents, date(2026, 5, 15), "cancelled DEL-DXB last week",
                "Peak Journeys", agent_name="Peak Journeys", route="DEL-DXB")
    assert o.status == NEEDS_REVIEW and o.refund_id is None
    assert set(o.candidates["Refund ID"]) == {"RF-1039", "RF-1805", "RF-1023"}


def test_internal_note_needs_review_with_rule_1_pointer(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 11),
                "Finance says they never received several of the refunds I closed",
                "Support agent")
    assert o.status == NEEDS_REVIEW and "rule 1" in o.reason
    o = outcome(rec, agents, date(2026, 6, 11), "Finance never received refunds",
                "Support agent (internal)", agent_name="Support agent (internal)")
    assert o.status == NEEDS_REVIEW and "rule 1" in o.reason


def test_id_found_is_the_only_automatic_match(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 20), "RF-1001 status?", "Skyline Travels",
                agent_name="Skyline Travels", refund_id="RF-1001")
    assert o.status == MATCHED and o.automatic and o.refund_id == "RF-1001"


def test_id_not_in_trackers(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 20), "RF-1099 please", refund_id="RF-1099")
    assert o.status == NEEDS_REVIEW and "not in either tracker" in o.reason


def test_id_of_another_agent_needs_review(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 20), "RF-1001 status?", "Nomad Travel",
                agent_name="Nomad Travel", refund_id="RF-1001")
    assert o.status == NEEDS_REVIEW and "different agent" in o.reason


def test_route_missing_offers_info_request(rec, agents):
    o = outcome(rec, agents, date(2026, 6, 20), "refund kab aayega", "Nomad Travel",
                agent_name="Nomad Travel", language="hinglish")
    assert o.status == NEEDS_REVIEW and "route" in o.reason
    assert "route" in o.info_request and "Nomad Travel" in o.info_request
    assert fact_check(o.info_request, Facts({}, set(), set(), set())).ok  # no numbers


@pytest.mark.parametrize("fields", [
    {"agent_name": "Peak Journeys", "route": "DEL-DXB"},
    {"agent_name": "Nomad Travel", "route": "BLR-MAA"},
    {"agent_name": "Peak Journeys"}, {"route": "DEL-DXB"}, {},
])
@pytest.mark.parametrize("received", [date(2026, 5, 1), date(2026, 5, 15), date(2026, 6, 5)])
def test_never_automatic_without_an_id(rec, agents, fields, received):
    text = " ".join(str(v) for v in fields.values()) or "hello"
    o = outcome(rec, agents, received, text, **fields)
    assert o.status != MATCHED


# ---------- facts ----------

def test_facts_rf1001(rec):
    f = build_facts(rec, "RF-1001", "english")
    v = f.values
    assert v["finance_remark"] == "hold - amount mismatch"
    assert v["deduction"] == 2300 and v["expected_payout"] == 26800
    assert v["support_amount"] == 29100 and v["paid_amount"] is None
    assert "Finance will confirm" in v["deduction_reason"]
    assert {2300, 26800, 29100} <= f.allowed_amounts and f.allowed_ids == {"RF-1001"}
    assert "Stuck in Finance" in v["open_issues"]


def test_facts_blocked_for_conflicting_copies(rec):
    f = build_facts(rec, "RF-1245", "english")
    assert f.blocked and "rule 13" in f.blocked


def test_facts_for_new_ticket(rec):
    ticket = {"Ticket ID": "RF-1861", "Agent": "Peak Journeys", "Route": "DEL-DXB",
              "Refund Amount (INR)": None}
    f = build_facts(rec, None, "english", new_ticket=ticket)
    assert f.values["new_ticket_id"] == "RF-1861" and f.allowed_ids == {"RF-1861"}


# ---------- fact check ----------

@pytest.fixture(scope="module")
def facts_1001(rec):
    return build_facts(rec, "RF-1001", "english")


@pytest.mark.parametrize("draft", [
    "Hi, RF-1001 is with Finance (hold - amount mismatch). Expected payout ₹26,800 after a "
    "₹2,300 deduction.",
    "Expected payout Rs. 26,800 (Rs 29,100 minus INR 2300).",
    "Your refund rf1001 will be 26800.",
])
def test_fact_check_passes(facts_1001, draft):
    assert fact_check(draft, facts_1001).ok


@pytest.mark.parametrize("draft, bad", [
    ("Expected payout ₹27,000.", "₹27,000"),
    ("It will be paid by 15 Jul 2026.", "15 Jul 2026"),
    ("Paid on 03/07/26.", "03/07/26"),
    ("Please allow 3 working days.", "3"),
    ("Refund RF-1002 is pending.", "RF-1002"),
    ("UTR 123456789 has been generated.", "123456789"),
])
def test_fact_check_catches_extras(facts_1001, draft, bad):
    check = fact_check(draft, facts_1001)
    assert not check.ok and any(bad in p for p in check.problems)


def test_fact_check_dates(rec):
    f = build_facts(rec, "RF-1023", "english")  # processed 15 May 2026
    for ok in ("paid on 15 May 2026", "paid on May 15", "paid on 15-05-2026", "on 15th May"):
        assert fact_check(ok, f).ok, ok
    assert not fact_check("paid on 16 May 2026", f).ok


# ---------- drafting with a scripted model ----------

GOOD = {"sentences": ["Hi Skyline Travels, RF-1001 is still with Finance (hold - amount "
                      "mismatch).", "Expected payout is ₹26,800 after a ₹2,300 deduction; "
                      "Finance will confirm the reason."]}
BAD = {"sentences": ["Hi, you will get ₹29,000 within 3 days."]}


def test_draft_passes_first_time(facts_1001):
    client = ScriptedClient(GOOD)
    d = draft_reply(client, facts_1001, "status?")
    assert d.status == "ok" and d.attempts == 1
    assert d.text.endswith("- BharatTrip Refunds")
    sent = json.loads(client.calls[0]["user"].split("FACTS:\n", 1)[1].split("\n\nThe agent", 1)[0])
    assert sent == json.loads(json.dumps(facts_1001.values, default=str))  # facts only


def test_draft_regenerates_once_with_feedback(facts_1001):
    client = ScriptedClient(BAD, GOOD)
    d = draft_reply(client, facts_1001)
    assert d.status == "ok" and d.attempts == 2
    assert "₹29,000" in client.calls[1]["user"] and "rejected" in client.calls[1]["user"]


def test_draft_fails_twice_write_manually(facts_1001):
    d = draft_reply(ScriptedClient(BAD, BAD), facts_1001)
    assert d.status == "write manually" and not d.check.ok


def test_draft_blocked_makes_no_ai_call(rec):
    client = ScriptedClient()
    d = draft_reply(client, build_facts(rec, "RF-1245", "english"))
    assert d.status == "blocked" and client.calls == []


def test_unusable_ai_answer_is_not_a_draft(facts_1001):
    d = draft_reply(ScriptedClient("oops", {"sentences": []}), facts_1001)
    assert d.status == "write manually"


# ---------- logging and note reader ----------

def test_every_ai_call_is_logged(agents):
    client = ScriptedClient(ai_fields(agent_name="Peak Journeys"))
    read_message(client, "hi", "email", date(2026, 6, 5), "Peak Journeys", agents)
    lines = config.AI_LOG_FILE.read_text().splitlines()
    entry = json.loads(lines[-1])
    assert {"timestamp", "task", "model", "input", "output"} <= set(entry)
    assert entry["task"] == "read_message" and entry["model"] == "scripted-test-model"
    assert "Peak Journeys" in entry["input"]["user"]


def test_note_reader_unreadable_answer_is_unclear():
    assert read_note(ScriptedClient("nope"), "Closed", "informed agent") == {
        "meaning": "unclear", "confident": False,
        "reason": read_note(ScriptedClient("nope"), "Closed", "informed agent")["reason"]}
    good = read_note(ScriptedClient({"meaning": "paid", "confident": True, "reason": "x"}),
                     "Closed", "refund given")
    assert good == {"meaning": "paid", "confident": True, "reason": "x"}


def test_draft_instructions_only_cover_this_case(rec):
    from refund_check.assistant import draft_instructions
    pending = draft_instructions(build_facts(rec, "RF-1001", "english").values)
    assert "still processing" in pending and "deduction" in pending
    assert "new_ticket_id" not in pending and "declined" not in pending.split("situation")[0]
    paid = draft_instructions(build_facts(rec, "RF-1023", "hinglish").values)
    assert "It was paid" in paid and "Hinglish" in paid and "still processing" not in paid
    new = draft_instructions({"new_ticket_id": "RF-1861", "agent_language": "english"})
    assert "new request" in new and "paid_amount" not in new


@pytest.mark.parametrize("draft", ["No UTR will be shared yet.", "Your payment reference is pending.",
                                   "The transaction ID will follow."])
def test_fact_check_rejects_payment_reference(facts_1001, draft):
    check = fact_check(draft, facts_1001)
    assert not check.ok and "payment reference" in check.problems[0]


def test_strict_schema_for_groq():
    from refund_check.ai import strict_schema
    from refund_check.assistant import DRAFT_SCHEMA, READ_SCHEMA
    s = strict_schema(READ_SCHEMA)
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
    d = strict_schema(DRAFT_SCHEMA)
    assert "minItems" not in d["properties"]["sentences"]


def test_groq_without_key_is_unavailable(monkeypatch):
    from refund_check import ai, config
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(config, "secret", lambda name: None)
    client = ai.GroqClient(api_key=None)
    ok, msg = client.available()
    assert not ok and "GROQ_API_KEY" in msg
    with pytest.raises(ai.AIUnavailable):
        client.ask("t", "s", "u")


def test_fact_check_amount_text_has_no_trailing_comma(facts_1001):
    check = fact_check("A deduction of ₹2,300, so ₹26,800 is expected.", facts_1001)
    assert check.ok and [f["text"] for f in check.found] == ["₹2,300", "₹26,800"]
