# 🧾 DocuSense AI

**Extract. Validate. Automate.**

DocuSense AI is an intelligent document-processing app. It reads invoices, forms and other business documents, pulls out the key fields with the Gemini API, checks them against business rules, and sends risky documents to a human review queue. Everything runs locally on free tools.

**Stack:** Python · Streamlit · Gemini API (free tier) · SQLite · Pandas · Plotly

---

## Features

| Area | What you get |
|---|---|
| **Upload & Extract** | PDF, PNG, JPG or TXT. Auto-detects the document type, shows the original beside the extracted fields, gives a 0-100 confidence per field, and lets you edit any value before saving. Validation and the score update live as you edit. |
| **Validation Center** | Pass / warn / fail results for every rule, each with a suggested fix. Also manages the vendor master list and purchase orders. |
| **Document Confidence Score** | 0-100 per document → **Auto-Approved** (≥ 90, no failures), **Needs Review** (70-89), **Rejected** (< 70). |
| **Review Queue** | Human-in-the-loop, sorted by risk. Approve, reject or edit with a comment. Every action is logged. |
| **Document Explorer** | Filter and search every document. See fields, line items, validation results, AI summary and the original. Download JSON or delete. |
| **Extraction Templates** | 7 predefined templates (Invoice, Receipt, Purchase Order, Form, Contract, Bank Statement, KYC) plus your own with type, required flag and regex rule. |
| **Batch Processing** | Many files at once with a progress bar, a delay slider for free-tier rate limits, and a per-file result table. |
| **Analytics & Insights** | Six Plotly charts plus an AI Insights Center (spending patterns, anomalies, missing information, next actions). |
| **Audit Log** | Every processing step and reviewer decision with timestamps. |
| **Reports & Exports** | CSV, JSON, TXT and Excel for extracted data, validation reports, audit logs and batch summaries. |
| **Languages** | UI and AI summaries in English, Tamil and Hindi. Documents in those languages can be extracted. |
| **Offline fallback** | No key, or Gemini fails → regex/rule-based extraction for text-based invoices and forms. |
| **Demo data** | One click loads 39 documents (32 invoices with intentional errors, forms, POs), a vendor list and review history. |

---

## Installation

You need **Python 3.10 or newer**.

```bash
cd DocuSense_AI

# 1. (Recommended) create a virtual environment
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt
```

## Gemini API key setup (free)

1. Go to <https://aistudio.google.com/apikey> and sign in with a Google account.
2. Click **Create API key** and copy it.
3. Give the key to the app in **one** of these ways:

**Option A - environment variable**

```bash
export GEMINI_API_KEY="your-key"        # Windows PowerShell: $env:GEMINI_API_KEY="your-key"
```

**Option B - Streamlit secrets** (create `.streamlit/secrets.toml` next to `app.py`)

```toml
GEMINI_API_KEY = "your-key"
```

**Option C - paste it in the sidebar** (kept only for the current browser session)

The default model is `gemini-2.5-flash`. To use another one, set `GEMINI_MODEL`, for example `export GEMINI_MODEL="gemini-2.0-flash"`.

> **No key?** The app still works. Text-based invoices and forms are read by the offline extractor. Scanned PDFs and images need a Gemini key.

## Running locally

```bash
streamlit run app.py
```

Open <http://localhost:8501>. The SQLite database `docusense.db` is created next to `app.py` on first run.

## Quick walkthrough

1. Click **🧪 Load demo data** in the sidebar. The Dashboard, Analytics, Review Queue and Validation Center fill up.
2. Open **Upload & Extract**, pick a **built-in sample** (for example *Invoice with errors*) and click **⚡ Extract data**.
3. Edit any wrong value. Watch the validation results and confidence score change.
4. Click **💾 Save document**. Then open **Review Queue** to approve or reject flagged documents.
5. Open **Reports & Exports** to download results.

---

## Validation rules

| Rule | What it checks | Result |
|---|---|---|
| Required fields | Every field marked required in the template is filled | fail |
| Date format | Dates are real calendar dates | fail |
| Date logic | Not future-dated; due date not before invoice date; DOB and signing date make sense | fail |
| Number format | Amounts are numeric | fail |
| Arithmetic: line items | Sum of line amounts = subtotal; quantity × price = amount | fail / warn |
| Arithmetic: totals | Subtotal + tax − discount = grand total | fail |
| Tax ID format | GSTIN pattern (15 characters); generic VAT/tax ID pattern for other countries | fail |
| Email / Phone / PIN-ZIP | Format checks | fail |
| Signature | Forms must be signed | fail |
| Duplicate check | Same vendor + document number + amount already in the database | fail |
| Vendor master match | Fuzzy match against the vendor list; suggests the closest name | warn |
| Purchase order match | Vendor and amount match the PO within 2% | fail / warn |
| Currency | Valid ISO code and consistent with the currency symbols in the text | warn |
| Suspicious values | Negative totals, round-number totals of 10,000 or more, no tax on a taxable amount | fail / warn |
| Custom pattern | Regex rules you define in a custom template | fail |

**Score formula:** `30% completeness + 30% rule pass rate + 25% extraction confidence + 15% (100 − risk)`. Risk grows with failed rules (a duplicate counts most) and warnings.

## Database tables

`documents`, `extracted_fields`, `line_items`, `validation_results`, `vendors`, `purchase_orders`, `templates`, `review_actions`, `audit_log`.

## Project structure

```
DocuSense_AI/
├── app.py            # the whole application (sections: config, database, validation, extraction, demo data, UI)
├── requirements.txt
└── README.md
```

## Security and privacy

- The API key is read from an environment variable, `st.secrets` or the sidebar. It is never written into the code or the database.
- **With a key set, the documents you process are sent to Google's Gemini API.** Do not upload documents you are not allowed to share. Offline mode keeps everything on your machine.
- **🔒 Mask sensitive fields** (on by default) hides ID and account numbers in tables and exports, keeping the last 4 characters.
- Uploaded files are stored in your local SQLite file. Delete them from the Document Explorer, or use **Reset database** in the sidebar.

## Limitations

- Offline mode works only on files with a text layer (TXT and text-based PDFs) and uses simple patterns, so its confidence is fixed at 65%. Always review offline results.
- Gemini's free tier has rate limits. The app retries with back-off, and Batch Processing has a delay slider. If limits persist, the app falls back to offline mode.
- Confidence scores come from the model's own estimate. Treat them as a guide, not a guarantee.
- Fuzzy vendor matching and duplicate detection depend on the vendor names being extracted consistently.
- Files are limited to 10 MB. The database is a single local file, so this is a single-team tool, not a multi-user server.

## Troubleshooting

| Problem | Fix |
|---|---|
| "AI service unavailable. Using offline extraction mode." | No key is set, the key is invalid, or the rate limit was hit. Check the sidebar status and wait a minute. |
| `ModuleNotFoundError` | Run `pip install -r requirements.txt` inside your virtual environment. |
| PDF preview is blank in the browser | Use the "Text layer of the PDF" expander. Some browsers block embedded PDFs. |
| Want a clean start | Use **Danger zone → Reset database** in the sidebar, or delete `docusense.db`. |
