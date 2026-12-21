"""The AI screens, driven through the real page with a scripted model."""
import pytest
from streamlit.testing.v1 import AppTest

from refund_check import ai, config

APP = str(config.PROJECT_ROOT / "app.py")


def read_answer(**over):
    base = {"agent_name": None, "refund_id": None, "route": None, "cancel_date_from": None,
            "cancel_date_to": None, "amount_mentioned": None, "intent": "status_chase",
            "language": "english", "missing": []}
    return base | over


GOOD_1001 = {"sentences": ["Hi Skyline Travels, RF-1001 is still with Finance (amount "
                           "mismatch).", "Expected payout is ₹26,800 after a ₹2,300 deduction; "
                           "Finance will confirm the reason."]}


class Unavailable(ai.ScriptedClient):
    def available(self):
        return False, "Ollama is not running."


def app_with(monkeypatch, client) -> AppTest:
    monkeypatch.setattr(ai, "default_client", lambda: client)
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.button(key="run").click().run()
    assert not at.exception, at.exception
    return at


def send_message(at, sender, text, day=None, channel="email"):
    at.text_input(key="msg_sender").input(sender)
    at.selectbox(key="msg_channel").set_value(channel)
    if day:
        at.date_input(key="msg_date").set_value(day)
    at.text_area(key="msg_text").input(text)
    next(b for b in at.button if b.label == "Read message").click().run()
    assert not at.exception, at.exception
    return at


def texts(at, kind):
    return " ".join(e.value for e in getattr(at, kind))


def test_exact_id_matched_drafted_and_approved(monkeypatch):
    client = ai.ScriptedClient(read_answer(agent_name="Skyline Travels", refund_id="RF-1001"),
                               GOOD_1001)
    at = app_with(monkeypatch, client)
    send_message(at, "Skyline Travels", "Status of RF-1001 please?")
    assert "**Matched**" in texts(at, "success")
    at.button(key="m1_draft").click().run()
    assert "passed the fact check" in texts(at, "success")
    assert "₹26,800" in at.text_area(key="m1_reply_text").value
    at.button(key="m1_reply_approve").click().run()
    assert any("₹26,800" in c.value for c in at.code)
    assert (config.LOG_DIR / "approved_drafts.jsonl").exists()


def test_brief_message_suggests_new_ticket_then_drafts(monkeypatch):
    from datetime import date
    client = ai.ScriptedClient(
        read_answer(agent_name="Peak Journeys", route="DEL-DXB"),
        {"sentences": ["Hi Peak Journeys, your request is logged as RF-1861 and is being sent "
                       "to Finance."]})
    at = app_with(monkeypatch, client)
    send_message(at, "Peak Journeys", "I cancelled booking for DEL-DXB last week...",
                 day=date(2026, 6, 5))
    assert "Suggested: new request" in texts(at, "info")
    assert "Draft reply" not in [b.label for b in at.button]  # waits for a person
    at.button(key="m1_new").click().run()
    at.button(key="m1_draft").click().run()
    assert "passed the fact check" in texts(at, "success")


def test_three_candidates_person_picks(monkeypatch):
    from datetime import date
    client = ai.ScriptedClient(read_answer(agent_name="Peak Journeys", route="DEL-DXB"))
    at = app_with(monkeypatch, client)
    send_message(at, "Peak Journeys", "cancelled DEL-DXB last week", day=date(2026, 5, 15))
    assert "**Needs review** - 3 DEL-DXB refunds" in texts(at, "warning")
    assert set(at.selectbox(key="m1_pick").options) == {"RF-1039", "RF-1805", "RF-1023"}
    assert "m1_draft" not in [b.key for b in at.button]
    at.selectbox(key="m1_pick").set_value("RF-1023")
    at.button(key="m1_confirm_pick").click().run()
    assert "Replying about RF-1023 (confirmed by you)" in texts(at, "caption")


def test_waiting_message_shows_in_review_queue(monkeypatch):
    client = ai.ScriptedClient(read_answer())
    at = app_with(monkeypatch, client)
    send_message(at, "Support team (internal)", "Finance never got the refunds I closed")
    assert "rule 1" in texts(at, "warning")
    assert "Agent messages waiting (1)" in " ".join(m.value for m in at.markdown)


def test_draft_from_exception_row(monkeypatch):
    at = app_with(monkeypatch, ai.ScriptedClient(GOOD_1001))
    at.selectbox(key="exdraft_pick").set_value("RF-1001")
    at.button(key="exdraft_go").click().run()
    assert "passed the fact check" in texts(at, "success")


def test_invented_number_is_caught_on_screen(monkeypatch):
    bad = {"sentences": ["Hi, you will get ₹29,000 within 3 days."]}
    at = app_with(monkeypatch, ai.ScriptedClient(bad, bad))
    at.selectbox(key="exdraft_pick").set_value("RF-1001")
    at.button(key="exdraft_go").click().run()
    assert "Write this one manually" in texts(at, "error")
    assert "ex_RF-1001_approve" not in [b.key for b in at.button]  # can't approve


def test_ai_down_daily_check_still_works(monkeypatch):
    at = app_with(monkeypatch, Unavailable())
    assert "Ollama is not running" in texts(at, "error")
    assert next(b for b in at.button if b.label == "Read message").disabled
    assert any(m.label == "Exception rows" and m.value == "266" for m in at.metric)


def test_draft_panel_uses_plain_words(monkeypatch):
    at = app_with(monkeypatch, ai.ScriptedClient())
    labels = [e.label for e in at.expander]
    title = next(l for l in labels if l.startswith("✉️"))
    assert title == "✉️ Draft a message to the agent: 41 refunds in this view need one"
    assert "rule" not in title.lower()
    text = " ".join(m.value for m in at.markdown)
    assert "Agent was told it's paid, but Finance hasn't paid it yet: **12**" in text
    assert "Agent was quoted more than Finance will pay (a deduction applies): **24**" in text
    options = at.selectbox(key="exdraft_pick").options
    assert options[0] == ("RF-1001 - Agent was quoted more than Finance will pay "
                          "(a deduction applies)")
    assert not any("rule" in o.lower() for o in options)


def test_no_status_line_when_ai_works(monkeypatch):
    at = app_with(monkeypatch, ai.ScriptedClient())
    captions = " ".join(c.value for c in at.caption)
    assert "is ready" not in captions and "free tier" not in captions
    assert len(at.error) == 0
