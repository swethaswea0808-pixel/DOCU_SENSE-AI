"""
DocuSense AI - Extract. Validate. Automate.
===========================================
Intelligent document processing: extract key information from invoices,
forms and business documents, validate it against business rules, and route
risky documents to a human review queue.

Stack (all free): Streamlit, Gemini API (free tier), SQLite, Pandas, Plotly.

File layout (single file, organised in sections):
  1. Config & constants      5. Validation engine & scoring
  2. Translations & CSS      6. Extraction (Gemini + offline fallback)
  3. Database layer          7. Demo data generator
  4. Helpers                 8. UI components, pages and main()
"""
from __future__ import annotations

import base64
import copy
import html
import io
import json
import logging
import os
import random
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path
from statistics import mean

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # keep the console quiet for damaged PDFs

st.set_page_config(page_title="DocuSense AI", page_icon="🧾", layout="wide",
                   initial_sidebar_state="expanded")

# =============================================================================
# 1. CONFIG & CONSTANTS
# =============================================================================
APP_NAME = "DocuSense AI"
DB_PATH = Path(__file__).with_name("docusense.db")
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")  # free-tier friendly
MAX_MB = 10
ALLOWED_EXT = ["pdf", "png", "jpg", "jpeg", "txt"]
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg",
        "jpeg": "image/jpeg", "txt": "text/plain"}
SENSITIVE_FIELDS = {"id_number", "account_number", "bank_account"}
FIELD_TYPES = ["text", "number", "date", "email", "phone", "pin", "taxid", "yesno"]
CURRENCIES = {"INR", "USD", "EUR", "GBP", "AED", "SGD", "AUD", "CAD", "JPY"}
SYMBOLS = {"₹": "INR", "€": "EUR", "£": "GBP", "$": "USD"}

# Money-type documents share arithmetic / duplicate / vendor rules.
MONEY_TYPES = {"invoice", "receipt", "purchase_order"}
NUMBER_KEY = {"invoice": "invoice_number", "receipt": "receipt_number", "purchase_order": "po_number"}
DATE_KEY = {"invoice": "invoice_date", "receipt": "receipt_date", "purchase_order": "po_date"}
DUE_KEY = {"invoice": "due_date", "purchase_order": "delivery_date"}
PARTY_KEY = {"invoice": "vendor_name", "receipt": "merchant_name", "purchase_order": "vendor_name"}

# Regexes used by the validation engine
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GENERIC_TAX_RE = re.compile(r"^[A-Z]{0,3}[A-Z0-9\-]{8,15}$")
EMAIL_RE = re.compile(r"^[\w.+\-]+@[\w\-]+(\.[\w\-]+)+$")
PHONE_RE = re.compile(r"^\+?[\d\s\-()]{8,16}$")
PIN_RE = re.compile(r"^(\d{6}|\d{5}(-\d{4})?)$")


def F(name: str, typ: str = "text", req: bool = False, regex: str = "") -> dict:
    """Build a template field definition."""
    return {"name": name, "type": typ, "required": req, "regex": regex}


# Predefined extraction templates: doc_type -> (display name, fields)
BUILTIN_TEMPLATES = {
    "invoice": ("Invoice", [
        F("invoice_number", req=True), F("invoice_date", "date", True), F("due_date", "date"),
        F("vendor_name", req=True), F("vendor_tax_id", "taxid"), F("buyer_name"),
        F("billing_address"), F("po_number"), F("subtotal", "number", True),
        F("tax", "number"), F("discount", "number"), F("grand_total", "number", True),
        F("currency", req=True), F("payment_terms"), F("email", "email"), F("phone", "phone")]),
    "receipt": ("Receipt", [
        F("receipt_number", req=True), F("receipt_date", "date", True), F("merchant_name", req=True),
        F("subtotal", "number"), F("tax", "number"), F("grand_total", "number", True),
        F("currency", req=True), F("payment_method")]),
    "purchase_order": ("Purchase Order", [
        F("po_number", req=True), F("po_date", "date", True), F("vendor_name", req=True),
        F("buyer_name"), F("delivery_date", "date"), F("subtotal", "number"), F("tax", "number"),
        F("grand_total", "number", True), F("currency", req=True)]),
    "form": ("Application Form", [
        F("applicant_name", req=True), F("dob", "date", True), F("address", req=True),
        F("pin_code", "pin"), F("phone", "phone"), F("email", "email"),
        F("id_number", req=True), F("signature_present", "yesno", True), F("date_signed", "date")]),
    "contract": ("Contract (key terms)", [
        F("parties", req=True), F("effective_date", "date", True), F("end_date", "date"),
        F("contract_value", "number"), F("currency"), F("reference_number")]),
    "bank_statement": ("Bank Statement", [
        F("account_holder", req=True), F("account_number", req=True), F("bank_name"),
        F("statement_period"), F("opening_balance", "number"), F("closing_balance", "number"),
        F("currency")]),
    "kyc": ("ID / KYC Form", [
        F("full_name", req=True), F("dob", "date", True), F("id_type"), F("id_number", req=True),
        F("address"), F("phone", "phone"), F("email", "email"), F("signature_present", "yesno")]),
}

# =============================================================================
# 2. TRANSLATIONS & CSS
# =============================================================================
PAGES = [("dashboard", "📊"), ("upload", "📤"), ("validation", "✅"), ("review", "🧑‍⚖️"),
         ("explorer", "🗂️"), ("templates", "🧩"), ("batch", "⚙️"), ("analytics", "📈"),
         ("audit", "📜"), ("reports", "📥")]

I18N = {
    "English": {
        "tagline": "Extract. Validate. Automate.",
        "dashboard": "Dashboard", "upload": "Upload & Extract", "validation": "Validation Center",
        "review": "Review Queue", "explorer": "Document Explorer", "templates": "Extraction Templates",
        "batch": "Batch Processing", "analytics": "Analytics & Insights", "audit": "Audit Log",
        "reports": "Reports & Exports"},
    "Tamil": {
        "tagline": "பிரித்தெடுக்கவும். சரிபார்க்கவும். தானியக்கமாக்கவும்.",
        "dashboard": "டாஷ்போர்டு", "upload": "பதிவேற்றம் & பிரித்தெடுத்தல்",
        "validation": "சரிபார்ப்பு மையம்", "review": "மதிப்பாய்வு வரிசை",
        "explorer": "ஆவண உலாவி", "templates": "பிரித்தெடுப்பு வார்ப்புருக்கள்",
        "batch": "தொகுதி செயலாக்கம்", "analytics": "பகுப்பாய்வு & நுண்ணறிவு",
        "audit": "தணிக்கைப் பதிவு", "reports": "அறிக்கைகள் & ஏற்றுமதி"},
    "Hindi": {
        "tagline": "निकालें. सत्यापित करें. स्वचालित करें.",
        "dashboard": "डैशबोर्ड", "upload": "अपलोड और निष्कर्षण", "validation": "सत्यापन केंद्र",
        "review": "समीक्षा कतार", "explorer": "दस्तावेज़ एक्सप्लोरर",
        "templates": "निष्कर्षण टेम्पलेट", "batch": "बैच प्रोसेसिंग",
        "analytics": "विश्लेषण और अंतर्दृष्टि", "audit": "ऑडिट लॉग", "reports": "रिपोर्ट और निर्यात"},
}


def t(key: str) -> str:
    """Translate a UI string using the language chosen in the sidebar."""
    lang = st.session_state.get("lang", "English")
    return I18N.get(lang, I18N["English"]).get(key, I18N["English"].get(key, key))


CSS = """
<style>
#MainMenu, footer {visibility: hidden;}
.block-container {padding-top: 1.4rem; max-width: 1300px;}
.hero {background: linear-gradient(120deg,#4338ca 0%,#7c3aed 55%,#0891b2 100%); color:#fff;
  padding:1.6rem 2rem; border-radius:20px; margin-bottom:1.2rem; box-shadow:0 10px 30px rgba(67,56,202,.28);}
.hero h1 {margin:0; font-size:2rem; color:#fff; padding:0;}
.hero p {margin:.3rem 0 0; opacity:.92; font-size:1.05rem;}
.kpi {background:rgba(127,127,127,.08); border:1px solid rgba(127,127,127,.22); border-radius:16px;
  padding:1rem 1.1rem; transition:all .2s ease; height:100%;}
.kpi:hover {transform:translateY(-4px); box-shadow:0 8px 24px rgba(0,0,0,.16); border-color:#7c3aed;}
.kpi .i {font-size:1.4rem;}
.kpi .v {font-size:1.65rem; font-weight:700; line-height:1.25;}
.kpi .l {opacity:.7; font-size:.85rem;}
.badge {display:inline-block; padding:.12rem .6rem; border-radius:999px; font-size:.78rem; font-weight:600;}
.badge.ok {background:rgba(34,197,94,.18); color:#16a34a;}
.badge.warn {background:rgba(245,158,11,.2); color:#d97706;}
.badge.fail {background:rgba(239,68,68,.18); color:#dc2626;}
.vrow {border-left:4px solid; border-radius:10px; padding:.55rem .9rem; margin:.4rem 0; background:rgba(127,127,127,.06);}
.vrow.ok {border-color:#22c55e;} .vrow.warn {border-color:#f59e0b;} .vrow.fail {border-color:#ef4444;}
.vrow .fix {opacity:.75; font-size:.88rem;}
.brand {font-size:1.4rem; font-weight:800; background:linear-gradient(90deg,#7c3aed,#06b6d4);
  -webkit-background-clip:text; -webkit-text-fill-color:transparent;}
.tagline {opacity:.7; font-size:.85rem; margin-top:-.4rem;}
@media (max-width: 768px) {.hero {padding:1.1rem 1.2rem;} .hero h1 {font-size:1.4rem;} .kpi .v {font-size:1.3rem;}}
</style>
"""

# =============================================================================
# 3. DATABASE LAYER (SQLite)
# =============================================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT, mime TEXT, doc_type TEXT, status TEXT,
  score REAL, confidence REAL, risk REAL, mode TEXT, summary TEXT, anomalies TEXT, raw_text TEXT,
  file_blob BLOB, proc_seconds REAL, batch_id TEXT, reviewed INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS extracted_fields(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, field TEXT, value TEXT, confidence REAL);
CREATE TABLE IF NOT EXISTS line_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, description TEXT, quantity REAL,
  unit_price REAL, amount REAL);
CREATE TABLE IF NOT EXISTS validation_results(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, rule TEXT, field TEXT, status TEXT,
  message TEXT, fix TEXT);
CREATE TABLE IF NOT EXISTS vendors(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, tax_id TEXT);
CREATE TABLE IF NOT EXISTS purchase_orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, po_number TEXT UNIQUE, vendor TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS templates(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_type TEXT UNIQUE, name TEXT, fields_json TEXT,
  builtin INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS review_actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, action TEXT, comment TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, doc_id INTEGER, detail TEXT, created_at TEXT);
"""


@st.cache_resource(show_spinner=False)
def get_conn() -> sqlite3.Connection:
    """Open (once per server process) the SQLite connection and seed templates."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.executescript(SCHEMA)
    for key, (name, fields) in BUILTIN_TEMPLATES.items():
        conn.execute("INSERT OR IGNORE INTO templates(doc_type,name,fields_json,builtin) VALUES(?,?,?,1)",
                     (key, name, json.dumps(fields)))
    conn.commit()
    return conn


def q(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Run a SELECT and return a DataFrame."""
    return pd.read_sql_query(sql, get_conn(), params=params)


def ex(sql: str, params: tuple = ()) -> int:
    """Run a write statement, commit, and return lastrowid."""
    conn = get_conn()
    cur = conn.execute(sql, params)
    conn.commit()
    return cur.lastrowid


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def audit(event: str, doc_id: int | None = None, detail: str = "", when: str | None = None) -> None:
    """Append an entry to the audit log."""
    ex("INSERT INTO audit_log(event,doc_id,detail,created_at) VALUES(?,?,?,?)",
       (event, doc_id, detail, when or now_iso()))


def get_templates() -> dict[str, dict]:
    """Return all templates keyed by doc_type."""
    df = q("SELECT doc_type,name,fields_json,builtin FROM templates ORDER BY builtin DESC, name")
    return {r["doc_type"]: {"name": r["name"], "fields": json.loads(r["fields_json"]),
                            "builtin": int(r["builtin"])} for r in df.to_dict("records")}


# =============================================================================
# 4. HELPERS
# =============================================================================
DATE_FORMATS = ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y",
                "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d/%m/%y"]


def sv(x) -> str:
    """Safe string: None/NaN -> '' and strip whitespace."""
    if x is None:
        return ""
    try:
        if pd.isna(x):
            return ""
    except (TypeError, ValueError):
        pass
    return str(x).strip()


def parse_date(s) -> date | None:
    """Parse many common date formats (day-first for ambiguous ones)."""
    s = sv(s)
    if not s:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def to_num(v) -> float | None:
    """Convert '₹ 1,250.50' / 1250 / '1250.5' to float; None if impossible."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return None if v != v else float(v)
    cleaned = re.sub(r"[^\d.\-]", "", str(v).replace(",", ""))
    try:
        return float(cleaned)
    except ValueError:
        return None


def clean_value(val, typ: str = "text", name: str = "") -> str:
    """Normalise a raw extracted value into a tidy string."""
    v = sv(val)
    if not v or v.lower() in ("null", "none", "n/a", "nan"):
        return ""
    if typ == "number":
        n = to_num(v)
        return f"{n:.2f}" if n is not None else v
    if typ == "date":
        d = parse_date(v)
        return d.isoformat() if d else v
    if typ == "yesno":
        low = v.lower()
        if low in ("yes", "true", "y", "present", "signed"):
            return "yes"
        if low in ("no", "false", "n", "absent", "missing"):
            return "no"
        return v
    if typ == "taxid":
        return re.sub(r"\s", "", v).upper()
    if name == "currency":
        return SYMBOLS.get(v) or ("INR" if v.upper().startswith("RS") else v.upper())
    return v


def clean_items(rows) -> list[dict]:
    """Turn a DataFrame / list of dicts into validated numeric line items."""
    if isinstance(rows, pd.DataFrame):
        rows = rows.to_dict("records")
    out = []
    for r in rows or []:
        item = {"description": sv(r.get("description")), "quantity": to_num(r.get("quantity")) or 0.0,
                "unit_price": to_num(r.get("unit_price")) or 0.0, "amount": to_num(r.get("amount")) or 0.0}
        if item["description"] or item["quantity"] or item["unit_price"] or item["amount"]:
            out.append(item)
    return out


def mask_val(field: str, v: str) -> str:
    """Mask sensitive values, keeping only the last 4 characters."""
    v = sv(v)
    if field in SENSITIVE_FIELDS and v:
        return "•" * max(len(v) - 4, 0) + v[-4:]
    return v


def mask_df(df: pd.DataFrame, field_col: str = "field", value_col: str = "value") -> pd.DataFrame:
    """Apply masking to a long-format fields DataFrame when the sidebar toggle is on."""
    df = df.copy()
    if st.session_state.get("mask", True) and not df.empty:
        df[value_col] = [mask_val(f, v) for f, v in zip(df[field_col], df[value_col])]
    return df


# =============================================================================
# 5. VALIDATION ENGINE & SCORING
# =============================================================================
def validate(doc_type: str, fields: dict, items: list[dict], exclude_id: int | None = None,
             raw_text: str = "") -> list[dict]:
    """Run every business rule; returns a list of {rule, field, status, message, fix}.

    status is one of: pass | warn | fail.
    """
    out: list[dict] = []

    def add(rule, field, status, message, fix=""):
        out.append({"rule": rule, "field": field, "status": status, "message": message, "fix": fix})

    tpl = get_templates().get(doc_type, {}).get("fields", [])
    names = [f["name"] for f in tpl]
    val = lambda k: sv(fields.get(k))  # noqa: E731
    today = date.today()

    # --- 1. Required fields --------------------------------------------------
    required = [f["name"] for f in tpl if f["required"]]
    missing = [n for n in required if not val(n)]
    if missing:
        add("Required fields", ", ".join(missing), "fail", f"Missing required field(s): {', '.join(missing)}.",
            "Fill the value from the document, or upload a clearer copy.")
    elif required:
        add("Required fields", "-", "pass", f"All {len(required)} required fields are present.")

    # --- 2. Format checks driven by field type --------------------------------
    checks = [
        ("date", "Date format", lambda v: parse_date(v) is not None, "Use a real calendar date, e.g. 2026-03-14."),
        ("number", "Number format", lambda v: to_num(v) is not None, "Enter digits only, e.g. 12500.00."),
        ("email", "Email format", lambda v: bool(EMAIL_RE.match(v)), "Check for typos, e.g. name@company.com."),
        ("phone", "Phone format", lambda v: bool(PHONE_RE.match(v)), "Use 8-15 digits with an optional +country code."),
        ("pin", "PIN/ZIP format", lambda v: bool(PIN_RE.match(v)), "Use a 6-digit PIN or 5-digit ZIP code."),
    ]
    for ftype, rule, ok, fix in checks:
        present = [f["name"] for f in tpl if f["type"] == ftype and val(f["name"])]
        bad = [n for n in present if not ok(val(n))]
        if bad:
            add(rule, ", ".join(bad), "fail", f"Invalid value in: {', '.join(bad)}.", fix)
        elif present:
            add(rule, ", ".join(present), "pass", f"{len(present)} field(s) look valid.")

    for n in [f["name"] for f in tpl if f["type"] == "taxid" and val(f["name"])]:
        v = val(n).replace(" ", "").upper()
        if GSTIN_RE.match(v):
            add("Tax ID format", n, "pass", "Valid GSTIN structure.")
        elif re.match(r"^\d{2}[A-Z]{3,5}", v):
            add("Tax ID format", n, "fail", f"'{v}' looks like a GSTIN but is not a valid 15-character GSTIN.",
                "Re-check the GSTIN on the original document (format: 33AABCA1234F1Z5).")
        elif GENERIC_TAX_RE.match(v):
            add("Tax ID format", n, "pass", "Accepted as a generic VAT / tax ID.")
        else:
            add("Tax ID format", n, "fail", f"'{v}' is not a recognised tax ID format.", "Verify the tax ID.")

    if "signature_present" in names and val("signature_present"):
        if val("signature_present").lower() in ("yes", "true"):
            add("Signature", "signature_present", "pass", "Signature detected.")
        else:
            add("Signature", "signature_present", "fail", "The form is not signed.", "Ask the applicant to sign and resubmit.")

    for f in tpl:  # custom regex rules from templates
        if f.get("regex") and val(f["name"]):
            try:
                if not re.fullmatch(f["regex"], val(f["name"])):
                    add("Custom pattern", f["name"], "fail", f"'{val(f['name'])}' does not match pattern {f['regex']}.",
                        "Correct the value to match the template rule.")
            except re.error:
                add("Custom pattern", f["name"], "warn", f"Template pattern for {f['name']} is not a valid regex.")

    # --- 3. Date logic ---------------------------------------------------------
    dk = DATE_KEY.get(doc_type)
    if dk and parse_date(val(dk)):
        d0 = parse_date(val(dk))
        problems = []
        if d0 > today:
            problems.append(f"{dk} ({d0}) is in the future")
        due = parse_date(val(DUE_KEY.get(doc_type, "")))
        if due and due < d0:
            problems.append(f"{DUE_KEY[doc_type]} ({due}) is before {dk} ({d0})")
        add("Date logic", dk, "fail" if problems else "pass", "; ".join(problems) + "." if problems else "Dates are consistent.",
            "Check the dates on the original document." if problems else "")
    if "dob" in fields and parse_date(val("dob")):
        dob = parse_date(val("dob"))
        signed = parse_date(val("date_signed"))
        problems = []
        if dob > today:
            problems.append("date of birth is in the future")
        elif (today - dob).days / 365.25 > 120:
            problems.append("date of birth implies an age over 120")
        if signed and (signed < dob or signed > today):
            problems.append("date signed is before birth or in the future")
        add("Date logic", "dob", "fail" if problems else "pass", "; ".join(problems).capitalize() + "." if problems else "Dates are consistent.",
            "Verify dates with the applicant." if problems else "")

    # --- 4. Money-document business rules --------------------------------------
    if doc_type in MONEY_TYPES:
        sub, tax, disc, tot = (to_num(val(k)) for k in ("subtotal", "tax", "discount", "grand_total"))
        if items and sub is not None:
            s = round(sum(i["amount"] for i in items), 2)
            bad_lines = [i["description"] or "(no description)" for i in items
                         if i["quantity"] and i["unit_price"] and abs(i["quantity"] * i["unit_price"] - i["amount"]) > 0.05]
            if abs(s - sub) > max(0.05, 0.001 * abs(sub)):
                add("Arithmetic: line items", "subtotal", "fail", f"Line items add up to {s:,.2f} but subtotal is {sub:,.2f}.",
                    "Correct the subtotal or a line-item amount.")
            elif bad_lines:
                add("Arithmetic: line items", "line_items", "warn", f"Quantity × price ≠ amount for: {', '.join(bad_lines)}.",
                    "Check quantity, unit price and amount on those lines.")
            else:
                add("Arithmetic: line items", "subtotal", "pass", "Line items add up to the subtotal.")
        if sub is not None and tot is not None:
            exp = round(sub + (tax or 0) - (disc or 0), 2)
            if abs(exp - tot) > max(0.05, 0.001 * abs(tot)):
                add("Arithmetic: totals", "grand_total", "fail",
                    f"Subtotal + tax − discount = {exp:,.2f}, but grand total is {tot:,.2f}.",
                    f"Expected total is {exp:,.2f}; verify tax, discount and total.")
            else:
                add("Arithmetic: totals", "grand_total", "pass", "Subtotal + tax − discount equals the grand total.")

        nk, pk = NUMBER_KEY[doc_type], PARTY_KEY[doc_type]
        if val(nk) and val(pk):  # duplicate detection
            rows = q("""SELECT d.id FROM documents d
                        JOIN extracted_fields a ON a.doc_id=d.id AND a.field=? AND a.value=?
                        JOIN extracted_fields b ON b.doc_id=d.id AND b.field=? AND lower(b.value)=lower(?)
                        WHERE d.doc_type=? AND d.id<>?""",
                     (nk, val(nk), pk, val(pk), doc_type, exclude_id or -1))
            dups = []
            for did in rows["id"].tolist():
                t2 = q("SELECT value FROM extracted_fields WHERE doc_id=? AND field='grand_total'", (int(did),))
                other = to_num(t2["value"].iloc[0]) if len(t2) else None
                if tot is None or other is None or abs(other - tot) < 0.01:
                    dups.append(int(did))
            if dups:
                add("Duplicate check", nk, "fail", f"Same vendor, number and amount already exist in document(s) #{', #'.join(map(str, dups))}.",
                    "Confirm this is not a re-submission, then reject the duplicate.")
            else:
                add("Duplicate check", nk, "pass", "No duplicate found.")

        party = val(pk)
        if party:  # vendor master fuzzy match
            vendors = q("SELECT name FROM vendors")["name"].tolist()
            lower = {v.lower(): v for v in vendors}
            if not vendors:
                add("Vendor master match", pk, "pass", "No vendor master loaded - check skipped.")
            elif party.lower() in lower:
                add("Vendor master match", pk, "pass", "Vendor found in the master list.")
            else:
                m = get_close_matches(party.lower(), list(lower), n=1, cutoff=0.6)
                if m:
                    add("Vendor master match", pk, "warn", f"'{party}' is not in the vendor master; closest is '{lower[m[0]]}'.",
                        f"Use '{lower[m[0]]}' if it is the same vendor.")
                else:
                    add("Vendor master match", pk, "warn", f"'{party}' is not in the vendor master.",
                        "Onboard the vendor or check for a different legal name.")

        if doc_type == "invoice" and val("po_number"):  # PO matching
            po = q("SELECT vendor, amount FROM purchase_orders WHERE po_number=?", (val("po_number"),))
            if po.empty:
                add("Purchase order match", "po_number", "warn", f"PO {val('po_number')} was not found.", "Check the PO number.")
            else:
                pv, pa = str(po.iloc[0]["vendor"]), float(po.iloc[0]["amount"])
                v_ok = SequenceMatcher(None, pv.lower(), val("vendor_name").lower()).ratio() >= 0.8
                a_ok = tot is not None and abs(tot - pa) <= 0.02 * pa
                if v_ok and a_ok:
                    add("Purchase order match", "po_number", "pass", "Vendor and amount match the PO (2% tolerance).")
                else:
                    why = []
                    if not v_ok:
                        why.append(f"vendor differs (PO: {pv})")
                    if not a_ok:
                        why.append(f"amount differs (PO: {pa:,.2f})")
                    add("Purchase order match", "po_number", "fail", f"Invoice does not match PO: {', '.join(why)}.",
                        "Hold payment until the difference is explained.")

        cur = val("currency").upper()
        if cur:  # currency consistency
            found = {code for sym, code in SYMBOLS.items() if sym in raw_text}
            if cur not in CURRENCIES:
                add("Currency", "currency", "warn", f"'{cur}' is not a recognised currency code.", "Use an ISO code such as INR or USD.")
            elif found and cur not in found:
                add("Currency", "currency", "warn", f"Document shows {', '.join(sorted(found))} symbols but currency is {cur}.",
                    "Confirm the currency on the original document.")
            else:
                add("Currency", "currency", "pass", f"Currency {cur} is consistent.")

        flags = []
        if tot is not None and tot < 0:
            flags.append("negative grand total")
        if any(i["amount"] < 0 for i in items):
            flags.append("negative line amount")
        if tot and tot >= 10000 and tot % 1000 == 0:
            flags.append("suspiciously round total")
        if doc_type == "invoice" and sub and not tax:
            flags.append("no tax charged on a taxable amount")
        status = "fail" if any("negative" in f for f in flags) else "warn" if flags else "pass"
        add("Suspicious values", "grand_total", status, ("Flags: " + "; ".join(flags) + ".") if flags else "No anomalies detected.",
            "Review manually for possible errors or fraud." if flags else "")
    return out


def score_document(doc_type: str, fields: dict, confs: dict, results: list[dict]) -> dict:
    """Combine completeness, validation pass rate, confidence and risk into a 0-100 score."""
    tpl = get_templates().get(doc_type, {}).get("fields", [])
    required = [f["name"] for f in tpl if f["required"]]
    completeness = 100 * (1 - sum(1 for n in required if not sv(fields.get(n))) / len(required)) if required else 100.0
    p = sum(r["status"] == "pass" for r in results)
    w = sum(r["status"] == "warn" for r in results)
    fails = sum(r["status"] == "fail" for r in results)
    pass_rate = 100 * (p + 0.5 * w) / len(results) if results else 100.0
    vals = [float(confs.get(k) or 0) for k, v in fields.items() if sv(v)]
    confidence = mean(vals) if vals else 0.0
    dup = any(r["rule"] == "Duplicate check" and r["status"] == "fail" for r in results)
    risk = min(100.0, 45 * dup + 12 * (fails - dup) + 4 * w)
    score = round(0.30 * completeness + 0.30 * pass_rate + 0.25 * confidence + 0.15 * (100 - risk), 1)
    status = "Auto-Approved" if score >= 90 and fails == 0 else "Needs Review" if score >= 70 else "Rejected"
    return {"score": score, "status": status, "risk": round(risk, 1), "confidence": round(confidence, 1),
            "completeness": round(completeness, 1), "pass_rate": round(pass_rate, 1)}


# =============================================================================
# Persistence helpers (documents + children)
# =============================================================================
def _write_children(doc_id: int, fields: dict, confs: dict, items: list[dict], results: list[dict]) -> None:
    conn = get_conn()
    for tbl in ("extracted_fields", "line_items", "validation_results"):
        conn.execute(f"DELETE FROM {tbl} WHERE doc_id=?", (doc_id,))
    conn.executemany("INSERT INTO extracted_fields(doc_id,field,value,confidence) VALUES(?,?,?,?)",
                     [(doc_id, k, sv(v), float(confs.get(k) or 0)) for k, v in fields.items()])
    conn.executemany("INSERT INTO line_items(doc_id,description,quantity,unit_price,amount) VALUES(?,?,?,?,?)",
                     [(doc_id, i["description"], i["quantity"], i["unit_price"], i["amount"]) for i in items])
    conn.executemany("INSERT INTO validation_results(doc_id,rule,field,status,message,fix) VALUES(?,?,?,?,?,?)",
                     [(doc_id, r["rule"], r["field"], r["status"], r["message"], r["fix"]) for r in results])
    conn.commit()


def store_document(ext: dict, filename: str, mime: str, blob: bytes | None, raw_text: str, secs: float,
                   batch_id: str = "", created_at: str | None = None) -> int:
    """Validate + score an extraction result and save everything to SQLite."""
    fields = {k: sv(v.get("value")) for k, v in ext["fields"].items()}
    confs = {k: float(v.get("confidence") or 0) for k, v in ext["fields"].items()}
    items = clean_items(ext.get("line_items"))
    results = validate(ext["doc_type"], fields, items, raw_text=raw_text)
    sc = score_document(ext["doc_type"], fields, confs, results)
    doc_id = ex("""INSERT INTO documents(filename,mime,doc_type,status,score,confidence,risk,mode,summary,anomalies,
                   raw_text,file_blob,proc_seconds,batch_id,reviewed,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)""",
                (filename, mime, ext["doc_type"], sc["status"], sc["score"], sc["confidence"], sc["risk"],
                 ext.get("mode", "Offline"), ext.get("summary", ""), json.dumps(ext.get("anomalies", [])),
                 raw_text, blob, round(secs, 2), batch_id, created_at or now_iso()))
    _write_children(doc_id, fields, confs, items, results)
    audit("DOCUMENT_PROCESSED", doc_id, f"{filename} -> {sc['status']} ({sc['score']}/100)", created_at)
    return doc_id


def revalidate_document(doc_id: int, fields: dict | None = None, items: list[dict] | None = None,
                        note: str = "Re-validated") -> dict:
    """Re-run validation/scoring for a stored document, optionally with edited values."""
    d = q("SELECT doc_type, raw_text FROM documents WHERE id=?", (doc_id,)).iloc[0]
    old = q("SELECT field,value,confidence FROM extracted_fields WHERE doc_id=?", (doc_id,))
    old_vals = {r["field"]: sv(r["value"]) for r in old.to_dict("records")}
    confs = {r["field"]: float(r["confidence"] or 0) for r in old.to_dict("records")}
    if fields is None:
        fields = old_vals
    else:
        fields = {k: sv(v) for k, v in fields.items()}
        for k, v in fields.items():  # human-edited values are fully trusted
            if v != old_vals.get(k, ""):
                confs[k] = 100.0
    if items is None:
        items = clean_items(q("SELECT description,quantity,unit_price,amount FROM line_items WHERE doc_id=?", (doc_id,)))
    results = validate(d["doc_type"], fields, items, exclude_id=doc_id, raw_text=sv(d["raw_text"]))
    sc = score_document(d["doc_type"], fields, confs, results)
    _write_children(doc_id, fields, confs, items, results)
    ex("UPDATE documents SET score=?,confidence=?,risk=?,status=CASE WHEN reviewed=1 THEN status ELSE ? END WHERE id=?",
       (sc["score"], sc["confidence"], sc["risk"], sc["status"], doc_id))
    audit("DOCUMENT_REVALIDATED", doc_id, f"{note} -> {sc['score']}/100")
    return sc


def load_document(doc_id: int) -> dict | None:
    """Load a document with its fields, line items and validation results."""
    d = q("SELECT * FROM documents WHERE id=?", (doc_id,))
    if d.empty:
        return None
    order = "CASE status WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END"
    return {
        "doc": d.iloc[0].to_dict(),
        "fields": q("SELECT field,value,confidence FROM extracted_fields WHERE doc_id=? ORDER BY id", (doc_id,)),
        "items": q("SELECT description,quantity,unit_price,amount FROM line_items WHERE doc_id=? ORDER BY id", (doc_id,)),
        "results": q(f"SELECT rule,field,status,message,fix FROM validation_results WHERE doc_id=? ORDER BY {order}", (doc_id,)),
    }


# =============================================================================
# 6. EXTRACTION (Gemini AI + offline regex fallback)
# =============================================================================
class ExtractionError(Exception):
    """Raised for problems the user can fix (bad file, unreadable document...)."""


def get_api_key() -> str | None:
    """Gemini key from the sidebar, env var, or st.secrets - never hard-coded."""
    key = st.session_state.get("api_key_input") or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key:
        try:
            key = st.secrets.get("GEMINI_API_KEY")
        except Exception:  # no secrets file present
            key = None
    return key or None


@st.cache_resource(show_spinner=False)
def _make_client(key: str):
    from google import genai
    return genai.Client(api_key=key)


def gemini_call(contents: list, want_json: bool = True, retries: int = 3) -> str:
    """Call Gemini with retry + exponential back-off for rate limits (free tier)."""
    key = get_api_key()
    if not key:
        raise RuntimeError("No Gemini API key configured.")
    from google.genai import types
    client = _make_client(key)
    kwargs = {"temperature": 0.1}
    if want_json:
        kwargs["response_mime_type"] = "application/json"
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = client.models.generate_content(model=MODEL_NAME, contents=contents,
                                                  config=types.GenerateContentConfig(**kwargs))
            if not resp.text:
                raise ValueError("Empty response from Gemini.")
            return resp.text
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e).lower()
            if any(s in msg for s in ("429", "quota", "resource_exhausted", "503", "overloaded", "unavailable")):
                time.sleep(3 * (2 ** attempt))
                continue
            raise
    raise last if last else RuntimeError("Gemini request failed.")


def friendly_error(e: Exception) -> str:
    """Convert exceptions into short, user-friendly reasons (never raw tracebacks)."""
    m = str(e).lower()
    if isinstance(e, ImportError):
        return "The google-genai package is not installed."
    if any(s in m for s in ("429", "quota", "resource_exhausted")):
        return "Gemini rate limit reached."
    if any(s in m for s in ("api key", "api_key", "401", "403", "permission", "invalid")):
        return "Gemini rejected the API key (or no key is set)."
    if isinstance(e, ValueError):
        return "The AI returned an unreadable answer."
    if "no gemini api key" in m:
        return "No Gemini API key configured."
    return "The Gemini request failed."


def parse_json(text: str) -> dict:
    """Parse model output as JSON, tolerating markdown fences and stray text."""
    t = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            return json.loads(m.group(0))
        raise


# ---- file handling -----------------------------------------------------------
def read_text(blob: bytes, ext: str) -> str:
    """Best-effort text layer for TXT and text-based PDFs."""
    try:
        if ext == "txt":
            return blob.decode("utf-8", errors="replace")
        if ext == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(blob))
            return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:  # noqa: BLE001 - corrupted file; caller handles empty text
        return ""
    return ""


def check_file(blob: bytes, filename: str) -> str:
    """Validate a file before processing; returns its extension or raises ExtractionError."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXT:
        raise ExtractionError(f"'{filename}': unsupported type. Upload PDF, PNG, JPG or TXT files.")
    if not blob:
        raise ExtractionError(f"'{filename}' is empty.")
    if len(blob) > MAX_MB * 1024 * 1024:
        raise ExtractionError(f"'{filename}' is larger than {MAX_MB} MB. Compress or split the file.")
    if ext in ("png", "jpg", "jpeg"):
        try:
            from PIL import Image, ImageFilter, ImageStat
            img = Image.open(io.BytesIO(blob))
            img.load()
            if min(img.size) < 100:
                raise ExtractionError(f"'{filename}' is too small to read. Use an image of at least 100×100 px.")
            gray = img.convert("L")
            if ImageStat.Stat(gray).stddev[0] < 3:
                raise ExtractionError(f"'{filename}' looks blank. Check the scan and upload again.")
            if ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).var[0] < 4:
                st.warning(f"'{filename}' looks blurry - extraction confidence may be low.")
        except ExtractionError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ExtractionError(f"'{filename}' is corrupted or not a valid image.") from e
    if ext == "pdf" and not read_text(blob, "pdf").strip():
        try:  # scanned PDFs have no text layer but are still valid for Gemini
            from pypdf import PdfReader
            PdfReader(io.BytesIO(blob))
        except Exception as e:  # noqa: BLE001
            raise ExtractionError(f"'{filename}' is a corrupted PDF.") from e
    if ext == "txt" and not blob.decode("utf-8", errors="replace").strip():
        raise ExtractionError(f"'{filename}' contains no text.")
    return ext


# ---- Gemini extraction ---------------------------------------------------------
def build_prompt(template_key: str, templates: dict, language: str) -> str:
    """Prompt asking Gemini for strict JSON that follows the chosen template(s)."""
    def schema(k: str, tp: dict) -> str:
        return f'- "{k}" ({tp["name"]}): ' + ", ".join(f'{f["name"]} [{f["type"]}]' for f in tp["fields"])

    if template_key == "auto":
        pick = "Choose the best doc_type from the list below and fill only that type's fields."
        spec = "\n".join(schema(k, tp) for k, tp in templates.items())
    else:
        pick = f'doc_type MUST be "{template_key}".'
        spec = schema(template_key, templates[template_key])
    return f"""You are a document-intelligence engine. Analyse the attached document (it may be in English, Tamil or Hindi).
Return ONLY valid JSON (no markdown, no commentary) shaped exactly like:
{{"doc_type": "<key>", "fields": {{"<field_name>": {{"value": "<string or null>", "confidence": <0-100>}}}},
 "line_items": [{{"description": "", "quantity": 0, "unit_price": 0, "amount": 0}}],
 "summary": "<2-3 plain sentences in {language}>", "anomalies": ["<anything suspicious or inconsistent>"]}}
{pick}
Available document types and fields:
{spec}
Rules: dates as YYYY-MM-DD; numbers as plain decimals (no currency symbols or thousands separators);
currency as an ISO code (INR, USD...); signature_present must be "yes" or "no"; if a field is absent use null and
confidence 0; NEVER invent values; confidence reflects how certain you are that the value is read correctly.
line_items is [] when the document has no item table."""


def normalize_extraction(raw: dict, template_key: str, templates: dict) -> dict:
    """Coerce model JSON into our internal structure (robust to missing/odd keys)."""
    if not isinstance(raw, dict):
        raise ValueError("Model output is not a JSON object.")
    dt = template_key if template_key != "auto" else sv(raw.get("doc_type"))
    if dt not in templates:
        dt = "invoice"
    rf = raw.get("fields") or {}
    fields = {}
    for f in templates[dt]["fields"]:
        item = rf.get(f["name"])
        if isinstance(item, dict):
            v, c = item.get("value"), item.get("confidence")
        else:
            v, c = item, 80
        v = clean_value(v, f["type"], f["name"])
        try:
            conf = max(0.0, min(100.0, float(c)))
        except (TypeError, ValueError):
            conf = 70.0
        fields[f["name"]] = {"value": v, "confidence": conf if v else 0.0}
    anomalies = raw.get("anomalies") or []
    return {"doc_type": dt, "fields": fields, "line_items": clean_items(raw.get("line_items") or []),
            "summary": sv(raw.get("summary")), "anomalies": [sv(a) for a in anomalies if sv(a)]}


def extract_with_gemini(blob: bytes, mime: str, raw_text: str, template_key: str, language: str, templates: dict) -> dict:
    """Send the document (text, image or PDF) to Gemini and parse the JSON reply."""
    from google.genai import types
    prompt = build_prompt(template_key, templates, language)
    if mime == "text/plain":
        contents = [prompt + "\n\nDOCUMENT TEXT:\n" + raw_text[:60000]]
    else:
        contents = [types.Part.from_bytes(data=blob, mime_type=mime), prompt]
    result = normalize_extraction(parse_json(gemini_call(contents)), template_key, templates)
    result["mode"] = "Gemini AI"
    return result


# ---- Offline (regex / rule-based) extraction --------------------------------------
ALIASES = {
    "invoice_number": [r"invoice\s*(?:no\.?|number|#)"], "invoice_date": [r"invoice\s*date", r"date"],
    "due_date": [r"due\s*date", r"payment\s*due"], "vendor_name": [r"vendor(?:\s*name)?", r"supplier", r"seller", r"from"],
    "buyer_name": [r"bill(?:ed)?\s*to", r"buyer", r"customer"], "billing_address": [r"billing\s*address", r"address"],
    "po_number": [r"po\s*(?:no\.?|number|#)", r"purchase\s*order(?:\s*(?:no\.?|number))?"],
    "subtotal": [r"sub\s*-?\s*total"], "tax": [r"(?:total\s*)?(?:tax|gst|vat|igst|cgst)"], "discount": [r"discount"],
    "grand_total": [r"grand\s*total", r"total\s*amount", r"amount\s*due", r"total\s*payable", r"total"],
    "currency": [r"currency"], "payment_terms": [r"payment\s*terms", r"terms"],
    "receipt_number": [r"receipt\s*(?:no\.?|number|#)"], "receipt_date": [r"receipt\s*date", r"date"],
    "merchant_name": [r"merchant", r"store", r"vendor"], "payment_method": [r"payment\s*(?:method|mode)"],
    "po_date": [r"po\s*date", r"order\s*date", r"date"], "delivery_date": [r"delivery\s*date", r"deliver\s*by"],
    "applicant_name": [r"(?:applicant|full)\s*name", r"name"], "full_name": [r"full\s*name", r"name"],
    "dob": [r"date\s*of\s*birth", r"dob"], "address": [r"(?:residential\s*|permanent\s*)?address"],
    "pin_code": [r"pin\s*code", r"zip(?:\s*code)?", r"postal\s*code"],
    "id_number": [r"(?:aadhaar|aadhar|pan|passport|voter\s*id|id)\s*(?:no\.?|number|#)?"],
    "id_type": [r"id\s*type"], "signature_present": [r"signature"],
    "date_signed": [r"date\s*signed", r"signed\s*on"], "parties": [r"parties", r"between"],
    "effective_date": [r"effective\s*date"], "end_date": [r"end\s*date", r"expiry\s*date"],
    "contract_value": [r"contract\s*value", r"total\s*value"], "reference_number": [r"reference(?:\s*(?:no\.?|number))?"],
    "account_holder": [r"account\s*holder", r"customer\s*name"], "account_number": [r"account\s*(?:no\.?|number)"],
    "bank_name": [r"bank(?:\s*name)?"], "statement_period": [r"statement\s*period", r"period"],
    "opening_balance": [r"opening\s*balance"], "closing_balance": [r"closing\s*balance"],
}
GSTIN_SEARCH = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
EMAIL_SEARCH = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
PHONE_SEARCH = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s-]?)?\d{5}[\s-]?\d{5}(?!\d)")
DATE_SEARCH = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{1,2}[ \-][A-Za-z]{3,9}[ \-]\d{4}|[A-Za-z]{3,9} \d{1,2},? ?\d{4}")
ITEM_RE = re.compile(r"^\s*(.+?)\s+(\d+(?:\.\d+)?)\s+(?:[₹$€£]\s*)?([\d,]+\.\d{2})\s+(?:[₹$€£]\s*)?([\d,]+\.\d{2})\s*$", re.M)


def aliases(name: str) -> list[str]:
    return ALIASES.get(name) or [name.replace("_", r"[\s_]*")]


def find_text(labels: list[str], text: str) -> str:
    """Find 'Label: value' at the start of a line (labels are tried in priority order)."""
    for lab in labels:
        m = re.search(rf"(?im)^\s*(?:{lab})\s*[:\-]\s*(.+?)\s*$", text)
        if m:
            return m.group(1).strip()
    return ""


def find_number(labels: list[str], text: str) -> str:
    """Find a labelled amount such as 'Grand Total: ₹ 14,396.00'."""
    cur = r"(?:INR|USD|EUR|GBP|Rs\.?|[₹$€£])?"
    for lab in labels:
        m = re.search(rf"(?im)^\s*(?:{lab})(?:\s*\([^)]*\))?\s*[:\-]?\s*{cur}\s*(-?[\d,]+(?:\.\d+)?)\s*(?:INR|USD|EUR|GBP)?\s*$", text)
        if m:
            return m.group(1)
    return ""


def detect_type(text: str) -> str:
    """Guess the document type from keywords."""
    low = text.lower()
    rules = [("purchase_order", r"purchase order"), ("invoice", r"invoice"), ("receipt", r"receipt"),
             ("bank_statement", r"account statement|bank statement"), ("contract", r"agreement|contract"),
             ("kyc", r"\bkyc\b|know your customer"), ("form", r"application|applicant|date of birth")]
    for key, pat in rules:
        if re.search(pat, low):
            return key
    return "invoice"


def offline_field(f: dict, text: str) -> str:
    """Extract one template field with regex rules."""
    name, typ, labels = f["name"], f["type"], aliases(f["name"])
    if typ == "taxid":
        m = GSTIN_SEARCH.search(text)
        return m.group(0) if m else clean_value(find_text([r"gstin", r"vat(?:\s*(?:no\.?|number|id))?", r"tax\s*id"], text), "taxid")
    if typ == "email":
        m = EMAIL_SEARCH.search(text)
        return m.group(0) if m else ""
    if typ == "phone":
        m = PHONE_SEARCH.search(text)
        return m.group(0).strip() if m else ""
    if typ == "pin":
        m = re.search(r"\b(\d{6}|\d{5})\b", find_text(labels, text))
        return m.group(1) if m else ""
    if typ == "number":
        return clean_value(find_number(labels, text), "number")
    if typ == "date":
        v = find_text(labels, text)
        m = DATE_SEARCH.search(v)
        return clean_value(m.group(0) if m else v, "date")
    if typ == "yesno":
        v = find_text(labels, text)
        return "yes" if v and not re.match(r"(?i)^(none|nil|n/?a|blank|_+|-+)$", v) else "no"
    if name == "currency":
        v = find_text(labels, text)
        if v:
            return clean_value(v, "text", "currency")
        m = re.search(r"\b(INR|USD|EUR|GBP|AED|SGD|AUD|CAD)\b", text)
        if m:
            return m.group(1)
        if re.search(r"\bRs\b\.?", text):
            return "INR"
        return next((code for sym, code in SYMBOLS.items() if sym in text), "")
    v = find_text(labels, text)
    if not v and name in ("vendor_name", "merchant_name"):  # letterhead: first meaningful line
        for line in text.splitlines():
            if line.strip() and not re.search(r"invoice|receipt|order|statement", line, re.I):
                return line.strip()
    return v


def extract_offline(text: str, template_key: str, templates: dict) -> dict:
    """Rule-based extraction used when Gemini is unavailable (text-based files only)."""
    dt = template_key if template_key != "auto" else detect_type(text)
    if dt not in templates:
        dt = "invoice"
    fields = {}
    for f in templates[dt]["fields"]:
        v = offline_field(f, text)
        fields[f["name"]] = {"value": v, "confidence": 65.0 if v else 0.0}
    items = []
    if dt in MONEY_TYPES:
        for m in ITEM_RE.finditer(text):
            items.append({"description": m.group(1).strip(), "quantity": to_num(m.group(2)),
                          "unit_price": to_num(m.group(3)), "amount": to_num(m.group(4))})
    v = {k: x["value"] for k, x in fields.items()}
    who = v.get("vendor_name") or v.get("merchant_name") or v.get("applicant_name") or v.get("full_name") or "an unknown party"
    ref = v.get("invoice_number") or v.get("po_number") or v.get("receipt_number") or ""
    total = f" for {v.get('currency', '')} {v['grand_total']}".replace("  ", " ") if v.get("grand_total") else ""
    summary = f"{templates[dt]['name']} {ref} from {who}{total}. Extracted in offline mode - please verify the values.".replace("  ", " ")
    return {"doc_type": dt, "fields": fields, "line_items": clean_items(items), "summary": summary,
            "anomalies": [], "mode": "Offline"}


def extract_document(blob: bytes, filename: str, template_key: str = "auto", language: str = "English") -> dict:
    """Full pipeline: validate file -> Gemini -> (fallback) offline. Returns extraction bundle."""
    ext = check_file(blob, filename)
    mime = MIME[ext]
    raw_text = read_text(blob, ext)
    templates = get_templates()
    if template_key != "auto" and template_key not in templates:
        template_key = "auto"
    t0, result, ai_error = time.time(), None, None
    if get_api_key():
        try:
            result = extract_with_gemini(blob, mime, raw_text, template_key, language, templates)
        except Exception as e:  # noqa: BLE001 - any AI failure triggers the offline fallback
            ai_error = friendly_error(e)
    else:
        ai_error = "No Gemini API key configured."
    if result is None:
        if not raw_text.strip():
            raise ExtractionError(f"{ai_error} '{filename}' has no readable text layer, so offline mode cannot process it. "
                                  "Add a Gemini API key (free) to read scans and images.")
        result = extract_offline(raw_text, template_key, templates)
    result["ai_error"] = ai_error
    return {"ext": result, "raw_text": raw_text, "mime": mime, "blob": blob, "filename": filename,
            "secs": time.time() - t0}


# =============================================================================
# 7. DEMO DATA GENERATOR
# =============================================================================
DEMO_VENDORS = [("Aster Office Supplies Pvt Ltd", "33AABCA1234F1Z5"), ("BlueWave Logistics", "27AAACB5678K1Z2"),
                ("Chennai Cloud Services", "33AAHCC9012M1ZP"), ("Delta Print Works", "29AAECD3456P1Z8"),
                ("Everest Electricals", "07AAFCE7890R1ZQ"), ("FreshCrate Foods", "36AAGCF2345L1Z3"),
                ("Green Leaf Packaging", "24AAHCG6789N1ZK"), ("Horizon IT Solutions", "33AAJCH0123Q1ZD")]
CATALOG = [("A4 Paper Ream", 250), ("Ink Cartridge", 1800), ("Laptop Stand", 1450), ("USB-C Cable", 320),
           ("Wireless Mouse", 699), ("Cloud Hosting (monthly)", 5200), ("Packaging Boxes (pack of 50)", 940),
           ("Printing Services", 2100), ("LED Panel Light", 860), ("Network Switch 8-port", 3400)]
BUYERS = ["Nova Retail Ltd", "Sundaram Traders", "Kaveri Textiles", "Orbit Analytics"]
CITIES = ["Chennai 600002", "Coimbatore 641001", "Madurai 625001", "Bengaluru 560001"]
# invoice index -> injected error (so the demo shows every validation rule firing)
DEMO_ERRORS = {3: "wrong_total", 7: "bad_tax", 9: "dup", 12: "wrong_total", 14: "missing_due", 17: "typo_vendor",
               19: "dup", 21: "bad_tax", 23: "future_date", 25: "due_before", 27: "wrong_subtotal",
               29: "negative", 30: "dup", 31: "unknown_vendor", 5: "po_mismatch", 15: "po_mismatch"}


def fld(value, conf) -> dict:
    return {"value": sv(value), "confidence": float(conf)}


def render_text(title: str, fields: dict, items: list[dict] | None = None) -> str:
    """Turn a demo record into a readable text document (used for the preview pane)."""
    lines = [title.upper(), ""] + [f"{k.replace('_', ' ').title()}: {v['value']}" for k, v in fields.items() if v["value"]]
    if items:
        lines += ["", "Description   Qty   Unit Price   Amount"]
        lines += [f"{i['description']} {i['quantity']:g} {i['unit_price']:.2f} {i['amount']:.2f}" for i in items]
    return "\n".join(lines)


def make_invoice(rng: random.Random, idx: int, today: date, made: list[dict]) -> tuple[dict, str | None]:
    """Create one realistic invoice, optionally with an intentional error."""
    err = DEMO_ERRORS.get(idx)
    if err == "dup" and made:
        base = copy.deepcopy(rng.choice(made))
        return base, err
    vendor, gstin = rng.choice(DEMO_VENDORS)
    inv_date = today - timedelta(days=rng.randint(3, 70))
    items = []
    for desc, price in rng.sample(CATALOG, rng.randint(1, 4)):
        qty = rng.randint(1, 20)
        items.append({"description": desc, "quantity": qty, "unit_price": float(price), "amount": round(qty * price, 2)})
    sub = round(sum(i["amount"] for i in items), 2)
    tax = round(sub * 0.18, 2)
    disc = round(sub * 0.05, 2) if rng.random() < 0.25 else 0.0
    total = round(sub + tax - disc, 2)
    due = inv_date + timedelta(days=30)
    slug = re.sub(r"[^a-z]", "", vendor.lower())[:12]
    conf = lambda: rng.randint(88, 99)  # noqa: E731
    f = {"invoice_number": fld(f"INV-{today.year}-{1000 + idx}", conf()), "invoice_date": fld(inv_date.isoformat(), conf()),
         "due_date": fld(due.isoformat(), conf()), "vendor_name": fld(vendor, conf()), "vendor_tax_id": fld(gstin, conf()),
         "buyer_name": fld(rng.choice(BUYERS), conf()), "billing_address": fld(f"{rng.randint(1, 90)} Anna Salai, {rng.choice(CITIES)}", conf()),
         "po_number": fld("", 0), "subtotal": fld(f"{sub:.2f}", conf()), "tax": fld(f"{tax:.2f}", conf()),
         "discount": fld(f"{disc:.2f}", conf()), "grand_total": fld(f"{total:.2f}", conf()), "currency": fld("INR", 99),
         "payment_terms": fld("Net 30", conf()), "email": fld(f"accounts@{slug}.in", conf()),
         "phone": fld(f"+91 {rng.randint(70000, 99999)} {rng.randint(10000, 99999)}", conf())}
    if err == "wrong_total":
        f["grand_total"] = fld(f"{total + rng.choice([500, 1200, 350]):.2f}", 72)
    elif err == "wrong_subtotal":
        f["subtotal"] = fld(f"{sub + 900:.2f}", 70)
    elif err == "bad_tax":
        f["vendor_tax_id"] = fld(gstin[:-2], 64)
    elif err == "missing_due":
        f["due_date"] = fld("", 0)
    elif err == "typo_vendor":
        f["vendor_name"] = fld(vendor[:-3], 78)
    elif err == "unknown_vendor":
        f["vendor_name"] = fld("Zenith Trading Co", 81)
    elif err == "future_date":
        f["invoice_date"] = fld((today + timedelta(days=25)).isoformat(), 75)
        f["due_date"] = fld((today + timedelta(days=55)).isoformat(), 75)
    elif err == "due_before":
        f["due_date"] = fld((inv_date - timedelta(days=10)).isoformat(), 68)
    elif err == "negative":
        f["grand_total"] = fld(f"{-total:.2f}", 60)
    return {"doc_type": "invoice", "fields": f, "line_items": items, "vendor": vendor, "total": total}, err


def make_form(rng: random.Random, i: int, today: date) -> dict:
    names = ["Priya Ramesh", "Arjun Kumar", "Meena Sundar", "Karthik Raja"]
    dob = date(rng.randint(1970, 2003), rng.randint(1, 12), rng.randint(1, 28))
    f = {"applicant_name": fld(names[i], 94), "dob": fld(dob.isoformat(), 92), "address": fld(f"{rng.randint(2, 80)} Gandhi Street, {CITIES[i]}", 90),
         "pin_code": fld(CITIES[i].split()[-1], 93), "phone": fld(f"+91 {rng.randint(70000, 99999)} {rng.randint(10000, 99999)}", 91),
         "email": fld(f"{names[i].split()[0].lower()}@example.com", 95), "id_number": fld(f"{rng.randint(1000, 9999)} {rng.randint(1000, 9999)} {rng.randint(1000, 9999)}", 89),
         "signature_present": fld("yes", 90), "date_signed": fld((today - timedelta(days=rng.randint(1, 20))).isoformat(), 88)}
    if i == 1:
        f["email"] = fld("arjun.kumar@example", 66)
    if i == 2:
        f["signature_present"] = fld("no", 71)
    if i == 3:
        f["pin_code"] = fld("6410", 60)
    return {"doc_type": "form", "fields": f, "line_items": []}


def make_po(rng: random.Random, i: int, today: date) -> dict:
    vendor, _ = DEMO_VENDORS[i]
    items = [{"description": d, "quantity": (q_ := rng.randint(2, 15)), "unit_price": float(p), "amount": round(q_ * p, 2)}
             for d, p in rng.sample(CATALOG, 2)]
    sub = round(sum(x["amount"] for x in items), 2)
    tax = round(sub * 0.18, 2)
    d0 = today - timedelta(days=rng.randint(20, 60))
    f = {"po_number": fld(f"PO-{today.year}-9{i:02d}", 96), "po_date": fld(d0.isoformat(), 95), "vendor_name": fld(vendor, 96),
         "buyer_name": fld(BUYERS[i % 4], 93), "delivery_date": fld((d0 + timedelta(days=14)).isoformat(), 92),
         "subtotal": fld(f"{sub:.2f}", 94), "tax": fld(f"{tax:.2f}", 94), "grand_total": fld(f"{sub + tax:.2f}", 95),
         "currency": fld("INR", 99)}
    return {"doc_type": "purchase_order", "fields": f, "line_items": items}


def load_demo_data() -> int:
    """Insert ~40 realistic documents, vendors, POs and review history. Returns docs added."""
    if int(q("SELECT COUNT(*) n FROM documents WHERE batch_id='DEMO'")["n"].iloc[0]) > 0:
        return 0
    rng, today = random.Random(42), date.today()
    conn = get_conn()
    conn.executemany("INSERT OR IGNORE INTO vendors(name,tax_id) VALUES(?,?)", DEMO_VENDORS)
    conn.commit()
    # Purchase orders first, so invoices can be matched against them.
    pos = []
    for i in range(3):
        po = make_po(rng, i, today)
        pos.append(po)
        conn.execute("INSERT OR IGNORE INTO purchase_orders(po_number,vendor,amount) VALUES(?,?,?)",
                     (po["fields"]["po_number"]["value"], po["fields"]["vendor_name"]["value"], float(po["fields"]["grand_total"]["value"])))
    conn.commit()
    made, count = [], 0

    def save(ext: dict, title: str, when: datetime, secs: float) -> int:
        text = render_text(title, ext["fields"], ext["line_items"])
        ext.setdefault("summary", f"{title} processed from demo data.")
        ext["mode"] = "Demo"
        return store_document(ext, f"demo_{title.lower().replace(' ', '_')}_{count + 1}.txt", "text/plain", None, text, secs,
                              "DEMO", when.isoformat(timespec="seconds"))

    for idx in range(32):  # 32 invoices
        ext, err = make_invoice(rng, idx, today, made)
        if err in ("po_mismatch",) and pos:  # link to a PO but with a different amount/vendor
            po = pos[idx % 3]
            ext["fields"]["po_number"] = fld(po["fields"]["po_number"]["value"], 90)
        elif idx % 4 == 0 and err is None:  # a clean invoice that matches a PO exactly
            po = pos[(idx // 4) % 3]
            ext["fields"]["vendor_name"] = po["fields"]["vendor_name"]
            ext["fields"]["po_number"] = po["fields"]["po_number"]
            ext["fields"]["vendor_tax_id"] = fld(dict(DEMO_VENDORS).get(po["fields"]["vendor_name"]["value"], ""), 95)
            ext["fields"]["grand_total"] = po["fields"]["grand_total"]
            ext["fields"]["subtotal"], ext["fields"]["tax"] = po["fields"]["subtotal"], po["fields"]["tax"]
            ext["fields"]["discount"] = fld("0.00", 95)
            ext["line_items"] = copy.deepcopy(po["line_items"])
        if err != "dup":
            made.append(ext)
        when = datetime.now() - timedelta(days=rng.randint(0, 60), hours=rng.randint(0, 20))
        ext["anomalies"] = [f"Injected demo issue: {err}"] if err else []
        save(ext, "Tax Invoice", when, rng.uniform(0.8, 4.5))
        count += 1
    for i in range(4):
        save(make_form(rng, i, today), "Application Form", datetime.now() - timedelta(days=rng.randint(0, 30)), rng.uniform(0.6, 2.5))
        count += 1
    for po in pos:
        save(po, "Purchase Order", datetime.now() - timedelta(days=rng.randint(30, 60)), rng.uniform(0.6, 2.0))
        count += 1

    # Simulated review history for about half of the flagged documents.
    flagged = q("SELECT id, status FROM documents WHERE batch_id='DEMO' AND status IN ('Needs Review','Rejected') ORDER BY id")
    for n, row in enumerate(flagged.to_dict("records")):
        if n % 2 == 0:
            action = "Approved" if row["status"] == "Needs Review" and n % 4 == 0 else "Rejected"
            ex("INSERT INTO review_actions(doc_id,action,comment,created_at) VALUES(?,?,?,?)",
               (row["id"], action, "Checked against original - " + ("values confirmed." if action == "Approved" else "issues not resolved."), now_iso()))
            ex("UPDATE documents SET status=?, reviewed=1 WHERE id=?", (action, row["id"]))
            audit("REVIEW_" + action.upper(), row["id"], "Demo reviewer decision")
    audit("DEMO_DATA_LOADED", None, f"{count} documents generated")
    return count


def sample_documents() -> dict[str, str]:
    """Three built-in documents for testing extraction without uploading anything."""
    fmt = lambda days: (date.today() - timedelta(days=days)).strftime("%d-%m-%Y")  # noqa: E731
    clean = f"""ASTER OFFICE SUPPLIES PVT LTD
TAX INVOICE
Vendor: Aster Office Supplies Pvt Ltd
GSTIN: 33AABCA1234F1Z5
Invoice No: INV-{date.today().year}-2001
Invoice Date: {fmt(12)}
Due Date: {(date.today() + timedelta(days=18)).strftime('%d-%m-%Y')}
Bill To: Nova Retail Ltd
Address: 12 Anna Salai, Chennai 600002
Email: accounts@asteroffice.in
Phone: +91 98765 43210
Payment Terms: Net 30
Currency: INR

Description   Qty   Unit Price   Amount
A4 Paper Ream 20 250.00 5000.00
Ink Cartridge 4 1800.00 7200.00

Subtotal: 12,200.00
Tax (18%): 2,196.00
Grand Total: 14,396.00
"""
    errors = f"""BLUEWAVE LOGISTCS
TAX INVOICE
Vendor: BlueWave Logistcs
GSTIN: 27AAACB5678K1
Invoice No: INV-{date.today().year}-2002
Invoice Date: {fmt(20)}
Due Date: {fmt(30)}
Bill To: Sundaram Traders
Address: 44 Cross Cut Road, Coimbatore 641001
Email: billing@bluewave
Phone: +91 91234 56789
PO Number: PO-{date.today().year}-900
Currency: INR

Description   Qty   Unit Price   Amount
Wireless Mouse 10 699.00 6990.00
USB-C Cable 25 320.00 8000.00

Subtotal: 14,990.00
Tax (18%): 2,698.20
Grand Total: 18,500.00
"""
    form = f"""APPLICATION FORM
Applicant Name: Priya Ramesh
Date of Birth: 14-03-1994
Address: 22 Gandhi Street, Coimbatore
PIN Code: 641001
Phone: +91 98450 12345
Email: priya.ramesh@example.com
Aadhaar No: 4821 5567 9034
Signature: Priya R.
Date Signed: {fmt(3)}
"""
    return {"Clean invoice": clean, "Invoice with errors": errors, "Application form": form}


# =============================================================================
# 8. UI COMPONENTS
# =============================================================================
STATUS_CLASS = {"Auto-Approved": "ok", "Approved": "ok", "Needs Review": "warn", "Rejected": "fail",
                "pass": "ok", "warn": "warn", "fail": "fail"}
STATUS_COLORS = {"Auto-Approved": "#22c55e", "Approved": "#16a34a", "Needs Review": "#f59e0b", "Rejected": "#ef4444"}


def _stretch(fn, *args, **kwargs):
    """Call a Streamlit widget full-width, compatible with old and new Streamlit versions."""
    try:
        return fn(*args, width="stretch", **kwargs)
    except Exception:  # older Streamlit: use_container_width
        return fn(*args, use_container_width=True, **kwargs)


def show_df(df: pd.DataFrame, **kw) -> None:
    _stretch(st.dataframe, df, hide_index=True, **kw)


def show_chart(fig) -> None:
    _stretch(st.plotly_chart, fig)


def editor(df: pd.DataFrame, **kw) -> pd.DataFrame:
    return _stretch(st.data_editor, df, hide_index=True, **kw)


def flash(msg: str) -> None:
    """Show a message after the next rerun."""
    st.session_state["flash"] = msg


def hero(title: str, subtitle: str) -> None:
    st.markdown(f'<div class="hero"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></div>', unsafe_allow_html=True)


def kpi_row(items: list[tuple[str, str, object]]) -> None:
    """Render KPI cards: items are (icon, label, value)."""
    for col, (icon, label, value) in zip(st.columns(len(items)), items):
        col.markdown(f'<div class="kpi"><div class="i">{icon}</div><div class="v">{value}</div><div class="l">{label}</div></div>',
                     unsafe_allow_html=True)


def badge(label: str) -> str:
    return f'<span class="badge {STATUS_CLASS.get(label, STATUS_CLASS.get(label.lower(), "warn"))}">{html.escape(label)}</span>'


def render_results(results: list[dict] | pd.DataFrame) -> None:
    """Show validation results as coloured cards, with a suggested fix for every problem."""
    rows = results.to_dict("records") if isinstance(results, pd.DataFrame) else results
    if not rows:
        st.info("No validation results yet.")
        return
    order = {"fail": 0, "warn": 1, "pass": 2}
    parts = []
    for r in sorted(rows, key=lambda r: order.get(r["status"], 3)):
        fix = f'<div class="fix">💡 {html.escape(sv(r.get("fix")))}</div>' if sv(r.get("fix")) else ""
        parts.append(f'<div class="vrow {STATUS_CLASS[r["status"]]}">{badge(r["status"])} <b>{html.escape(r["rule"])}</b>'
                     f' · <code>{html.escape(sv(r["field"]))}</code><br>{html.escape(r["message"])}{fix}</div>')
    st.markdown("".join(parts), unsafe_allow_html=True)


def gauge(score: float, height: int = 210) -> go.Figure:
    color = "#22c55e" if score >= 90 else "#f59e0b" if score >= 70 else "#ef4444"
    fig = go.Figure(go.Indicator(mode="gauge+number", value=score, number={"suffix": "/100"},
                                 gauge={"axis": {"range": [0, 100]}, "bar": {"color": color},
                                        "steps": [{"range": [0, 70], "color": "rgba(239,68,68,.15)"},
                                                  {"range": [70, 90], "color": "rgba(245,158,11,.15)"},
                                                  {"range": [90, 100], "color": "rgba(34,197,94,.15)"}]}))
    fig.update_layout(height=height, margin=dict(l=25, r=25, t=30, b=5), paper_bgcolor="rgba(0,0,0,0)")
    return fig


def preview(blob, mime: str, raw_text: str, key: str) -> None:
    """Show the original document next to the extracted data."""
    has_blob = isinstance(blob, (bytes, bytearray))
    if has_blob and mime.startswith("image/"):
        st.image(bytes(blob), caption="Original document")
    elif has_blob and mime == "application/pdf":
        b64 = base64.b64encode(bytes(blob)).decode()
        st.markdown(f'<iframe src="data:application/pdf;base64,{b64}" width="100%" height="560" '
                    'style="border:1px solid rgba(127,127,127,.3);border-radius:12px"></iframe>', unsafe_allow_html=True)
        with st.expander("Text layer of the PDF"):
            st.text(raw_text[:5000] or "(no text layer - scanned document)")
    else:
        st.text_area("Original document text", raw_text or "(no preview available)", height=460, disabled=True, key=key)


def fields_editor_df(fields: dict) -> pd.DataFrame:
    return pd.DataFrame([{"field": k, "value": sv(v["value"]), "confidence": float(v["confidence"])} for k, v in fields.items()])


FIELD_CFG = {"field": st.column_config.TextColumn("Field"), "value": st.column_config.TextColumn("Value (editable)"),
             "confidence": st.column_config.ProgressColumn("Confidence", min_value=0, max_value=100, format="%d")}
ITEM_CFG = {"description": st.column_config.TextColumn("Description"), "quantity": st.column_config.NumberColumn("Qty"),
            "unit_price": st.column_config.NumberColumn("Unit price"), "amount": st.column_config.NumberColumn("Amount")}


def items_df(items: list[dict]) -> pd.DataFrame:
    if items:
        return pd.DataFrame(items)[["description", "quantity", "unit_price", "amount"]]
    return pd.DataFrame({"description": pd.Series(dtype=str), "quantity": pd.Series(dtype=float),
                         "unit_price": pd.Series(dtype=float), "amount": pd.Series(dtype=float)})


def do_load_demo() -> None:
    with st.spinner("Generating demo data..."):
        n = load_demo_data()
    flash(f"Loaded {n} demo documents plus vendors, purchase orders and review history." if n else "Demo data is already loaded.")
    st.rerun()


# =============================================================================
# PAGES
# =============================================================================
def page_dashboard() -> None:
    hero(f"🧾 {APP_NAME}", t("tagline"))
    df = q("SELECT id,filename,doc_type,status,score,confidence,mode,reviewed,created_at FROM documents ORDER BY id DESC")
    if df.empty:
        st.info("No documents yet. Upload a document, or load the demo data to explore every feature.")
        if st.button("🧪 Load demo data", type="primary", key="dash_demo"):
            do_load_demo()
        return
    total = len(df)
    auto = int((df.status == "Auto-Approved").sum())
    waiting = int(((df.reviewed == 0) & df.status.isin(["Needs Review", "Rejected"])).sum())
    rejected = int((df.status == "Rejected").sum())
    spend = q("""SELECT SUM(CAST(t.value AS REAL)) s FROM documents d JOIN extracted_fields t
                 ON t.doc_id=d.id AND t.field='grand_total' WHERE d.doc_type='invoice' AND d.status IN ('Auto-Approved','Approved')""")["s"].iloc[0]
    kpi_row([("📄", "Documents processed", total), ("🤖", "Auto-approved", f"{auto / total:.0%}"),
             ("🧑‍⚖️", "Awaiting review", waiting), ("⛔", "Rejected", rejected),
             ("🎯", "Avg. confidence", f"{df.confidence.mean():.0f}%"), ("💰", "Approved invoice value", f"₹{(spend or 0):,.0f}")])
    st.write("")
    c1, c2 = st.columns([3, 2])
    df["day"] = pd.to_datetime(df.created_at).dt.date
    per_day = df.groupby("day").size().reset_index(name="documents")
    fig = px.bar(per_day, x="day", y="documents", title="Documents processed per day", color_discrete_sequence=["#6d5dfc"])
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=45, b=10), xaxis_title=None)
    with c1:
        show_chart(fig)
    fig2 = px.pie(df, names="status", hole=0.55, title="Decision mix", color="status", color_discrete_map=STATUS_COLORS)
    fig2.update_layout(height=320, margin=dict(l=10, r=10, t=45, b=10))
    with c2:
        show_chart(fig2)
    st.subheader("Recent documents")
    show_df(df.drop(columns=["day", "reviewed"]).head(8))


def page_upload() -> None:
    hero(t("upload"), "Upload a document. AI reads it, the rules check it, you approve it.")
    st.caption("🔐 Privacy: with a Gemini key, uploaded documents are sent to Google's Gemini API for processing. "
               "Do not upload documents you are not allowed to share. Masking hides sensitive values in tables and exports.")
    templates = get_templates()
    samples = sample_documents()
    c1, c2, c3 = st.columns([2, 1, 1])
    up = c1.file_uploader("Upload a document (PDF, PNG, JPG or TXT, max 10 MB)", type=ALLOWED_EXT, key="single_up")
    tpl_key = c2.selectbox("Document type", ["auto"] + list(templates), key="tpl_sel",
                           format_func=lambda k: "🔍 Auto-detect" if k == "auto" else templates[k]["name"])
    sample = c3.selectbox("…or try a built-in sample", ["-"] + list(samples), key="sample_sel")
    if st.button("⚡ Extract data", type="primary", key="extract_btn"):
        blob, name = None, ""
        if up is not None:
            blob, name = up.getvalue(), up.name
        elif sample != "-":
            blob, name = samples[sample].encode("utf-8"), sample.lower().replace(" ", "_") + ".txt"
        else:
            st.warning("Choose a file or a built-in sample first.")
        if blob is not None:
            with st.spinner("Reading and extracting..."):
                try:
                    res = extract_document(blob, name, tpl_key, st.session_state.get("lang", "English"))
                    res["uid"] = uuid.uuid4().hex[:8]
                    st.session_state["pending"] = res
                except ExtractionError as e:
                    st.session_state.pop("pending", None)
                    st.error(str(e))
                except Exception:  # noqa: BLE001 - never show raw tracebacks
                    st.session_state.pop("pending", None)
                    st.error("Something went wrong while reading this document. Try a different file.")
    if st.session_state.get("pending"):
        render_pending(st.session_state["pending"])


def render_pending(p: dict) -> None:
    """Side-by-side review of a fresh extraction with live validation and a Save button."""
    ext, uid, templates = p["ext"], p["uid"], get_templates()
    if ext["mode"] == "Offline":
        st.warning("AI service unavailable. Using offline extraction mode."
                   + (f" Reason: {ext['ai_error']}" if ext.get("ai_error") else ""))
    else:
        st.success(f"Extracted with {MODEL_NAME} in {p['secs']:.1f}s")
    st.markdown(f"**Document type:** {templates[ext['doc_type']]['name']} &nbsp;·&nbsp; **File:** {html.escape(p['filename'])}",
                unsafe_allow_html=True)
    left, right = st.columns([1, 1.1])
    with left:
        preview(p["blob"], p["mime"], p["raw_text"], key=f"pv_{uid}")
    with right:
        st.markdown("**Extracted fields** - click any value to correct it")
        edited = editor(fields_editor_df(ext["fields"]), key=f"fe_{uid}", disabled=["field", "confidence"], column_config=FIELD_CFG)
    if ext["doc_type"] in MONEY_TYPES or ext["line_items"]:
        st.markdown("**Line items**")
        items = clean_items(editor(items_df(ext["line_items"]), key=f"ie_{uid}", num_rows="dynamic", column_config=ITEM_CFG))
    else:
        items = []
    fields = {r["field"]: sv(r["value"]) for r in edited.to_dict("records")}
    confs = {k: (100.0 if fields[k] != ext["fields"][k]["value"] else ext["fields"][k]["confidence"]) for k in fields}
    results = validate(ext["doc_type"], fields, items, raw_text=p["raw_text"])
    sc = score_document(ext["doc_type"], fields, confs, results)
    st.divider()
    g, m = st.columns([1, 2])
    with g:
        show_chart(gauge(sc["score"]))
    with m:
        st.markdown(f"### Document Confidence: {sc['score']:.0f}/100 &nbsp; {badge(sc['status'])}", unsafe_allow_html=True)
        kpi_row([("🧩", "Completeness", f"{sc['completeness']:.0f}%"), ("✅", "Rules passed", f"{sc['pass_rate']:.0f}%"),
                 ("🎯", "Confidence", f"{sc['confidence']:.0f}%"), ("⚠️", "Risk", f"{sc['risk']:.0f}")])
    if ext.get("summary") or ext.get("anomalies"):
        with st.expander("🧠 AI summary & anomalies", expanded=True):
            st.write(ext.get("summary") or "-")
            for a in ext.get("anomalies", []):
                st.markdown(f"- ⚠️ {a}")
    st.markdown("**Validation results** (updates as you edit)")
    render_results(results)
    if st.button("💾 Save document", type="primary", key=f"save_{uid}"):
        final = {**ext, "fields": {k: {"value": fields[k], "confidence": confs[k]} for k in fields}, "line_items": items}
        doc_id = store_document(final, p["filename"], p["mime"], p["blob"], p["raw_text"], p["secs"])
        st.session_state.pop("pending", None)
        flash(f"Saved as document #{doc_id} - {sc['status']} ({sc['score']:.0f}/100).")
        st.rerun()


def page_validation() -> None:
    hero(t("validation"), "Every rule, every document - each failure comes with a suggested fix.")
    vr = q("""SELECT v.rule,v.field,v.status,v.message,v.fix,d.id AS doc_id,d.filename
              FROM validation_results v JOIN documents d ON d.id=v.doc_id""")
    if vr.empty:
        st.info("No validation results yet. Process a document or load demo data.")
    else:
        n = lambda s: int((vr.status == s).sum())  # noqa: E731
        kpi_row([("🔎", "Checks run", len(vr)), ("✅", "Passed", n("pass")), ("⚠️", "Warnings", n("warn")), ("❌", "Failed", n("fail"))])
        st.write("")
        by_rule = vr.groupby(["rule", "status"]).size().reset_index(name="count")
        fig = px.bar(by_rule, y="rule", x="count", color="status", orientation="h", title="Results by rule",
                     color_discrete_map={"pass": "#22c55e", "warn": "#f59e0b", "fail": "#ef4444"})
        fig.update_layout(height=430, margin=dict(l=10, r=10, t=45, b=10), yaxis_title=None)
        show_chart(fig)
        pick = st.multiselect("Show issues with status", ["fail", "warn"], default=["fail", "warn"], key="val_filter")
        issues = vr[vr.status.isin(pick)].sort_values(["status", "rule"])
        show_df(issues[["doc_id", "filename", "rule", "field", "status", "message", "fix"]])
        if st.button("🔁 Re-run validation on all documents", key="rerun_all"):
            ids = q("SELECT id FROM documents")["id"].tolist()
            bar = st.progress(0.0, text="Re-validating...")
            for k, i in enumerate(ids, 1):
                revalidate_document(int(i), note="Bulk re-validation")
                bar.progress(k / len(ids))
            flash(f"Re-validated {len(ids)} documents.")
            st.rerun()
    with st.expander("🏢 Vendor master list (used for fuzzy vendor matching)", expanded=vr.empty):
        ed = editor(q("SELECT name, tax_id FROM vendors ORDER BY name"), key="vendor_ed", num_rows="dynamic")
        if st.button("💾 Save vendor list", key="save_vendors"):
            rows = [(sv(r["name"]), sv(r["tax_id"])) for r in ed.to_dict("records") if sv(r["name"])]
            conn = get_conn()
            conn.execute("DELETE FROM vendors")
            conn.executemany("INSERT OR IGNORE INTO vendors(name,tax_id) VALUES(?,?)", rows)
            conn.commit()
            audit("VENDORS_UPDATED", None, f"{len(rows)} vendors")
            flash("Vendor master saved. Use “Re-run validation” to apply it to existing documents.")
            st.rerun()
    with st.expander("📦 Purchase orders (used for PO matching)"):
        ed = editor(q("SELECT po_number, vendor, amount FROM purchase_orders ORDER BY po_number"), key="po_ed", num_rows="dynamic",
                    column_config={"amount": st.column_config.NumberColumn("Amount")})
        if st.button("💾 Save purchase orders", key="save_pos"):
            rows = [(sv(r["po_number"]), sv(r["vendor"]), to_num(r["amount"]) or 0.0) for r in ed.to_dict("records") if sv(r["po_number"])]
            conn = get_conn()
            conn.execute("DELETE FROM purchase_orders")
            conn.executemany("INSERT OR IGNORE INTO purchase_orders(po_number,vendor,amount) VALUES(?,?,?)", rows)
            conn.commit()
            audit("POS_UPDATED", None, f"{len(rows)} purchase orders")
            flash("Purchase orders saved.")
            st.rerun()


def decide(doc_id: int, action: str, comment: str, fields: dict | None) -> None:
    """Record a reviewer decision (with optional edits) and log it."""
    if fields is not None:
        revalidate_document(doc_id, fields, None, note="Edited during review")
    ex("INSERT INTO review_actions(doc_id,action,comment,created_at) VALUES(?,?,?,?)", (doc_id, action, comment, now_iso()))
    ex("UPDATE documents SET status=?, reviewed=1 WHERE id=?", (action, doc_id))
    audit("REVIEW_" + action.upper(), doc_id, comment or "No comment")
    flash(f"Document #{doc_id} {action.lower()}.")
    st.rerun()


def page_review() -> None:
    hero(t("review"), "Human-in-the-loop: the riskiest documents come first.")
    queue = q("""SELECT id,filename,doc_type,status,score,risk FROM documents
                 WHERE reviewed=0 AND status IN ('Needs Review','Rejected') ORDER BY risk DESC, score ASC""")
    if queue.empty:
        st.success("🎉 The review queue is empty. Nothing needs a human right now.")
        return
    kpi_row([("📥", "In queue", len(queue)), ("🔥", "Highest risk", f"{queue.risk.max():.0f}"), ("📊", "Avg. score", f"{queue.score.mean():.0f}")])
    st.write("")
    show_df(queue)
    labels = {int(r["id"]): f"#{int(r['id'])} · {r['filename']} · risk {r['risk']:.0f}" for r in queue.to_dict("records")}
    doc_id = st.selectbox("Open a document", list(labels), format_func=labels.get, key="review_pick")
    data = load_document(doc_id)
    if not data:
        st.error("That document no longer exists.")
        return
    doc = data["doc"]
    left, right = st.columns([1, 1.1])
    with left:
        preview(doc.get("file_blob"), sv(doc["mime"]), sv(doc["raw_text"]), key=f"rv_pv_{doc_id}")
    with right:
        st.markdown(f"### {doc['score']:.0f}/100 &nbsp; {badge(doc['status'])}", unsafe_allow_html=True)
        if sv(doc.get("summary")):
            st.caption(sv(doc["summary"]))
        editable = (not st.session_state.get("mask", True)) or st.checkbox("Reveal sensitive values to edit", key=f"rv_reveal_{doc_id}")
        edited = None
        if editable:
            edited = editor(data["fields"], key=f"rv_f_{doc_id}", disabled=["field", "confidence"], column_config=FIELD_CFG)
        else:
            show_df(mask_df(data["fields"]))
    fields = {r["field"]: sv(r["value"]) for r in edited.to_dict("records")} if edited is not None else None
    with st.expander("Line items"):
        show_df(data["items"]) if not data["items"].empty else st.caption("No line items.")
    st.markdown("**Why this document was flagged**")
    render_results(data["results"])
    comment = st.text_input("Reviewer comment (optional)", key=f"rv_cm_{doc_id}")
    b1, b2, b3 = st.columns(3)
    if b1.button("💾 Save edits & re-validate", key=f"rv_save_{doc_id}", disabled=fields is None):
        revalidate_document(doc_id, fields, None, note="Edited during review")
        flash("Edits saved and the document was re-validated.")
        st.rerun()
    if b2.button("✅ Approve", type="primary", key=f"rv_ok_{doc_id}"):
        decide(doc_id, "Approved", comment, fields)
    if b3.button("⛔ Reject", key=f"rv_no_{doc_id}"):
        decide(doc_id, "Rejected", comment, fields)


def page_explorer() -> None:
    hero(t("explorer"), "Search, filter and inspect every processed document.")
    templates = get_templates()
    df = q("""SELECT d.id, d.filename, d.doc_type, COALESCE(v.value,'') AS vendor, COALESCE(g.value,'') AS total,
                     d.status, d.score, d.mode, d.created_at
              FROM documents d
              LEFT JOIN extracted_fields v ON v.doc_id=d.id AND v.field IN ('vendor_name','merchant_name','applicant_name')
              LEFT JOIN extracted_fields g ON g.doc_id=d.id AND g.field='grand_total'
              GROUP BY d.id ORDER BY d.id DESC""")
    if df.empty:
        st.info("No documents yet. Upload one, or load demo data from the sidebar.")
        return
    c1, c2, c3 = st.columns([1, 1, 1.4])
    types = c1.multiselect("Type", sorted(df.doc_type.unique()), format_func=lambda k: templates.get(k, {"name": k})["name"], key="ex_type")
    stats = c2.multiselect("Status", sorted(df.status.unique()), key="ex_status")
    text = c3.text_input("Search filename or vendor", key="ex_text")
    if types:
        df = df[df.doc_type.isin(types)]
    if stats:
        df = df[df.status.isin(stats)]
    if text:
        df = df[df.filename.str.contains(text, case=False, regex=False) | df.vendor.str.contains(text, case=False, regex=False)]
    st.caption(f"{len(df)} document(s)")
    if df.empty:
        st.warning("No documents match these filters.")
        return
    show_df(df)
    labels = {int(r["id"]): f"#{int(r['id'])} · {r['filename']} · {r['status']}" for r in df.to_dict("records")}
    doc_id = st.selectbox("Inspect a document", list(labels), format_func=labels.get, key="ex_pick")
    data = load_document(doc_id)
    if not data:
        return
    doc = data["doc"]
    st.markdown(f"### {doc['filename']} &nbsp; {badge(doc['status'])} &nbsp; **{doc['score']:.0f}/100**", unsafe_allow_html=True)
    tabs = st.tabs(["Fields", "Line items", "Validation", "AI insights", "Original"])
    with tabs[0]:
        show_df(mask_df(data["fields"]))
    with tabs[1]:
        show_df(data["items"]) if not data["items"].empty else st.caption("No line items.")
    with tabs[2]:
        render_results(data["results"])
    with tabs[3]:
        st.write(sv(doc["summary"]) or "No summary available.")
        for a in json.loads(sv(doc["anomalies"]) or "[]"):
            st.markdown(f"- ⚠️ {a}")
        st.caption(f"Extraction mode: {doc['mode']} · Processing time: {doc['proc_seconds']:.1f}s")
    with tabs[4]:
        preview(doc.get("file_blob"), sv(doc["mime"]), sv(doc["raw_text"]), key=f"ex_pv_{doc_id}")
    export = {"document": {k: doc[k] for k in ("id", "filename", "doc_type", "status", "score", "created_at")},
              "fields": mask_df(data["fields"]).to_dict("records"), "line_items": data["items"].to_dict("records"),
              "validation": data["results"].to_dict("records")}
    d1, d2, _ = st.columns([1, 1, 3])
    d1.download_button("⬇️ Download JSON", json.dumps(export, indent=2, ensure_ascii=False, default=str),
                       file_name=f"document_{doc_id}.json", mime="application/json", key=f"dl_{doc_id}")
    if d2.button("🗑️ Delete", key=f"del_{doc_id}"):
        for tbl in ("extracted_fields", "line_items", "validation_results", "review_actions"):
            ex(f"DELETE FROM {tbl} WHERE doc_id=?", (doc_id,))
        ex("DELETE FROM documents WHERE id=?", (doc_id,))
        audit("DOCUMENT_DELETED", doc_id, sv(doc["filename"]))
        flash(f"Document #{doc_id} deleted.")
        st.rerun()


def page_templates() -> None:
    hero(t("templates"), "Predefined field schemas, plus your own with type, required flag and regex rule.")
    templates = get_templates()
    for key, tp in templates.items():
        with st.expander(f"{'📌' if tp['builtin'] else '🧪'} {tp['name']}  ·  `{key}`  ·  {len(tp['fields'])} fields"):
            show_df(pd.DataFrame(tp["fields"]))
    st.subheader("Create a custom template")
    name = st.text_input("Template name (e.g. Delivery Note)", key="tpl_name")
    start = pd.DataFrame([{"name": "reference_no", "type": "text", "required": True, "regex": r"[A-Z]{2}-\d{4}"},
                          {"name": "date", "type": "date", "required": True, "regex": ""}])
    fields_df = editor(start, key="tpl_fields", num_rows="dynamic", column_config={
        "name": st.column_config.TextColumn("Field name"),
        "type": st.column_config.SelectboxColumn("Type", options=FIELD_TYPES, required=True),
        "required": st.column_config.CheckboxColumn("Required"),
        "regex": st.column_config.TextColumn("Regex rule (optional)")})
    if st.button("💾 Save template", type="primary", key="tpl_save"):
        key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        rows = [F(re.sub(r"\W+", "_", sv(r["name"]).lower()), sv(r["type"]) or "text", bool(r["required"]), sv(r["regex"]))
                for r in fields_df.to_dict("records") if sv(r["name"])]
        bad = []
        for r in rows:
            try:
                re.compile(r["regex"])
            except re.error:
                bad.append(r["name"])
        if not key:
            st.error("Give the template a name.")
        elif key in templates:
            st.error(f"A template with the key '{key}' already exists. Choose another name.")
        elif not rows:
            st.error("Add at least one field.")
        elif bad:
            st.error(f"Invalid regex in: {', '.join(bad)}.")
        else:
            ex("INSERT INTO templates(doc_type,name,fields_json,builtin) VALUES(?,?,?,0)", (key, name.strip(), json.dumps(rows)))
            audit("TEMPLATE_CREATED", None, f"{name} ({len(rows)} fields)")
            flash(f"Template '{name}' saved. Select it on the Upload page.")
            st.rerun()
    custom = [k for k, tp in templates.items() if not tp["builtin"]]
    if custom:
        pick = st.selectbox("Delete a custom template", custom, format_func=lambda k: templates[k]["name"], key="tpl_del_pick")
        if st.button("🗑️ Delete template", key="tpl_del"):
            ex("DELETE FROM templates WHERE doc_type=? AND builtin=0", (pick,))
            audit("TEMPLATE_DELETED", None, pick)
            flash("Template deleted.")
            st.rerun()


def run_batch(jobs: list[tuple[str, bytes]], tpl_key: str, delay: int) -> None:
    """Process many files with a progress bar, rate-limit delay and per-file error capture."""
    batch_id = "B-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    lang, rows = st.session_state.get("lang", "English"), []
    bar = st.progress(0.0, text="Starting...")
    for n, (name, blob) in enumerate(jobs, 1):
        bar.progress((n - 1) / len(jobs), text=f"Processing {name} ({n}/{len(jobs)})")
        try:
            res = extract_document(blob, name, tpl_key, lang)
            did = store_document(res["ext"], name, res["mime"], res["blob"], res["raw_text"], res["secs"], batch_id)
            d = q("SELECT status, score FROM documents WHERE id=?", (did,)).iloc[0]
            rows.append({"file": name, "result": d["status"], "score": d["score"], "mode": res["ext"]["mode"], "doc_id": did, "note": ""})
            if res["ext"]["mode"] == "Gemini AI" and n < len(jobs) and delay:
                time.sleep(delay)  # stay under the free-tier rate limit
        except ExtractionError as e:
            rows.append({"file": name, "result": "Failed", "score": None, "mode": "-", "doc_id": None, "note": str(e)})
        except Exception:  # noqa: BLE001
            rows.append({"file": name, "result": "Failed", "score": None, "mode": "-", "doc_id": None, "note": "Unexpected error while processing."})
    bar.progress(1.0, text="Done")
    st.session_state["batch_rows"] = rows
    audit("BATCH_COMPLETED", None, f"{batch_id}: {len(rows)} files")


def page_batch() -> None:
    hero(t("batch"), "Process many documents at once, with rate-limit protection.")
    templates = get_templates()
    files = st.file_uploader("Upload multiple documents", type=ALLOWED_EXT, accept_multiple_files=True, key="batch_up")
    c1, c2 = st.columns(2)
    tpl_key = c1.selectbox("Document type", ["auto"] + list(templates), key="batch_tpl",
                           format_func=lambda k: "🔍 Auto-detect" if k == "auto" else templates[k]["name"])
    delay = c2.slider("Pause between AI calls (seconds) - protects the free-tier rate limit", 0, 10, 3, key="batch_delay")
    b1, b2 = st.columns(2)
    if b1.button("🚀 Process uploaded files", type="primary", disabled=not files, key="batch_go"):
        run_batch([(f.name, f.getvalue()) for f in files], tpl_key, delay)
    if b2.button("🧪 Or run on the 3 built-in samples", key="batch_samples"):
        run_batch([(k.lower().replace(" ", "_") + ".txt", v.encode("utf-8")) for k, v in sample_documents().items()], tpl_key, delay)
    rows = st.session_state.get("batch_rows")
    if rows:
        df = pd.DataFrame(rows)
        st.subheader("Batch summary")
        kpi_row([("📄", "Processed", int((df.result != "Failed").sum())),
                 ("✅", "Approved", int(df.result.isin(["Auto-Approved", "Approved"]).sum())),
                 ("🧑‍⚖️", "Needs review", int((df.result == "Needs Review").sum())),
                 ("⛔", "Rejected", int((df.result == "Rejected").sum())), ("💥", "Failed", int((df.result == "Failed").sum()))])
        st.write("")
        show_df(df)


def spend_df() -> pd.DataFrame:
    return q("""SELECT v.value AS vendor, CAST(t.value AS REAL) AS amount FROM documents d
                JOIN extracted_fields v ON v.doc_id=d.id AND v.field='vendor_name'
                JOIN extracted_fields t ON t.doc_id=d.id AND t.field='grand_total'
                WHERE d.doc_type='invoice' AND v.value<>''""")


def build_stats() -> dict:
    """Aggregate numbers that feed both the offline insights and the Gemini prompt."""
    docs = q("SELECT status, confidence, risk FROM documents")
    if docs.empty:
        return {}
    spend = spend_df()
    top = spend.groupby("vendor")["amount"].sum().sort_values(ascending=False).head(5).round(0)
    issues = q("""SELECT rule, status, COUNT(*) n FROM validation_results WHERE status<>'pass'
                  GROUP BY rule, status ORDER BY n DESC LIMIT 6""")
    missing = q("SELECT field FROM validation_results WHERE rule='Required fields'")
    counts: dict[str, int] = {}
    for cell in missing["field"]:
        for name in str(cell).split(","):
            counts[name.strip()] = counts.get(name.strip(), 0) + 1
    return {"documents": len(docs), "status_counts": docs.status.value_counts().to_dict(),
            "avg_confidence": round(float(docs.confidence.mean()), 1), "top_vendors_by_spend": top.to_dict(),
            "top_issues": issues.to_dict("records"), "most_missing_fields": dict(sorted(counts.items(), key=lambda x: -x[1])[:5])}


def offline_insights(s: dict) -> list[str]:
    """Rule-based insights used when Gemini is unavailable."""
    out = [f"{s['documents']} documents processed with an average extraction confidence of {s['avg_confidence']}%."]
    review = s["status_counts"].get("Needs Review", 0)
    if review:
        out.append(f"{review} document(s) still need human review - clear the Review Queue starting with the highest risk.")
    if s["top_vendors_by_spend"]:
        v, a = next(iter(s["top_vendors_by_spend"].items()))
        out.append(f"Highest spend: {v} (₹{a:,.0f}). Check that their invoices match POs and agreed rates.")
    for i in s["top_issues"][:3]:
        out.append(f"Frequent {i['status']}: '{i['rule']}' occurred {i['n']} times.")
    if s["most_missing_fields"]:
        out.append("Most often missing fields: " + ", ".join(f"{k} ({v})" for k, v in s["most_missing_fields"].items()) + ".")
    if any(i["rule"] == "Duplicate check" for i in s["top_issues"]):
        out.append("Duplicate invoices were detected - a possible double-payment risk. Block payment until they are cleared.")
    return out


def page_analytics() -> None:
    hero(t("analytics"), "Throughput, quality, vendors and AI-generated recommendations.")
    docs = q("SELECT id, doc_type, status, score, confidence, proc_seconds, created_at FROM documents")
    if docs.empty:
        st.info("No data yet. Process documents or load the demo data to see analytics.")
        return
    templates = get_templates()
    tab1, tab2 = st.tabs(["📈 Charts", "🧠 AI Insights Center"])
    with tab1:
        docs["day"] = pd.to_datetime(docs.created_at).dt.date
        docs["type"] = docs.doc_type.map(lambda k: templates.get(k, {"name": k})["name"])
        layout = dict(height=330, margin=dict(l=10, r=10, t=45, b=10))
        c1, c2 = st.columns(2)
        f1 = px.line(docs.groupby("day").size().reset_index(name="documents"), x="day", y="documents", markers=True,
                     title="Documents processed over time", color_discrete_sequence=["#6d5dfc"])
        f1.update_layout(**layout)
        f2 = px.pie(docs, names="status", hole=0.5, title="Approval vs review vs rejection", color="status", color_discrete_map=STATUS_COLORS)
        f2.update_layout(**layout)
        with c1:
            show_chart(f1)
        with c2:
            show_chart(f2)
        c3, c4 = st.columns(2)
        spend = spend_df().groupby("vendor")["amount"].sum().sort_values().tail(8).reset_index()
        f3 = px.bar(spend, x="amount", y="vendor", orientation="h", title="Top vendors by invoice spend (₹)", color_discrete_sequence=["#0891b2"])
        f3.update_layout(**layout, yaxis_title=None)
        errs = q("SELECT rule, COUNT(*) AS count FROM validation_results WHERE status<>'pass' GROUP BY rule ORDER BY count")
        f4 = px.bar(errs, x="count", y="rule", orientation="h", title="Most common validation errors", color_discrete_sequence=["#ef4444"])
        f4.update_layout(**layout, yaxis_title=None)
        with c3:
            show_chart(f3)
        with c4:
            show_chart(f4)
        c5, c6 = st.columns(2)
        f5 = px.bar(docs.groupby("type")["confidence"].mean().round(1).reset_index(), x="type", y="confidence",
                    title="Average confidence by document type", color_discrete_sequence=["#7c3aed"])
        f5.update_layout(**layout, xaxis_title=None, yaxis_range=[0, 100])
        last = docs.sort_values("id").tail(40)
        f6 = px.bar(last, x="id", y="proc_seconds", title="Processing time per document (last 40, seconds)", color_discrete_sequence=["#f59e0b"])
        f6.update_layout(**layout, xaxis_title="Document ID")
        with c5:
            show_chart(f5)
        with c6:
            show_chart(f6)
    with tab2:
        stats = build_stats()
        st.markdown("Insights cover **vendor spending patterns, anomalies, missing information and next actions**.")
        if st.button("✨ Generate insights", type="primary", key="gen_insights"):
            lang = st.session_state.get("lang", "English")
            prompt = ("You are a finance-operations analyst. From these document-processing statistics (JSON) write 6 short bullet "
                      "insights covering vendor spending patterns, anomalies or fraud indicators, missing information, and "
                      f"recommended next actions. Reply in {lang}. Statistics: {json.dumps(stats, default=str)}")
            with st.spinner("Analysing..."):
                try:
                    st.session_state["insights"] = (gemini_call([prompt], want_json=False), True)
                except Exception:  # noqa: BLE001
                    st.session_state["insights"] = ("\n".join("- " + x for x in offline_insights(stats)), False)
        if st.session_state.get("insights"):
            text, ai = st.session_state["insights"]
            if not ai:
                st.warning("AI service unavailable. Using offline insights mode.")
            st.markdown(text)
        col1, col2 = st.columns(2)
        with col1:
            st.markdown("**Most common missing fields**")
            miss = pd.DataFrame(list(stats.get("most_missing_fields", {}).items()), columns=["field", "times missing"])
            show_df(miss) if not miss.empty else st.caption("Nothing is missing 🎉")
        with col2:
            st.markdown("**Top issues to fix**")
            show_df(pd.DataFrame(stats.get("top_issues", []))) if stats.get("top_issues") else st.caption("No issues found.")


def page_audit() -> None:
    hero(t("audit"), "Every processing step and reviewer decision, with timestamps.")
    log = q("SELECT id, event, doc_id, detail, created_at FROM audit_log ORDER BY id DESC")
    if log.empty:
        st.info("The audit log is empty. Actions appear here as you use the app.")
        return
    reviews = q("""SELECT r.id, r.doc_id, d.filename, r.action, r.comment, r.created_at
                   FROM review_actions r LEFT JOIN documents d ON d.id=r.doc_id ORDER BY r.id DESC""")
    kpi_row([("📜", "Log entries", len(log)), ("🧑‍⚖️", "Review decisions", len(reviews)),
             ("🕒", "Latest event", sv(log.created_at.iloc[0]).replace("T", " "))])
    st.write("")
    tab1, tab2 = st.tabs(["Audit log", "Review actions"])
    with tab1:
        pick = st.multiselect("Filter by event", sorted(log.event.unique()), key="audit_filter")
        show_df(log[log.event.isin(pick)] if pick else log)
    with tab2:
        show_df(reviews) if not reviews.empty else st.caption("No review decisions yet.")


def get_dataset(name: str) -> pd.DataFrame:
    """Build the DataFrame behind each export."""
    if name == "Extracted data":
        docs = q("SELECT id AS doc_id, filename, doc_type, status, score, mode, created_at FROM documents ORDER BY id")
        if docs.empty:
            return docs
        ef = mask_df(q("SELECT doc_id, field, value FROM extracted_fields"))
        wide = ef.pivot_table(index="doc_id", columns="field", values="value", aggfunc="first").reset_index()
        return docs.merge(wide, on="doc_id", how="left")
    if name == "Validation report":
        return q("""SELECT d.id AS doc_id, d.filename, v.rule, v.field, v.status, v.message, v.fix
                    FROM validation_results v JOIN documents d ON d.id=v.doc_id ORDER BY d.id, v.status""")
    if name == "Audit log":
        return q("SELECT id, event, doc_id, detail, created_at FROM audit_log ORDER BY id")
    return q("""SELECT batch_id, COUNT(*) AS documents,
                SUM(status IN ('Auto-Approved','Approved')) AS approved, SUM(status='Needs Review') AS needs_review,
                SUM(status='Rejected') AS rejected, ROUND(AVG(score),1) AS avg_score, MIN(created_at) AS started
                FROM documents WHERE COALESCE(batch_id,'')<>'' GROUP BY batch_id ORDER BY started DESC""")


def to_bytes(df: pd.DataFrame, fmt: str, title: str) -> tuple[bytes, str, str]:
    """Serialise a DataFrame to CSV / JSON / TXT / Excel."""
    if fmt == "CSV":
        return df.to_csv(index=False).encode("utf-8"), "text/csv", "csv"
    if fmt == "JSON":
        return df.to_json(orient="records", indent=2, force_ascii=False).encode("utf-8"), "application/json", "json"
    if fmt == "TXT":
        head = f"{APP_NAME} - {title}\nGenerated: {now_iso()}\n{'=' * 60}\n"
        return (head + df.to_string(index=False)).encode("utf-8"), "text/plain", "txt"
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name=title[:30])
    return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"


def page_reports() -> None:
    hero(t("reports"), "Download extracted data, validation reports, audit logs and batch summaries.")
    c1, c2 = st.columns([2, 1])
    name = c1.selectbox("Report", ["Extracted data", "Validation report", "Audit log", "Batch summaries"], key="rep_name")
    fmt = c2.radio("Format", ["CSV", "JSON", "TXT", "Excel"], horizontal=True, key="rep_fmt")
    df = get_dataset(name)
    if df.empty:
        st.info("This report is empty. Process documents, or load the demo data first.")
        return
    if st.session_state.get("mask", True):
        st.caption("🔒 Sensitive fields are masked in this export (toggle in the sidebar).")
    st.caption(f"{len(df)} rows × {len(df.columns)} columns")
    show_df(df.head(200))
    data, mime, ext = to_bytes(df, fmt, name)
    st.download_button(f"⬇️ Download {name} ({fmt})", data, file_name=f"docusense_{name.lower().replace(' ', '_')}.{ext}",
                       mime=mime, type="primary", key="rep_dl")


# =============================================================================
# SIDEBAR & MAIN
# =============================================================================
def sidebar() -> str:
    with st.sidebar:
        st.markdown(f'<div class="brand">🧾 {APP_NAME}</div><div class="tagline">{t("tagline")}</div>', unsafe_allow_html=True)
        st.selectbox("🌐 Language / மொழி / भाषा", list(I18N), key="lang")
        icons, keys = dict(PAGES), [k for k, _ in PAGES]
        current = st.session_state.get("current_page", "dashboard")
        # The widget key includes the language so labels can change without losing the selected page.
        page = st.radio("Navigate", keys, index=keys.index(current), format_func=lambda k: f"{icons[k]}  {t(k)}",
                        key=f"nav_{st.session_state.get('lang', 'English')}", label_visibility="collapsed")
        st.session_state["current_page"] = page
        st.divider()
        st.toggle("🔒 Mask sensitive fields", value=True, key="mask", help="Hides ID and bank numbers in tables and exports.")
        st.text_input("Gemini API key (optional)", type="password", key="api_key_input",
                      help="Free key from aistudio.google.com. You can also set GEMINI_API_KEY as an environment variable or in st.secrets.")
        st.caption("🟢 Gemini AI ready" if get_api_key() else "🟠 Offline mode - no API key set")
        st.caption("⚠️ With a key set, documents are sent to Google's Gemini API.")
        if st.button("🧪 Load demo data", key="side_demo"):
            do_load_demo()
        with st.expander("Danger zone"):
            sure = st.checkbox("I understand this deletes all documents", key="reset_ok")
            if st.button("Reset database", disabled=not sure, key="reset_btn"):
                conn = get_conn()
                for tbl in ("documents", "extracted_fields", "line_items", "validation_results", "review_actions",
                            "audit_log", "purchase_orders", "vendors"):
                    conn.execute(f"DELETE FROM {tbl}")
                conn.commit()
                st.session_state.pop("pending", None)
                flash("Database reset. Built-in templates were kept.")
                st.rerun()
    return page


def main() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
    get_conn()
    page = sidebar()
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))
    {"dashboard": page_dashboard, "upload": page_upload, "validation": page_validation, "review": page_review,
     "explorer": page_explorer, "templates": page_templates, "batch": page_batch, "analytics": page_analytics,
     "audit": page_audit, "reports": page_reports}[page]()


main()
