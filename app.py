"""AI Cashless Claims, Discharge & Claim-Status Copilot - Flask app.

Run:  python app.py   ->  http://127.0.0.1:5000
"""
import json
import os
import re
from datetime import datetime
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

import db
from engine import ai_assistant, decision, llm, patient_comms, pipeline, review
from engine.billing_audit import REQUIRED_DOCS, missing_documents
from engine.clinical import GUIDELINES
from engine.extractor import DOC_TYPE_LABELS
from engine.policy_engine import CLAUSES, POLICY_WORDING
from engine.utils import inr

load_dotenv()


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
ALLOWED_EXT = (".txt", ".pdf", ".png", ".jpg", ".jpeg", ".webp")


# ---------------------------------------------------------------- helpers
def get_db():
    if "db" not in g:
        g.db = db.connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def current_user():
    return session.get("user")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def roles_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if not user:
                return redirect(url_for("login", next=request.full_path))
            if user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def can_view_claim(claim):
    user = current_user()
    if not user:
        return False
    if user["role"] == "reviewer":
        return True
    if user["role"] == "hospital":
        return claim["hospital_id"] == user["hospital_id"]
    if user["role"] == "patient":
        return claim["policy_no"] == user["policy_no"]
    return False


@app.template_filter("inr")
def _inr(v):
    return inr(v)


@app.template_filter("pct")
def _pct(v):
    return "-" if v is None else f"{float(v) * 100:.0f}%"


@app.template_filter("dt")
def _dt(v):
    if not v:
        return "-"
    try:
        return datetime.fromisoformat(v).strftime("%d %b %Y, %H:%M")
    except ValueError:
        return v


@app.template_filter("level")
def _level(score):
    s = float(score or 0)
    return "high" if s >= 0.6 else "medium" if s >= 0.3 else "low"


@app.template_filter("fromjson")
def _fromjson(v):
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


@app.context_processor
def inject():
    return {"DOC_LABELS": DOC_TYPE_LABELS, "llm_provider": llm.provider(), "CLAUSES": CLAUSES, "current_user": current_user()}


def load_claim(claim_id):
    conn = get_db()
    row = conn.execute("""SELECT c.*, h.name AS hospital_name, h.network, p.sum_insured, p.phone
                          FROM claims c LEFT JOIN hospitals h ON h.hospital_id=c.hospital_id
                          LEFT JOIN policies p ON p.policy_no=c.policy_no WHERE c.claim_id=?""", (claim_id,)).fetchone()
    if not row:
        abort(404)
    claim = dict(row)
    analysis = json.loads(claim["analysis_json"] or "{}")
    extracted = json.loads(claim["extracted_json"] or "{}")
    events = [dict(e) for e in conn.execute("SELECT * FROM claim_events WHERE claim_id=? ORDER BY id", (claim_id,))]
    last_q = conn.execute("SELECT query_items, comments FROM review_actions WHERE claim_id=? AND action='Query' ORDER BY id DESC LIMIT 1",
                          (claim_id,)).fetchone()
    last_q_text = None
    if last_q:
        items = json.loads(last_q["query_items"] or "[]")
        last_q_text = "; ".join(items) if items else last_q["comments"]
    claim["journey"] = decision.journey(claim["status"], analysis, claim["created_at"], events, last_query=last_q_text)
    return claim, analysis, extracted, events


def list_claims(where="1=1", params=()):
    conn = get_db()
    rows = conn.execute(f"""SELECT c.*, h.name AS hospital_name, h.network FROM claims c
                            LEFT JOIN hospitals h ON h.hospital_id=c.hospital_id WHERE {where}
                            ORDER BY c.created_at DESC""", params).fetchall()
    out = []
    for r in rows:
        c = dict(r)
        a = json.loads(c["analysis_json"] or "{}")
        events = [dict(e) for e in conn.execute("SELECT * FROM claim_events WHERE claim_id=? ORDER BY id", (c["claim_id"],))]
        c["journey"] = decision.journey(c["status"], a, c["created_at"], events)
        c["fraud_level"] = a.get("fraud", {}).get("level")
        c["delay_level"] = a.get("delay", {}).get("level")
        c["ambiguous"] = a.get("recommendation", {}).get("ambiguous")
        c["missing"] = a.get("missing_docs", [])
        out.append(c)
    return out


# ---------------------------------------------------------------- pages
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        row = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not check_password_hash(row["password_hash"], password):
            flash("Invalid username or password.", "error")
            return render_template("login.html")
        user = dict(row)
        user.pop("password_hash", None)
        session.clear()
        session["user"] = user
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


def extract_chat_claim_id(text, supplied=""):
    match = re.search(r"\bCL(?:M)?[\s-]?(\d+)\b", text, re.IGNORECASE)
    if match:
        return "CLM-" + match.group(1)
    linked_number = re.search(
        r"\b(?:claim|status|check|of|for)\s+(?:claim\s+)?(\d{4,6})\b",
        text,
        re.IGNORECASE,
    )
    if linked_number:
        return "CLM-" + linked_number.group(1)
    if re.fullmatch(r"\s*\d{4,6}\s*[?.!]*\s*", text):
        return "CLM-" + re.search(r"\d{4,6}", text).group(0)
    candidate = (supplied or "").strip().upper()
    if candidate:
        match = re.fullmatch(r"(?:(?:CLM|CL)[\s-]?)?(\d{4,6})", candidate)
        return "CLM-" + match.group(1) if match else ""
    return ""


def classify_chat_intent(question, has_claim_id=False):
    text = question.lower().strip(" \t\r\n.!?,")
    if re.search(r"\b(new chat|start over|start a new conversation|clear (?:the )?chat)\b", text):
        return "new_conversation"
    if re.fullmatch(r"(hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|thx|bye|goodbye)", text):
        return "greeting"
    if re.search(r"\b(summarize|summary of|give me a summary)\b", text):
        return "claim_summary"
    if re.fullmatch(r"(explain this|explain it|tell me more|what does this mean)[?.! ]*", text):
        return "general_claim"
    if re.search(r"\b(what query|what did the reviewer ask|reviewer query|queries? (?:from|raised by) (?:the )?(?:insurer|reviewer))\b", text):
        return "hospital_query"
    if re.search(r"\b(?:show|list|display|view)\b.*\b(?:claims|approved|rejected|settled|awaiting documents)\b"
                 r"|\bwhich claims\b.*\b(?:approved|rejected|pending|awaiting|queries|documents)\b"
                 r"|\bwhat are (?:our|the) claims\b",
                 text):
        return "list_claims"
    if re.search(
        r"\b(?:show|list|display|view)\b.*\b(?:(?:all|my|active|pending|open)\s+)*claims\b"
        r"|\b(?:what|which)\b.*\b(?:my|our|all|active|pending)\b.*\bclaims\b"
        r"|\b(?:active|pending)\s+claims\b|\bmy\s+claims\b",
        text,
    ):
        return "list_claims"
    if re.search(r"\b(other|another|remaining)\s+claim\b|\bthe other one\b", text):
        return "other_claim"
    if re.search(
        r"\b(how long|how many (?:business )?days|when will|when can|approval time|"
        r"how much longer|time to approve|take to approve|processing time|eta)\b",
        text,
    ):
        return "timeline"
    if re.search(
        r"\b(will|can|could|likely|likelihood|chance|odds)\b.{0,50}\b"
        r"(approve|approved|approval|reject|rejected)\b"
        r"|\b(approve|approved|approval)\b.{0,35}\b(likelihood|chance|odds)\b",
        text,
    ):
        return "approval_likelihood"
    if re.search(r"\b(recommend(?:ation|ed)?|reject(?:ed|ion)?|query raised|decision)\b", text):
        return "recommendation"
    if re.search(r"\b(why|delay|delayed|taking so long|pending|stuck|hold|on hold)\b", text):
        return "delay"
    if text in {"documents", "document", "documents?", "missing documents"} or re.search(
        r"\b(missing|not received|still need|which documents)\b", text
    ):
        return "missing_documents"
    if re.search(r"\b(required documents?|documents? required|what documents|document checklist)\b", text):
        return "required_documents"
    if re.search(r"\b(next step|what next|what should i do|what do i do|how do i proceed|action needed)\b", text):
        return "next_steps"
    if re.search(r"\b(who is|who's|who)\b.{0,30}\b(reviewing|assigned|handling)\b", text):
        return "reviewer_assignment"
    if re.search(r"\b(policy|coverage|covered|clause|waiting period|exclusion|deductible|co-?pay|room rent|sum insured)\b", text):
        return "policy"
    if re.search(r"\b(bill|billing|charge|duplicate|anomal|itemi[sz]ation|invoice)\b", text):
        return "billing"
    if re.search(r"\b(medical|clinical|guideline|length of stay|\blos\b|necessity|diagnos)\b", text):
        return "medical"
    if re.search(r"\b(status|check status|claim status|approved|approval)\b", text):
        return "status"
    if has_claim_id or re.fullmatch(r"(?:clm-)?\d{4,6}", text):
        return "status"
    if re.search(r"\b(claim|patient|hospital|review|claimant|what next|why)\b", text):
        return "general_claim"
    return "unsupported"


def classify_role_chat_intent(role, question, intent, message_claim_id=""):
    text = question.lower()
    if role == "reviewer" and re.search(
        r"\b(review queue|my queue|queue|high[- ]?risk|high delay risk|immediate attention|"
        r"pending actions?|what should i review next|claims? awaiting documents|pending review)\b"
        r"|\bwhich claims\b.{0,50}\bqueries?\b",
        text,
    ):
        return "reviewer_queue"
    if role == "hospital":
        if not message_claim_id and re.search(
            r"\b(how much|total|amount)\b.{0,50}\b(pending|awaiting)\b.{0,30}\b(settlement|payment)\b",
            text,
        ):
            return "hospital_settlement"
        if re.search(r"\b(payment status|payment|settlement|discharge authori[sz]ation)\b", text):
            return "hospital_payment"
        if re.search(r"\bwhich claims\b.*\b(query|queries|insurer|reviewer)\b", text):
            return "hospital_claims"
        if re.search(
            r"\b(?:our claims|hospital claims|claims submitted|claims pending|claims awaiting|"
            r"claims approved|claims rejected|claims requiring|claims with queries)\b",
            text,
        ):
            return "hospital_claims"
        if intent == "list_claims":
            return "hospital_claims"
    return intent


@app.route("/ai/chat", methods=["POST"])
@login_required
def dashboard_ai_chat():
    user = current_user()
    question = request.form.get("question", "").strip()
    def chat_json(text, error=None, reset_chat=False):
        return jsonify({
            "text": text,
            "error": error,
            "active_claim_id": session.get("ai_chat_claim_id"),
            "reset_chat": reset_chat,
        })

    if not question:
        return chat_json("Please enter a question.")
    message_claim_id = extract_chat_claim_id(question)
    claim_id = extract_chat_claim_id(question, request.form.get("claim_id", ""))
    intent = classify_role_chat_intent(
        user["role"], question, classify_chat_intent(question, bool(claim_id)), message_claim_id
    )
    normalized = question.lower().strip(" \t\r\n.!?,")
    mentioned_ids = list(dict.fromkeys(
        "CLM-" + number for number in re.findall(r"\bCL(?:M)?[\s-]?(\d+)\b", question, re.I)
    ))
    if intent != "list_claims" and len(mentioned_ids) > 1:
        return chat_json("I found more than one claim ID. Which claim should I focus on: "
                         + ", ".join(mentioned_ids) + "?")
    if intent == "new_conversation":
        session.pop("ai_chat_claim_id", None)
        return chat_json("Starting a new conversation. What can I help you with?", reset_chat=True)
    if intent == "greeting":
        if normalized in {"thanks", "thank you", "thx"}:
            return chat_json("You're welcome! What else can I help with?")
        if normalized in {"bye", "goodbye"}:
            return chat_json("Goodbye! Come back if you need help.")
        if user["role"] == "reviewer":
            greeting = "Hello! I can help with the review queue, risk flags, recommendations, billing, and clinical findings."
        elif user["role"] == "hospital":
            greeting = "Hello! I can help with your hospital's claims, reviewer queries, required documents, and payment status."
        else:
            greeting = "Hello! I can help with your claim status, documents, delays, or next steps."
        return chat_json(greeting)
    if intent == "unsupported":
        return chat_json("I can help with claim status, documents, next steps, and policy evidence. What would you like to know?")

    conn = get_db()

    def authorized_claims():
        if user["role"] == "patient":
            return conn.execute(
                "SELECT claim_id, patient_name, status, pending_action FROM claims WHERE policy_no=? ORDER BY updated_at DESC",
                (user["policy_no"],),
            ).fetchall()
        if user["role"] == "hospital":
            return conn.execute(
                "SELECT claim_id, patient_name, status, pending_action FROM claims WHERE hospital_id=? ORDER BY updated_at DESC",
                (user["hospital_id"],),
            ).fetchall()
        return conn.execute(
            "SELECT claim_id, patient_name, status, pending_action FROM claims ORDER BY updated_at DESC"
        ).fetchall()

    def pending_for_display(row):
        if user["role"] in ("patient", "hospital"):
            return {
                "Pending Review": "Your claim is being reviewed.",
                "Awaiting Documents": "The hospital needs to send additional documents.",
                "Query Raised": "The hospital needs to respond to a reviewer request.",
                "Approved": "Payment is being arranged.",
                "Rejected": "A decision has been recorded. Please contact the claims team if you need help.",
                "Settled": "The claim is complete.",
            }.get(row["status"], "The claim is being processed.")
        return row["pending_action"] or "No pending action"

    def audit_answer(claim, response):
        db.audit(conn, claim["claim_id"], f"{user['role'].title()} AI Copilot", "Dashboard chatbot question",
                 f"Question: {question[:300]}")
        conn.commit()
        return chat_json(response)

    def latest_query_items(target_claim_id):
        row = conn.execute(
            "SELECT query_items, comments FROM review_actions WHERE claim_id=? AND action='Query' ORDER BY id DESC LIMIT 1",
            (target_claim_id,),
        ).fetchone()
        if not row:
            return []
        try:
            items = json.loads(row["query_items"] or "[]")
        except json.JSONDecodeError:
            items = []
        return items or ([row["comments"]] if row["comments"] else [])

    if intent == "reviewer_queue":
        if user["role"] != "reviewer":
            abort(403)
        session.pop("ai_chat_claim_id", None)
        rows = list_claims()
        text = question.lower()
        if "pending review" in text:
            rows = [row for row in rows if row["status"] == "Pending Review"]
        elif "awaiting documents" in text:
            rows = [row for row in rows if row["status"] == "Awaiting Documents"]
        elif re.search(r"\bqueries?\b", text):
            rows = [row for row in rows if row["status"] == "Query Raised"]
        elif re.search(r"\b(high delay risk|delay risk)\b", text):
            rows = [row for row in rows if row.get("delay_level") == "High" or (row.get("delay_risk") or 0) >= 0.6]
        elif re.search(r"\b(high[- ]?risk|fraud risk)\b", text):
            rows = [row for row in rows if row.get("fraud_level") == "High" or (row.get("fraud_risk") or 0) >= 0.6]
        elif "immediate attention" in text:
            rows = [
                row for row in rows
                if row["journey"]["sla_breached"]
                or row.get("fraud_level") == "High"
                or row.get("delay_level") == "High"
                or row["status"] in ("Pending Review", "Awaiting Documents", "Query Raised")
            ]
        else:
            rows = [
                row for row in rows
                if row["status"] in ("Pending Review", "Awaiting Documents", "Query Raised")
            ]
        rows.sort(key=lambda row: (
            not row["journey"]["sla_breached"],
            -(row.get("fraud_risk") or 0),
            -(row.get("delay_risk") or 0),
        ))
        if not rows:
            return chat_json("There are no claims matching that review-queue request.")
        lines = []
        for row in rows[:10]:
            missing_docs = ", ".join(DOC_TYPE_LABELS.get(item, item) for item in row.get("missing", [])) or "none"
            lines.append(
                f"{row['claim_id']} · {row['status']} · fraud risk {row.get('fraud_risk') or 0:.0%} "
                f"({row.get('fraud_level') or 'Unknown'}), delay risk {row.get('delay_risk') or 0:.0%} "
                f"({row.get('delay_level') or 'Unknown'}) · AI: {row.get('recommendation') or 'not recorded'} "
                f"· missing: {missing_docs} · pending: {row.get('pending_action') or 'none'}"
            )
        suffix = f"\nShowing 10 of {len(rows)} matching claims." if len(rows) > 10 else ""
        return chat_json(f"Reviewer queue — {len(rows)} matching claim(s):\n" + "\n".join(lines) + suffix)

    if intent == "hospital_settlement":
        if user["role"] != "hospital":
            abort(403)
        session.pop("ai_chat_claim_id", None)
        rows = list_claims("c.hospital_id=?", (user["hospital_id"],))
        pending = [row for row in rows if row["status"] == "Approved"]
        amount = sum(row.get("payable_amount") or 0 for row in pending)
        if not pending:
            return chat_json("Your hospital has no approved claims currently pending settlement.")
        details = ", ".join(
            f"{row['claim_id']} ({inr(row.get('payable_amount') or 0)})" for row in pending[:8]
        )
        return chat_json(
            f"{len(pending)} approved claim(s) are pending settlement for a recorded total of {inr(amount)}. "
            f"Claims: {details}. Settlement is not marked complete until each claim status is Settled."
        )

    if intent == "hospital_claims":
        if user["role"] != "hospital":
            abort(403)
        rows = list_claims("c.hospital_id=?", (user["hospital_id"],))
        text = question.lower()
        if "awaiting documents" in text or "additional documents" in text or "missing documents" in text:
            rows = [row for row in rows if row["status"] == "Awaiting Documents" or row.get("missing")]
        elif "query" in text or "insurer" in text or "reviewer" in text:
            rows = [row for row in rows if row["status"] == "Query Raised"]
        elif re.search(r"\bapproved\b", text):
            rows = [row for row in rows if row["status"] == "Approved"]
        elif re.search(r"\brejected\b", text):
            rows = [row for row in rows if row["status"] == "Rejected"]
        elif "settled" in text:
            rows = [row for row in rows if row["status"] == "Settled"]
        elif "discharge" in text:
            rows = [row for row in rows if row["status"] == "Approved"]
        elif "pending" in text:
            rows = [row for row in rows if row["status"] in ("Submitted", "Pending Review", "Awaiting Documents", "Query Raised")]
        if not rows:
            session.pop("ai_chat_claim_id", None)
            return chat_json("Your hospital has no claims matching that request.")
        if len(rows) == 1:
            session["ai_chat_claim_id"] = rows[0]["claim_id"]
        else:
            session.pop("ai_chat_claim_id", None)
        lines = []
        for row in rows[:10]:
            missing_docs = ", ".join(DOC_TYPE_LABELS.get(item, item) for item in row.get("missing", []))
            if row["status"] == "Query Raised":
                action = "Reviewer query: " + "; ".join(latest_query_items(row["claim_id"])[:3])
            elif missing_docs:
                action = "Upload: " + missing_docs
            elif row["status"] == "Approved":
                action = f"Approved; settlement/discharge authorization pending ({inr(row.get('payable_amount') or 0)})."
            elif row["status"] == "Settled":
                action = f"Settled; payment recorded ({inr(row.get('payable_amount') or 0)})."
            elif row["status"] == "Rejected":
                action = "A decision has been recorded; see the insurer communication."
            else:
                action = "Insurer review is in progress."
            lines.append(f"{row['claim_id']} · {row['status']} · {action}")
        return chat_json(
            f"Your hospital has {len(rows)} matching claim(s):\n" + "\n".join(lines[:10])
            + (f"\nShowing 10 of {len(rows)} claims." if len(rows) > 10 else "")
        )

    list_active_only = bool(re.search(r"\b(active|pending)\b", question, re.I))
    if intent == "list_claims":
        rows = authorized_claims()
        if user["role"] == "reviewer":
            rows = list_claims()
        elif user["role"] == "hospital":
            rows = list_claims("c.hospital_id=?", (user["hospital_id"],))
        status_filter = next(
            (status for label, status in (
                ("approved", "Approved"), ("rejected", "Rejected"), ("settled", "Settled"),
                ("awaiting documents", "Awaiting Documents"), ("pending review", "Pending Review"),
            ) if label in question.lower()),
            None,
        )
        if status_filter:
            rows = [row for row in rows if row["status"] == status_filter]
        if list_active_only:
            rows = [r for r in rows if r["status"] not in ("Rejected", "Settled")]
        if re.search(r"\bpending\b", question, re.I):
            rows = [r for r in rows if r["status"] in (
                "Submitted", "Pending Review", "Awaiting Documents", "Query Raised"
            )]
        if not rows:
            session.pop("ai_chat_claim_id", None)
            return chat_json("You don't have any matching claims.")
        if len(rows) == 1:
            session["ai_chat_claim_id"] = rows[0]["claim_id"]
        else:
            session.pop("ai_chat_claim_id", None)
        if user["role"] == "hospital":
            lines = [
                f"{row['claim_id']} · {row['status']} · "
                f"{('Upload: ' + ', '.join(DOC_TYPE_LABELS.get(item, item) for item in row.get('missing', []))) if row.get('missing') else pending_for_display(row)}"
                for row in rows[:10]
            ]
        else:
            lines = [
                f"{row['claim_id']} · {row['patient_name'] or 'Patient'} · {row['status']} · "
                f"{pending_for_display(row)}"
                for row in rows[:10]
            ]
        if len(rows) > 10:
            lines.append(f"Showing 10 of {len(rows)} claims.")
        return chat_json("Here are your matching claims:\n" + "\n".join(lines))

    previous_claim_id = session.get("ai_chat_claim_id")
    if intent == "other_claim":
        if not previous_claim_id:
            return chat_json("Which claim are you referring to? Please choose a claim ID from your claim list.")
        alternatives = [
            row for row in authorized_claims()
            if row["claim_id"] != previous_claim_id and row["status"] not in ("Rejected", "Settled")
        ]
        if len(alternatives) != 1:
            choices = ", ".join(row["claim_id"] for row in alternatives[:8])
            return chat_json(f"I can't identify a single other claim. Which one do you mean? {choices}")
        claim_id = alternatives[0]["claim_id"]
    elif not claim_id and previous_claim_id:
        claim_id = previous_claim_id

    personal_policy_question = intent == "policy" and bool(
        re.search(r"\b(my|this|our)\b", question, re.I)
    )
    if intent == "policy" and not claim_id and not personal_policy_question:
        claim = analysis = extracted = None
    elif claim_id:
        if not conn.execute("SELECT 1 FROM claims WHERE claim_id=?", (claim_id,)).fetchone():
            session.pop("ai_chat_claim_id", None)
            return chat_json(f"I couldn't find claim {claim_id}. Please check the claim ID and try again.")
        claim, analysis, extracted, _events = load_claim(claim_id)
        if not can_view_claim(claim):
            session.pop("ai_chat_claim_id", None)
            return chat_json("That claim isn't available to your account. Please choose an authorized claim.", "forbidden"), 403
        session["ai_chat_claim_id"] = claim_id
    else:
        rows = authorized_claims()
        if not rows:
            if intent == "policy":
                claim = analysis = extracted = None
            else:
                return chat_json("I couldn't find a claim linked to your account. Please check the claim ID or contact your hospital.")
        elif len(rows) > 1:
            choices = ", ".join(f"{row['claim_id']} ({row['status']})" for row in rows[:8])
            return chat_json(f"Which claim do you mean? Choose an ID: {choices}")
        else:
            claim_id = rows[0]["claim_id"]
            claim, analysis, extracted, _events = load_claim(claim_id)
            if not can_view_claim(claim):
                session.pop("ai_chat_claim_id", None)
                return chat_json("That claim isn't available to your account. Please choose an authorized claim.", "forbidden"), 403
            session["ai_chat_claim_id"] = claim_id

    if intent == "policy":
        clauses = ai_assistant.policy_clauses(question)
        if not clauses:
            return chat_json("I couldn't find supporting policy wording for that question.")
        evidence = "\n".join(f"Clause {c['id']} — {c['title']}: {c['text']}" for c in clauses)
        checks = []
        if user["role"] == "reviewer" and analysis:
            ids = {c["id"] for c in clauses}
            checks = [
                check for check in analysis.get("coverage", {}).get("checks", [])
                if check.get("clause", {}).get("id") in ids
            ]
        context = f"Question: {question}\nPolicy wording:\n{evidence}"
        if checks:
            context += "\nDeterministic claim rule results:\n" + json.dumps(checks, default=str)
        text, err = llm.chat(
            "Answer briefly using only the supplied policy wording and deterministic claim rule results. "
            "Cite clause numbers. Separate policy wording from claim-specific system findings. "
            "If evidence is insufficient, say so. Never make a final claim decision.",
            context,
            350,
        )
        if text:
            return audit_answer(claim, text) if claim else chat_json(text)
        quoted = "\n".join(f"Clause {c['id']} — {c['title']}: {c['text'][:260]}" for c in clauses[:3])
        if checks:
            quoted += "\nSystem findings: " + "; ".join(check["detail"] for check in checks[:3])
        response = f"Policy evidence:\n{quoted}\nThis wording alone is not a final coverage decision."
        return audit_answer(claim, response) if claim else chat_json(response, err)

    if not claim:
        return chat_json("Please specify a claim ID so I can check the claim-specific information.")

    query_row = conn.execute(
        "SELECT query_items, comments FROM review_actions WHERE claim_id=? AND action='Query' ORDER BY id DESC LIMIT 1",
        (claim_id,),
    ).fetchone()
    query_items = []
    if query_row:
        try:
            query_items = json.loads(query_row["query_items"] or "[]")
        except json.JSONDecodeError:
            query_items = []
        if not query_items and query_row["comments"]:
            query_items = [query_row["comments"]]
    missing = analysis.get("missing_docs", [])
    missing_labels = [DOC_TYPE_LABELS.get(item, item) for item in missing]
    journey = claim.get("journey", {})

    if intent == "claim_summary":
        if user["role"] == "reviewer":
            recommendation = analysis.get("recommendation", {})
            confidence = recommendation.get("confidence")
            confidence_text = f"{confidence:.0%}" if isinstance(confidence, (int, float)) else "unavailable"
            fraud = analysis.get("fraud") or {}
            delay = analysis.get("delay") or {}
            findings = [
                item.get("detail", "") for item in analysis.get("billing", [])
                if item.get("severity") in ("high", "critical")
            ][:2]
            findings.extend(
                item.get("detail", "") for item in analysis.get("clinical", {}).get("checks", [])
                if item.get("status") in ("fail", "warn")
            )
            response = (
                f"Claim {claim_id}: {claim['status']}; patient {claim.get('patient_name') or 'not recorded'}; "
                f"claimed {inr(claim.get('claimed_amount') or 0)}, payable {inr(claim.get('payable_amount') or 0)}. "
                f"AI recommendation: {recommendation.get('decision', 'not recorded')} "
                f"({confidence_text}); fraud risk "
                f"{(fraud.get('score') or 0):.0%}, delay risk "
                f"{(delay.get('score') or 0):.0%}. "
                f"Missing documents: {', '.join(missing_labels) if missing_labels else 'none recorded'}. "
                f"Pending action: {claim.get('pending_action') or 'none recorded'}."
            )
            if findings:
                response += " Key findings: " + "; ".join(findings)
        elif user["role"] == "hospital":
            response = (
                f"Claim {claim_id} is {claim['status']}. "
                f"Missing documents: {', '.join(missing_labels) if missing_labels else 'none recorded'}. "
                f"Next step: {pending_for_display(claim)}"
            )
            if query_items:
                response += " Reviewer query: " + "; ".join(query_items[:3])
            if claim["status"] in ("Approved", "Settled"):
                response += f" Recorded payable amount: {inr(claim.get('payable_amount') or 0)}."
        else:
            response = (
                f"Your claim {claim_id} is {claim['status']}. "
                f"Next step: {pending_for_display(claim)}"
            )
            if missing_labels:
                response += " Documents still needed: " + ", ".join(missing_labels) + "."
        return audit_answer(claim, response)

    if intent == "hospital_payment" and user["role"] == "hospital":
        payable = claim.get("payable_amount") or 0
        if claim["status"] == "Settled":
            response = f"Claim {claim_id} is settled. Recorded payment to the hospital: {inr(payable)}."
        elif claim["status"] == "Approved":
            response = (
                f"Claim {claim_id} is approved for {inr(payable)}. "
                "Settlement and discharge authorization are still pending."
            )
        else:
            response = (
                f"Claim {claim_id} is {claim['status']}; no payment has been recorded as approved. "
                f"Next step: {pending_for_display(claim)}"
            )
        return audit_answer(claim, response)

    if intent == "hospital_query":
        if user["role"] == "patient":
            return audit_answer(
                claim,
                f"Claim {claim_id} is {claim['status']}. The hospital is responsible for responding to any insurer request.",
            )
        if not query_items:
            return audit_answer(claim, f"No reviewer query is recorded for claim {claim_id}.")
        if user["role"] == "hospital":
            text, err = ai_assistant.explain_hospital_query(claim, query_items)
            if text:
                return audit_answer(claim, f"Claim {claim_id}: {text}")
        return audit_answer(claim, f"Reviewer query for claim {claim_id}: " + "; ".join(query_items[:5]))

    if intent == "approval_likelihood":
        if user["role"] != "reviewer":
            if claim["status"] in ("Approved", "Rejected", "Settled"):
                response = (
                    f"Claim {claim_id} is recorded as {claim['status']}; "
                    "I can't predict a different outcome."
                )
            else:
                response = (
                    f"I can't predict the final decision for claim {claim_id}. "
                    f"It is currently {claim['status']}. "
                    f"Next step: {pending_for_display(claim)}"
                )
                if missing_labels:
                    response += " Documents still needed: " + ", ".join(missing_labels) + "."
            return audit_answer(claim, response)

        recommendation = analysis.get("recommendation", {})
        decision_name = recommendation.get("decision")
        confidence = recommendation.get("confidence")
        if decision_name:
            response = (
                f"For claim {claim_id}, the AI recommendation is {decision_name}"
                + (f" ({confidence:.0%} confidence)" if isinstance(confidence, (int, float)) else "")
                + ". This is not a final decision; a reviewer must decide."
            )
        else:
            response = (
                f"No AI recommendation is recorded for claim {claim_id}. "
                "A reviewer must decide based on the available evidence."
            )
        reasons = recommendation.get("reasons", [])
        if reasons:
            response += " Supporting findings: " + "; ".join(
                f"{item.get('text', '')} ({item.get('cite', 'system finding')})"
                for item in reasons[:2]
            )
        policy_flags = [
            check for check in analysis.get("coverage", {}).get("checks", [])
            if check.get("status") in ("fail", "warn")
        ]
        if policy_flags:
            response += " Policy findings: " + "; ".join(
                f"{item.get('detail', 'Finding recorded')}"
                + (f" (Clause {item['clause']['id']})" if item.get("clause", {}).get("id") else "")
                for item in policy_flags[:2]
            )
        system_flags = []
        system_flags.extend(
            item.get("text", "") for item in analysis.get("delay", {}).get("factors", [])[:2]
        )
        system_flags.extend(
            item.get("text", "") for item in analysis.get("fraud", {}).get("factors", [])[:2]
        )
        system_flags.extend(
            item.get("detail", "") for item in analysis.get("billing", [])
            if item.get("severity") in ("high", "critical")
        )
        system_flags = [flag for flag in system_flags if flag]
        if system_flags:
            response += " Other recorded flags: " + "; ".join(system_flags[:3])
        if missing_labels:
            response += " Missing documents: " + ", ".join(missing_labels) + "."
        response += f" Current workflow status: {claim['status']}."
        if claim.get("pending_action"):
            response += f" Pending reviewer action: {claim['pending_action']}."
        return audit_answer(claim, response)

    if intent == "status":
        prefix = "Your claim" if user["role"] == "patient" else "Claim"
        response = f"{prefix} {claim_id} is currently {claim['status']}."
        pending = pending_for_display(claim) if user["role"] in ("patient", "hospital") else claim.get("pending_action")
        if pending and pending != "No pending action":
            response += " Next step: " + pending
        return audit_answer(claim, response)

    if intent == "timeline":
        owner = "the claims team" if user["role"] == "patient" else journey.get("owner", "the claims team")
        pending = pending_for_display(claim) if user["role"] == "patient" else (
            claim.get("pending_action") or "No pending action is recorded."
        )
        response = f"For claim {claim_id}, current stage: {claim['status']}. Next action: {pending} Responsible: {owner}."
        elapsed = journey.get("hours_in_stage")
        target = journey.get("sla_hours")
        if elapsed is not None:
            response += f" Time in this stage: {float(elapsed):.1f} hours."
        if target is not None:
            target_hours = float(target)
            response += (
                f" Configured stage target: {target_hours:g} hours "
                f"(about {target_hours / 24:.1f} days; this is a target, not an approval guarantee)."
            )
        response += " The system cannot reliably predict the exact number of days until approval."
        return audit_answer(claim, response)

    if intent == "delay":
        reasons = []
        if missing_labels:
            reasons.append("Documents needed: " + ", ".join(missing_labels))
        if user["role"] == "patient":
            if claim["status"] == "Query Raised":
                reasons.append("The hospital needs to respond to a request for more information.")
            elif claim["status"] == "Awaiting Documents" and not missing_labels:
                reasons.append("The claim is waiting for hospital documents.")
            elif not reasons:
                reasons.append(
                    f"The claim is currently {claim['status']}. The system has not recorded a specific delay reason. "
                    f"Next step: {pending_for_display(claim)}"
                )
        elif user["role"] == "hospital":
            if query_items:
                reasons.append("Reviewer query: " + "; ".join(query_items[:3]))
            if not reasons:
                reasons.append(
                    "The system has not recorded a specific delay reason. "
                    "Next action: " + pending_for_display(claim)
                )
        else:
            if query_items:
                reasons.append("Open reviewer query: " + "; ".join(query_items[:3]))
            reasons.extend(factor["text"] for factor in analysis.get("delay", {}).get("factors", [])[:3])
            reasons.extend(factor["text"] for factor in analysis.get("fraud", {}).get("factors", [])[:2])
            reasons.extend(
                item["detail"] for item in analysis.get("billing", [])
                if item.get("severity") in ("high", "critical")
            )
            reasons.extend(
                check["detail"] for check in analysis.get("clinical", {}).get("checks", [])
                if check.get("status") == "fail"
            )
            generic_delay_reasons = {
                "Awaiting reviewer sign-off (no blocking issues).",
                "Claim is awaiting reviewer sign-off (no blocking issues).",
            }
            if not reasons and claim.get("delay_reason") and claim["delay_reason"] not in generic_delay_reasons:
                reasons.append(claim["delay_reason"])
            if not reasons:
                reasons.append("The system has not recorded a specific delay reason.")
        if journey.get("sla_breached") and user["role"] == "reviewer":
            reasons.append(f"The current stage SLA is breached ({journey.get('hours_in_stage')} hours elapsed).")
        return audit_answer(claim, f"Claim {claim_id} is {claim['status']}. " + " ".join(reasons[:5]))

    if intent in {"missing_documents", "required_documents"}:
        if intent == "required_documents":
            required = missing_documents(extracted.get("doc_types", []), bool(analysis.get("coverage", {}).get("accident")))
            required_labels = [DOC_TYPE_LABELS.get(item, item) for item in required]
            response = f"For claim {claim_id}, required documents: " + ", ".join(
                DOC_TYPE_LABELS.get(item, item) for item in REQUIRED_DOCS
            )
            if analysis.get("coverage", {}).get("accident"):
                response += "; Medico-Legal Certificate / FIR for accident claims"
            response += "."
            response += " Still missing: " + (", ".join(required_labels) if required_labels else "none recorded")
        else:
            response = (
                f"For claim {claim_id}, missing documents: "
                + (", ".join(missing_labels) if missing_labels else "none recorded")
            )
        return audit_answer(claim, response + ".")

    if intent == "next_steps":
        pending = pending_for_display(claim) if user["role"] in ("patient", "hospital") else (
            claim.get("pending_action") or "No pending action is recorded."
        )
        if user["role"] == "patient" and missing_labels:
            pending += " Please ask the hospital to provide: " + ", ".join(missing_labels) + "."
        elif user["role"] == "hospital":
            if missing_labels:
                pending += " Please upload: " + ", ".join(missing_labels) + "."
            if query_items:
                pending += " Reviewer request: " + "; ".join(query_items[:3]) + "."
        return audit_answer(claim, f"For claim {claim_id}, next step: " + pending)

    if intent == "reviewer_assignment":
        if user["role"] in ("patient", "hospital"):
            response = f"Claim {claim_id} is with the claims review team."
        else:
            owner = claim.get("owner") or journey.get("owner")
            response = (
                f"Claim {claim_id} is assigned to {owner}."
                if owner else f"No reviewer assignment is recorded for claim {claim_id}."
            )
        return audit_answer(claim, response)

    if intent in {"billing", "medical", "recommendation"} and user["role"] != "reviewer":
        if intent == "recommendation":
            return audit_answer(
                claim,
                f"The recorded claim status is {claim['status']}. Detailed reviewer recommendation rationale is not available in this portal.",
            )
        return audit_answer(claim, "Detailed billing, clinical, and recommendation findings are available to the claims reviewer. I can help with your claim status, documents, or next step.")

    if intent == "recommendation":
        recommendation = analysis.get("recommendation", {})
        reasons = recommendation.get("reasons", [])
        detail = "; ".join(
            f"{item.get('text', '')} ({item.get('cite', 'system finding')})"
            for item in reasons[:3]
        )
        response = (
            f"The system recommendation is {recommendation.get('decision', 'unavailable')} "
            f"({recommendation.get('confidence', 0):.0%} confidence)."
        )
        if detail:
            response += " Evidence: " + detail
        response += f" Current claim status: {claim['status']}. A human reviewer makes the final decision."
        if user["role"] == "reviewer":
            text, err, _clauses = ai_assistant.ask_reviewer(claim, analysis, extracted, question)
            if not err and text:
                response = text
        return audit_answer(claim, response)

    if intent == "billing":
        findings = analysis.get("billing", [])
        response = "Billing findings: " + "; ".join(item["detail"] for item in findings[:4]) if findings else "No billing findings are currently recorded."
        text, err, _clauses = ai_assistant.ask_reviewer(claim, analysis, extracted, question)
        if not err and text:
            response = text
        return audit_answer(claim, response)

    if intent == "medical":
        checks = analysis.get("clinical", {}).get("checks", [])
        response = "Clinical findings: " + "; ".join(
            f"{check['detail']} ({check.get('ref', 'guideline')})" for check in checks[:4]
        ) if checks else "No clinical guideline findings are currently recorded."
        clinical = analysis.get("clinical", {})
        if clinical.get("los") is not None:
            response = f"Recorded length of stay: {clinical['los']} days. " + response
        text, err, _clauses = ai_assistant.ask_reviewer(claim, analysis, extracted, question)
        if not err and text:
            response = text
        return audit_answer(claim, response)

    if user["role"] == "patient":
        text, err = ai_assistant.ask_patient(claim, analysis, question)
        if not err and text:
            return audit_answer(claim, text)
        return audit_answer(
            claim,
            f"Your claim is {claim['status']}. Next step: {pending_for_display(claim)}",
        )
    if user["role"] == "hospital":
        if intent == "general_claim" and query_items:
            text, err = ai_assistant.explain_hospital_query(claim, query_items)
            if text:
                return audit_answer(claim, f"Claim {claim_id}: {text}")
        pending = pending_for_display(claim)
        if missing_labels:
            pending += " Upload: " + ", ".join(missing_labels) + "."
        return audit_answer(claim, f"For your hospital's claim {claim_id}, status is {claim['status']}. Next step: {pending}")

    text, err, _clauses = ai_assistant.ask_reviewer(claim, analysis, extracted, question)
    if err:
        text = (
            f"Claim {claim_id} is {claim['status']}. "
            f"Pending action: {claim.get('pending_action') or 'none recorded'}. "
            "Ask about status, delays, documents, policy, billing, clinical findings, or the recommendation for more detail."
        )
    return audit_answer(claim, text)


@app.route("/")
@login_required
def dashboard():
    user = current_user()
    if user["role"] == "patient":
        return redirect(url_for("patient_lookup"))
    if user["role"] == "hospital":
        claims = list_claims("c.hospital_id=?", (user["hospital_id"],))
        stats = {
            "total": len(claims),
            "pending": sum(1 for c in claims if c["status"] in ("Pending Review", "Awaiting Documents", "Query Raised")),
            "high_fraud": sum(1 for c in claims if (c["fraud_risk"] or 0) >= 0.6),
            "sla_breach": sum(1 for c in claims if c["journey"]["sla_breached"]),
            "claimed": sum(c["claimed_amount"] or 0 for c in claims),
            "approved": sum(c["payable_amount"] or 0 for c in claims if c["status"] in ("Approved", "Settled")),
            "auto_ready": sum(1 for c in claims if c["recommendation"] == "Approve" and c["status"] == "Pending Review" and not c["ambiguous"]),
        }
        by_status = {}
        for c in claims:
            by_status[c["status"]] = by_status.get(c["status"], 0) + 1
        return render_template("dashboard.html", claims=claims, stats=stats,
                               by_status=by_status, status_filter=None, hospital_portal=True)
    if user["role"] != "reviewer":
        abort(403)
    claims = list_claims()
    status_filter = request.args.get("status")
    if status_filter:
        claims = [c for c in claims if c["status"] == status_filter]
    allc = list_claims() if status_filter else claims
    stats = {
        "total": len(allc),
        "pending": sum(1 for c in allc if c["status"] in ("Pending Review", "Awaiting Documents", "Query Raised")),
        "high_fraud": sum(1 for c in allc if (c["fraud_risk"] or 0) >= 0.6),
        "sla_breach": sum(1 for c in allc if c["journey"]["sla_breached"]),
        "claimed": sum(c["claimed_amount"] or 0 for c in allc),
        "approved": sum(c["payable_amount"] or 0 for c in allc if c["status"] in ("Approved", "Settled")),
        "auto_ready": sum(1 for c in allc if c["recommendation"] == "Approve" and c["status"] == "Pending Review" and not c["ambiguous"]),
    }
    by_status = {}
    for c in allc:
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
    return render_template("dashboard.html", claims=claims, stats=stats, by_status=by_status, status_filter=status_filter)


@app.route("/queue")
@roles_required("reviewer")
def queue():
    claims = list_claims("c.status IN ('Pending Review','Awaiting Documents','Query Raised')")
    order = {"High": 0, "Medium": 1, "Low": 2}
    claims.sort(key=lambda c: (not c["journey"]["sla_breached"], order.get(c["fraud_level"], 3), -(c["delay_risk"] or 0)))
    return render_template("queue.html", claims=claims)


@app.route("/claims/<claim_id>")
@login_required
def claim_detail(claim_id):
    claim, analysis, extracted, events = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    conn = get_db()
    docs = [dict(d) for d in conn.execute("SELECT id, filename, doc_type, confidence, uploaded_at FROM documents WHERE claim_id=? ORDER BY id", (claim_id,))]
    actions = [dict(a) for a in conn.execute("SELECT * FROM review_actions WHERE claim_id=? ORDER BY id DESC", (claim_id,))]
    audit_rows = [dict(a) for a in conn.execute("SELECT * FROM audit_log WHERE claim_id=? ORDER BY id DESC", (claim_id,))]
    evidence_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM field_evidence WHERE claim_id=? ORDER BY field_name, confidence DESC, id",
        (claim_id,))]
    evidence = {}
    for row in evidence_rows:
        evidence.setdefault(row["field_name"], []).append(row)
    conflicts = []
    for field_name, rows in evidence.items():
        unique = {}
        for row in rows:
            value = row["verified_value"] if row["verification_status"] == "verified" and row["verified_value"] else row["value"]
            unique.setdefault(value, []).append(row)
        if len(unique) > 1:
            conflicts.append({"field": field_name, "values": [
                {"value": value, "sources": sources} for value, sources in unique.items()
            ]})
    return render_template("claim.html", claim=claim, a=analysis, ex=extracted, docs=docs, actions=actions,
                           audit=audit_rows, events=events, evidence=evidence, conflicts=conflicts)


@app.route("/claims/<claim_id>/action", methods=["POST"])
@roles_required("reviewer")
def claim_action(claim_id):
    action = request.form.get("action")
    query_items = [q.strip() for q in request.form.getlist("query_items") if q.strip()]
    extra = request.form.get("extra_query", "").strip()
    if extra:
        query_items.append(extra)
    try:
        new_status = review.apply_action(get_db(), claim_id, action, request.form.get("reviewer"), request.form.get("comments"),
                                         request.form.get("approved_amount") or None, query_items if action == "Query" else None)
        flash(f"{claim_id}: {action} recorded - status is now '{new_status}'. Logged to review_actions.", "success")
    except review.ActionError as e:
        flash(str(e), "error")
    except ValueError:
        flash("Invalid amount.", "error")
    return redirect(url_for("claim_detail", claim_id=claim_id) + "#decision")


@app.route("/claims/<claim_id>/upload", methods=["POST"])
@roles_required("hospital", "reviewer")
def claim_upload(claim_id):
    claim, _, _, _ = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    conn = get_db()
    added = 0
    for fs in request.files.getlist("files"):
        if not fs or not fs.filename:
            continue
        if not fs.filename.lower().endswith(ALLOWED_EXT):
            flash(f"{fs.filename}: unsupported file type", "error")
            continue
        text, err = pipeline.file_to_text(fs.filename, fs.read())
        if err:
            flash(f"{fs.filename}: {err}", "error")
        if text.strip():
            pipeline.ingest_document(conn, claim_id, fs.filename, text)
            added += 1
    pasted = request.form.get("pasted_text", "").strip()
    if pasted:
        pipeline.ingest_document(conn, claim_id, request.form.get("pasted_name") or "pasted_document.txt", pasted)
        added += 1
    if added:
        db.event(conn, claim_id, "Document Check", "Hospital TPA Desk", f"{added} additional document(s) uploaded")
        pipeline.analyze(conn, claim_id, actor="AI Copilot", reason=f"Re-analysis after {added} new document(s)")
        conn.commit()
        flash(f"{added} document(s) added and claim re-analysed.", "success")
    return redirect(url_for("claim_detail", claim_id=claim_id))


@app.route("/claims/<claim_id>/reanalyze", methods=["POST"])
@roles_required("reviewer")
def claim_reanalyze(claim_id):
    load_claim(claim_id)
    conn = get_db()
    pipeline.analyze(conn, claim_id, reason="Manual re-analysis")
    conn.commit()
    flash("Claim re-analysed.", "success")
    return redirect(url_for("claim_detail", claim_id=claim_id))


@app.route("/claims/<claim_id>/brief", methods=["POST"])
@roles_required("reviewer")
def claim_brief(claim_id):
    claim, a, ex, _ = load_claim(claim_id)
    ctx = {"claim_id": claim_id, "status": claim["status"], "recommendation": a.get("recommendation"),
           "coverage_checks": [{k: c[k] for k in ("rule", "status", "detail")} | {"clause": c["clause"]["id"]} for c in a["coverage"]["checks"]],
           "clinical": a["clinical"]["checks"], "billing": a["billing"], "missing": a["missing_docs"],
           "fraud": a["fraud"], "delay": a["delay"], "payable": a["coverage"].get("payable")}
    text, err = llm.reviewer_brief(ctx)
    if text:
        db.audit(get_db(), claim_id, "AI Copilot (LLM)", "Reviewer brief generated", text[:500])
        get_db().commit()
    return jsonify({"text": text, "error": err})


@app.route("/claims/<claim_id>/ai/reviewer-chat", methods=["POST"])
@roles_required("reviewer")
def reviewer_ai_chat(claim_id):
    claim, analysis, extracted, _ = load_claim(claim_id)
    question = request.json.get("question", "").strip() if request.is_json else request.form.get("question", "").strip()
    if not question:
        return jsonify({"text": "", "error": "Ask a question about this claim."}), 400
    text, err, clauses = ai_assistant.ask_reviewer(claim, analysis, extracted, question)
    db.audit(get_db(), claim_id, "Reviewer AI Copilot", "Reviewer question answered",
             f"Question: {question[:300]} | Evidence clauses: {', '.join(c['id'] for c in clauses)}")
    get_db().commit()
    return jsonify({"text": text, "error": err, "clauses": clauses})


@app.route("/claims/<claim_id>/ai/policy", methods=["POST"])
@roles_required("reviewer")
def policy_ai_assistant(claim_id):
    claim, analysis, extracted, _ = load_claim(claim_id)
    question = request.form.get("question", "").strip()
    if not question:
        question = "Explain the coverage, waiting periods, exclusions, limits and missing evidence for this claim"
    clauses = ai_assistant.policy_clauses(question)
    context = {
        "question": question,
        "claim_status": claim["status"],
        "coverage_checks": analysis.get("coverage", {}).get("checks", []),
        "missing_documents": analysis.get("missing_docs", []),
        "retrieved_clauses": clauses,
        "rule": "Do not invent coverage. Distinguish policy text, engine findings and AI interpretation.",
    }
    text, err = llm.chat(
        "You explain health-insurance policy evidence. Use only supplied policy clauses and deterministic engine results.",
        json.dumps(context, default=str), 700,
    )
    if text:
        db.audit(get_db(), claim_id, "Reviewer AI Copilot", "Policy explanation generated", question[:300])
        get_db().commit()
    return jsonify({"text": text, "error": err, "clauses": clauses})


@app.route("/field-evidence/<int:evidence_id>/verify", methods=["POST"])
@roles_required("reviewer")
def verify_field_evidence(evidence_id):
    row = get_db().execute("SELECT * FROM field_evidence WHERE id=?", (evidence_id,)).fetchone()
    if not row:
        abort(404)
    corrected = request.form.get("verified_value", "").strip()
    status = "verified" if corrected else "human_reviewed"
    notes = request.form.get("reviewer_notes", "").strip()
    get_db().execute("""UPDATE field_evidence SET verification_status=?, verified_value=?, reviewer_notes=? WHERE id=?""",
                     (status, corrected or None, notes, evidence_id))
    db.audit(get_db(), row["claim_id"], "Reviewer", "Extracted field verification",
             f"{row['field_name']}: original='{row['value']}'; "
             f"{'verified/corrected=' + corrected if corrected else 'marked human reviewed'}; notes={notes}")
    get_db().commit()
    flash("Extraction evidence updated and recorded in the audit trail.", "success")
    return redirect(url_for("claim_detail", claim_id=row["claim_id"]))


@app.route("/documents/<int:doc_id>")
@login_required
def document_view(doc_id):
    d = get_db().execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if not d:
        abort(404)
    d = dict(d)
    claim, _, _, _ = load_claim(d["claim_id"])
    if not can_view_claim(claim):
        abort(403)
    d["fields"] = json.loads(d["fields_json"] or "{}")
    return render_template("document.html", d=d)


@app.route("/claims/new", methods=["GET", "POST"])
@roles_required("hospital")
def new_claim():
    conn = get_db()
    policies = [dict(p) for p in conn.execute("SELECT policy_no, insured_name FROM policies ORDER BY insured_name")]
    hospitals = [dict(h) for h in conn.execute("SELECT * FROM hospitals ORDER BY name")]
    if request.method == "POST":
        user = current_user()
        policy_no = request.form.get("policy_no") or None
        hospital_id = user["hospital_id"]
        files = []
        for fs in request.files.getlist("files"):
            if fs and fs.filename:
                if not fs.filename.lower().endswith(ALLOWED_EXT):
                    flash(f"{fs.filename}: unsupported file type", "error")
                    continue
                text, err = pipeline.file_to_text(fs.filename, fs.read())
                if err:
                    flash(f"{fs.filename}: {err}", "error")
                if text.strip():
                    files.append((fs.filename, text))
        pasted = request.form.get("pasted_text", "").strip()
        if pasted:
            files.append(("pasted_document.txt", pasted))
        if not files:
            flash("Upload at least one readable document (TXT/PDF, or images with a vision LLM configured).", "error")
            return render_template("new_claim.html", policies=policies, hospitals=hospitals)
        cid = pipeline.next_claim_id(conn)
        pipeline.create_claim(conn, cid, policy_no, hospital_id, files)
        conn.commit()
        flash(f"Claim {cid} created with {len(files)} document(s) and analysed by the AI copilot.", "success")
        return redirect(url_for("claim_detail", claim_id=cid))
    return render_template("new_claim.html", policies=policies, hospitals=hospitals)


@app.route("/patient", methods=["GET"])
@roles_required("patient")
def patient_lookup():
    cid = request.args.get("claim_id", "").strip().upper()
    if cid:
        return redirect(url_for("patient_view", claim_id=cid))
    user = current_user()
    claims = list_claims("c.policy_no=?", (user["policy_no"],))
    return render_template("patient_lookup.html", claims=claims)


@app.route("/patient/<claim_id>")
@roles_required("patient")
def patient_view(claim_id):
    claim, a, ex, events = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    if claim["status"] in ("Approved", "Settled") and a.get("coverage", {}).get("payable"):
        p = a["coverage"]["payable"]
        p["approved_amount"] = claim["payable_amount"]
        p["patient_share"] = (p["claimed"] or 0) - (claim["payable_amount"] or 0)
    msg = patient_comms.build(claim, a)
    return render_template("patient.html", claim=claim, msg=msg, a=a)


@app.route("/patient/<claim_id>/ai-message", methods=["POST"])
@roles_required("patient")
def patient_ai_message(claim_id):
    claim, a, ex, _ = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    question = request.form.get("question", "").strip() or "What is the status of my claim and what should I do next?"
    text, err = ai_assistant.ask_patient(claim, a, question, request.form.get("language", "English"))
    db.audit(get_db(), claim_id, "Patient AI Copilot", "Patient status question answered", f"Question: {question[:300]}")
    get_db().commit()
    return jsonify({"text": text, "error": err})


@app.route("/claims/<claim_id>/ai/hospital-query", methods=["POST"])
@roles_required("hospital")
def hospital_query_assistant(claim_id):
    claim, _, _, _ = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    query_items = []
    row = get_db().execute(
        "SELECT query_items, comments FROM review_actions WHERE claim_id=? AND action='Query' ORDER BY id DESC LIMIT 1",
        (claim_id,),
    ).fetchone()
    if row:
        try:
            query_items = json.loads(row["query_items"] or "[]")
        except json.JSONDecodeError:
            query_items = []
        if not query_items and row["comments"]:
            query_items = [row["comments"]]
    text, err = ai_assistant.explain_hospital_query(claim, query_items)
    return jsonify({"text": text, "error": err, "queries": query_items})


@app.route("/policy")
@login_required
def policy_page():
    return render_template("policy.html", wording=POLICY_WORDING, guidelines=GUIDELINES)


@app.route("/audit")
@roles_required("reviewer")
def audit_page():
    conn = get_db()
    actions = [dict(r) for r in conn.execute("SELECT * FROM review_actions ORDER BY id DESC")]
    logs = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300")]
    overrides = sum(1 for x in actions if x["overrode_ai"])
    return render_template("audit.html", actions=actions, logs=logs, overrides=overrides)


@app.route("/api/claims/<claim_id>")
@login_required
def api_claim(claim_id):
    claim, a, ex, events = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    for k in ("analysis_json", "extracted_json"):
        claim.pop(k, None)
    return jsonify({"claim": claim, "analysis": a, "extracted": ex, "events": events})


@app.route("/api/claims/<claim_id>/status")
@login_required
def api_status(claim_id):
    claim, a, _, _ = load_claim(claim_id)
    if not can_view_claim(claim):
        abort(403)
    j = claim["journey"]
    return jsonify({"claim_id": claim_id, "status": claim["status"], "owner": j["owner"], "pending_action": j["pending_action"],
                    "delay_reason": j["delay_reason"], "sla_breached": j["sla_breached"], "hours_in_stage": j["hours_in_stage"]})


@app.route("/admin/reset", methods=["POST"])
@roles_required("reviewer")
def reset_demo():
    import seed
    close_db(None)
    seed.seed(verbose=False)
    flash("Demo data reset: 16 synthetic claims re-ingested.", "success")
    return redirect(url_for("dashboard"))


@app.errorhandler(404)
def not_found(_e):
    return render_template("base.html", not_found=True), 404


def ensure_db():
    conn = db.connect()
    exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='claims'").fetchone()
    count = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0] if exists else 0
    conn.close()
    if not count:
        import seed
        seed.seed()


if __name__ == "__main__":
    ensure_db()
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
