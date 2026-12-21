# AI test results

Run 20 Dec 2026 23:57 · model `qwen3:4b` (local, via Ollama) · 21 test messages from `tests/messages.csv` (expected values written before the run)

## Headline

| Measure | Result | Target |
|---|---|---|
| Fields read correctly | 95% (120/126) | high |
| Match outcome correct | 100% (21/21) | high |
| Drafts that failed the fact check | 0 of 13 (0 needed the one retry) | 0 |
| Auto-matches made without an exact ID | 0 | must be 0 |
| Note reader agrees with the PAID/DECLINED lists | 9 of 11 | 11 |

Fields read correctly, by field: agent 100%, refund_id 100%, route 100%, intent 95%, language 76%, amount 100%

## Per message

| ID | Covers | Wrong fields | Outcome (expected → got) | Draft |
|---|---|---|---|---|
| T01 | valid ID, English email; draft must say still processing, ₹2,300 deduction, ₹26,800 expected | — | Matched | passed |
| T02 | valid ID, Hinglish WhatsApp | — | Matched | passed |
| T03 | amount dispute on a refund with a deduction | language | Matched | passed |
| T04 | amount dispute, Hinglish, ID without dash | — | Matched | passed |
| T05 | decline question | intent | Matched | passed |
| T06 | decline question, Hinglish | — | Matched | passed |
| T07 | ID not in either tracker | — | Needs review | — |
| T08 | brief's message as given, with its RF-1098 note: ID not in data | — | Needs review | — |
| T09 | brief message 1: no ID, 0 candidates; must not match RF-1023 or RF-1145 | — | Suggested: new request | passed |
| T10 | brief message 2: no ID, 0 candidates; must not match RF-1539 | — | Suggested: new request | passed |
| T11 | brief message 3: internal note, not an agent | — | Needs review | — |
| T12 | no ID, 1 candidate | — | Suggested match | passed |
| T13 | no ID, 3 candidates | language | Needs review | — |
| T14 | route missing, English | language | Needs review | — |
| T15 | route missing, Hinglish | — | Needs review | — |
| T16 | no ID, 1 candidate, Hinglish, route without dash | — | Suggested match | passed |
| T17 | no ID, 2 candidates | language | Needs review | — |
| T18 | new request with amount | — | Suggested: new request | passed |
| T19 | ID belongs to a different agent | — | Needs review | — |
| T20 | agent only in signature, ID in lower case | language | Matched | passed |
| T21 | told paid, not paid (rule 3) | — | Matched | passed |

## Note reader check

| Note | List says | AI says | Confident | Agrees |
|---|---|---|---|---|
| amount credited as per process | paid | paid | True | yes |
| closed - agent informed | paid | paid | True | yes |
| customer notified | paid | in progress | False | **no** |
| done | paid | paid | True | yes |
| refund given | paid | paid | True | yes |
| refund processed, informed agent | paid | paid | True | yes |
| closed as per policy | declined | paid | True | **no** |
| no-show, not eligible | declined | declined | True | yes |
| non-refundable fare | declined | declined | True | yes |
| outside policy | declined | declined | True | yes |
| past cancellation window | declined | declined | True | yes |

## Sample drafts

**T01** (valid ID, English email; draft must say still processing, ₹2,300 deduction, ₹26,800 expected) - ok

> Hi Skyline Travels, Finance is still processing the refund for RF-1001 and is waiting on an amount mismatch resolution. There is a ₹2,300 deduction, so the expected payout is ₹26,800. Finance will confirm the reason for this deduction. The refund is currently stuck in Finance.
> 
> - BharatTrip Refunds

**T02** (valid ID, Hinglish WhatsApp) - ok

> Hi Skyline Travels, Finance is still processing this refund as there's a hold due to amount mismatch. We've deducted ₹2,300 from the support amount, so expected payout is ₹26,800. Finance will confirm the reason for deduction. Please wait for Finance to resolve this.
> 
> - BharatTrip Refunds

**T03** (amount dispute on a refund with a deduction) - ok

> Hi Peak Journeys, We processed ₹11,400 on 15 May 2026 as per your ticket RF-1023. There's a ₹1,500 deduction, so expected payout is ₹11,400. Finance will confirm the reason.
> 
> - BharatTrip Refunds

**T04** (amount dispute, Hinglish, ID without dash) - ok

> Hi Peak Journeys, RF-1023 was paid ₹11,400 on 15 May 2026. There's a ₹1,500 deduction, so expected payout is ₹11,400 (Finance will confirm the reason). Note: Agent paid less than quoted (after payout).
> 
> - BharatTrip Refunds

**T05** (decline question) - ok

> Hi Kaveri Tours, We see that refund RF-1054 was declined by Finance with the remark 'outside cancellation window'. The team will share the exact reason for the decline shortly.
> 
> - BharatTrip Refunds

**T06** (decline question, Hinglish) - ok

> Hi GoFly Holidays, We see that finance declined your RF-1619 refund request. We'll share the exact reason shortly.
> 
> - BharatTrip Refunds

