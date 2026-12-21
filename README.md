# BharatTrip refund check

Compares the Support and Finance refund trackers and lists every place they disagree, with an
owner for each. Read-only: the source workbook is never changed and nothing is sent anywhere.

## Setup (once)

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

## AI (free, local)

The AI steps use a free local model through [Ollama](https://ollama.com) - no API key, no cost.
Ollama must be running, and the model downloaded once (about 2.5 GB):

```bash
ollama pull qwen3:4b
```

The model name is `MODEL_NAME` in `refund_check/config.py`. Without it, the daily check still
works; the AI tabs say the model isn't available.

## Hosted copy (Streamlit Community Cloud + Groq free tier)

The public copy runs on Streamlit Community Cloud (free). A hosted server can't reach a model on
a laptop, so there the AI uses Groq's free tier (`openai/gpt-oss-120b`, structured JSON output),
chosen automatically when a `GROQ_API_KEY` is present:

1. Get a free key at https://console.groq.com (no card needed for the free tier).
2. Deploy this repo on https://share.streamlit.io with `app.py` as the main file.
3. In the app's **Settings → Secrets**, add `GROQ_API_KEY = "..."`.

The free tier allows about 100 AI calls a day, shared by everyone using the copy; the daily check
itself has no limit. Locally, put the same line in `.streamlit/secrets.toml` (git-ignored) to
use Groq, or leave it out to use the local Ollama model. The `Dockerfile` and `start.sh` run the
whole app plus Ollama in one container for any Docker host.

## Run the screen

```bash
./.venv/bin/streamlit run app.py
```

Upload a workbook with `Support_Tracker` and `Finance_Tracker` sheets (or use the bundled sample),
pick the date to count days to, press **Run check**, filter the exceptions, download the Excel report.
The **Agent message (AI)** tab reads a pasted email/WhatsApp, finds the refund, drafts a reply and
fact-checks it; **Review queue** lists everything waiting for a person. Nothing is ever sent.

## Write the Excel report from the command line

```bash
./.venv/bin/python -m refund_check.export --input data/BharatTrip_Refund_Data.xlsx --output output/exceptions.xlsx --snapshot 2026-06-30
```

## Tests

```bash
./.venv/bin/python -m pytest -q
```

The tests use a scripted stand-in for the model, so they run without Ollama. To measure the real
model on the 21 labelled test messages (`tests/messages.csv`, expected values written first) and
the note-reader check, writing `reports/ai_test_results.md`:

```bash
./.venv/bin/python -m refund_check.evaluate
```

## Layout

- `refund_check/clean.py` - IDs, dates (day-first), names, amounts, duplicates
- `refund_check/match.py` - joins the trackers, status meaning, tied-duplicate conflicts, input checks
- `refund_check/rules.py` - rules 1-13 and the exceptions table
- `refund_check/export.py` - `exceptions.xlsx` (Summary, Exceptions, Conflicting duplicates)
- `refund_check/views.py` - logic behind the screen (run, filter, conflicts table)
- `refund_check/ai.py` - the only code that talks to the model; logs every call to `logs/ai_calls.jsonl`
- `refund_check/assistant.py` - message reading + checks, rule-based matching, facts, drafts, fact check, note reader
- `refund_check/ui_ai.py` - the AI screens (agent message, draft from an exception, review queue)
- `refund_check/evaluate.py` - runs the test messages through the real model and writes the report
- `app.py` - the Streamlit page

## Differences from the build spec (decided, see `tests/test_core.py`)

- **Rule 13 (new):** copies of a refund that tie on the latest date and disagree are sent to a
  person instead of picking one. Rules that apply whichever copy is right are still reported.
  This moves RF-1245 out of rule 5 and RF-1368 out of rule 7.
- **Rule 8 = 32, not 31:** RF-1219 (pending in Finance, no Support ticket) is kept, as the
  written rule says.

## AI design decisions (for the write-up)

- **AI only reads and writes; rules decide.** Matching, status, amounts and exceptions are rules.
  The only automatic match is an exact refund ID that is written in the message and found in a
  tracker (and belongs to the sender). Everything else waits for a person.
- **The rules check what the AI read.** An ID, route, agent or amount the AI returns is dropped
  unless it is actually written in the message. Dates after the message date are dropped.
- **Facts are chosen by rules** (including `expected_payout = Support amount - deduction`), and
  rules pick which instructions the model sees for this refund's situation.
- **Fact check:** every RF-ID, date, ₹ amount and number in a draft must be one of the facts, and
  any mention of a payment reference (UTR) is rejected. One regeneration, then "write manually".
  It cannot catch wrong words without numbers, which is why a person approves every draft.
- **Local model:** `qwen3:4b` on an 8 GB laptop. It is asked for JSON (the reply as a list of
  sentences) because in free text it wrote its reasoning into the reply. The sign-off is added by code.
- **Note reader:** suggestions only; agrees with the PAID/DECLINED lists on 9 of 11 notes, with the
  list phrases kept out of its prompt so the check is honest. It confidently reads "closed as per
  policy" as paid - the same trap the rules avoid for RF-1619.
