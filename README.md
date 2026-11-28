# ClaimPilot: AI Cashless Claims, Discharge & Claim-Status Copilot

> **🚀 Live Demo:** [Open ClaimPilot](https://claimpilot-6ft6.onrender.com)

A Flask + HTML/CSS prototype that ingests messy claim packets (bills, discharge summaries, policy e-cards, pre-auth forms and so on), checks coverage against policy clauses, validates medical necessity and length of stay against a guideline table, and audits the bill. It scores **fraud risk** and **delay risk**, recommends **Approve / Query / Reject** with a confidence score and cited reasons, and sends every case to a **human reviewer**. Each reviewer action is stored in the `review_actions` table.

**[🌐 Try the Live Application](https://claimpilot-6ft6.onrender.com)**

---

It runs fully offline for extraction and decisions. Decisions come from deterministic, explainable rules. Gemini (configured in `.env`) is optional and is used only for narratives, multilingual patient messages and the vision-agent fallback. Azure OpenAI or OpenAI remain supported fallbacks. The LLM never makes the decision.

---

## Quick Start

**Windows:** Double-click `run.bat` (or run it from a VS Code terminal).

### Manual Setup

```bash
python -m venv .venv
```

**Windows:**
```bash
.venv\Scripts\activate
```

**macOS/Linux:**
```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). On first run, the database (`instance/claims.db`) is created and loaded with 16 synthetic claim packets.

To rebuild the demo data, run `python seed.py`, or click **Reset demo data** on the tracker.

---

## Demo Walkthrough (about 5 minutes)

| **Claim** | **Scenario** | **What the copilot does** |
|---|---|---|
| CLM-1001 | Clean appendectomy | **Approve** (97%), fast-track |
| CLM-1002 | Cataract, ₹75k bill | Approve, capped at the ₹40k sub-limit, **Clause 5.2** |
| CLM-1003 | Cholecystectomy 10 months into the policy | **Reject**: 24-month waiting period, **Clause 3.2** |
| CLM-1004 | Dengue, 9-day stay | **Query**: LOS > guideline 3–6 days (already queried) |
| CLM-1005 | Same bill number as CLM-1001 | **Reject**, high fraud: duplicate claim, **Clause 7.3** |
| CLM-1006 | Discharge summary and lab report missing | **Awaiting Documents**, owner = hospital |
| CLM-1007 | Deluxe room above 1% of SI | Approve with room-rent and proportionate deduction (5.1 / 5.3) |
| CLM-1008 | Cosmetic rhinoplasty | **Reject**: exclusion **4.1** |
| CLM-1009 | Non-network nursing home | **Query**: cashless not admissible (6.1) |
| CLM-1010 | Knee replacement, ₹2.45L implant, padded bill | **Query**, medium fraud: inflated implant, duplicate line, non-payables, co-pay |
| CLM-1011 | 67-year-old with pneumonia | Approved, with 10% co-pay (5.4) |
| CLM-1012 | Gastroenteritis, "well hydrated" | **Query**: medical necessity not documented |
| CLM-1013 | Bill total ≠ line items | **Query**: ₹10k unsupported (7.2) |
| CLM-1014 | Bill name/date differ from other documents | **Query**, medium fraud: document mismatch |
| CLM-1015 | Accident 14 days into the policy | Approve: accident exempt from the 30-day wait (3.1); MLC required |
| CLM-1016 | Heart attack (STEMI) with angioplasty, over the remaining sum insured | Approve, capped at available SI (2.3) |

### Suggested Demo Flow

1. **Claim Tracker**: owner, pending action, delay reason and SLA for every claim.
2. **CLM-1010** (reviewer screen): the recommendation with its reasons and clause citations, risk factors, payable computation, coverage, clinical and billing checks, and extracted fields with confidence scores.
3. **Approve**, **Raise Query** or **Reject** a claim. Then look at **Audit Trail**: the action is in `review_actions`, overrides of the AI are flagged, and the agreement rate is tracked.
4. **CLM-1006**: upload a discharge summary from the claim page. The claim is re-analysed and moves from *Awaiting Documents* to *Pending Review*.
5. **Patient Status** → `CLM-1007`: a plain-language view of what is covered, what is missing and what the patient owes.
6. **New Claim**: upload a folder from `data/sample_packets/` (TXT/PDF) to run the full pipeline live.

---

## Architecture

```text
app.py                  Flask routes (tracker, queue, reviewer screen, patient view, audit, APIs)
db.py                   SQLite schema: policies, hospitals, claims, documents, review_actions, claim_events, audit_log
seed.py                 Builds the demo DB from data/sample_packets

engine/
  extractor.py           Document classification + regex field extraction (label variants), line items, cross-doc consistency
  policy_engine.py       Coverage rules -> each check cites its clause; payable computation (limits, sub-limits, co-pay, SI)
  clinical.py            Guideline match, length-of-stay and medical-necessity validation
  billing_audit.py       Missing documents, total mismatch, duplicate claims/lines, inflated totals/implants, padding
  decision.py             Fraud risk, delay risk, Approve/Query/Reject + confidence, claim-journey/SLA tracker
  review.py               Reviewer actions -> review_actions + audit_log, status transitions
  patient_comms.py        Plain-language patient updates
  llm.py                  Optional: grounded reviewer brief, multilingual patient message, vision transcription
  pipeline.py              ingest -> extract -> validate -> audit -> risk -> recommend -> track

data/
  policy_wording.json    Synthetic policy wording (clause IDs cited in every decision)
  guidelines.json        Synthetic guideline table (LOS, cost range, implant reference, admission criteria)
  master_data.json       Policies + network hospitals
  sample_packets/        16 synthetic claim packets (generated by scripts/generate_packets.py)

templates/, static/      HTML + CSS UI
```

### Database Table: `review_actions`

`id, claim_id, action (Approve|Query|Reject|Settle), reviewer, comments, approved_amount, query_items (JSON), ai_recommendation, ai_confidence, overrode_ai, previous_status, new_status, created_at`

---

## How the Scores Work

- **Fraud risk (0–1):** weighted indicators. Examples: duplicate claim +60, name mismatch +20, inflated total +18, total mismatch +18, inflated implant +15, early claim after inception +10, LOS excess +8, non-payable padding +4. Every factor is shown on the reviewer screen.
- **Delay risk (0–1):** missing documents, non-network hospital, clinical queries, high-severity billing flags, low extraction confidence, high claim value, previous queries, and time beyond SLA.
- **Recommendation:**
  - Hard policy failures (exclusion, waiting period, policy inactive) or a duplicate claim → **Reject**.
  - Missing documents, clinical failures, high-severity billing flags, soft failures (non-network) or fraud ≥ 0.45 → **Query**, with AI-drafted query items.
  - Otherwise → **Approve**, with an itemised payable computation.
  - Confidence reflects how strong the evidence is and the extraction quality. Low confidence or conflicting signals mark the case as *ambiguous*.
  - Every case needs reviewer sign-off.

---

## Optional LLM (Bonus Features)

Set `GEMINI_API_KEY` and optionally `GEMINI_MODEL` in `.env`. Gemini is used without an additional Python SDK through the Gemini REST API. Azure OpenAI/OpenAI remain optional fallbacks. This turns on:

- **LLM reviewer brief**: grounded only in the structured analysis, and cites clause IDs.
- **Patient message in Hindi, Tamil, Telugu and other languages**: on the patient page.
- **Vision agent**: upload a PNG or JPG of a scanned bill or handwritten prescription. It is transcribed, then passed through the same extractor.

---

## OCR

Digital PDF pages are read with PyMuPDF/pypdf text extraction. Low-text or scanned pages are OCRed locally with Tesseract through `pytesseract`; Gemini vision is only a configured fallback. Install Tesseract OCR on Windows (for example with the UB Mannheim installer), add `C:\Program Files\Tesseract-OCR` to `PATH`, and set `TESSERACT_CMD` if needed. Handwriting or low-confidence OCR is marked `[illegible]`/uncertain and is never treated as a confirmed fact by the deterministic rules.

---

## APIs

- `GET /api/claims/<id>`: full analysis as JSON
- `GET /api/claims/<id>/status`: owner, pending action and delay reason (can be used by a voice or chat bot)

---

**Disclaimer:** The policy wording, guideline table, hospitals, people and claims are all synthetic and for prototype use only. Before any real evaluation, replace them with an approved policy wording PDF and a clinical tariff/guideline table.
