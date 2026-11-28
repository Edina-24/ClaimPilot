"""Risk assessment (fraud + delay), AI recommendation, and claim-journey tracking."""
from datetime import datetime
from .extractor import DOC_TYPE_LABELS
from .utils import inr, parse_date

SLA_HOURS = {"Awaiting Documents": 4, "Pending Review": 3, "Query Raised": 24, "Approved": 24}

STAGES = [
    ("Submitted", "Hospital TPA Desk"),
    ("Document Check", "AI Copilot"),
    ("Coverage & Medical Review", "AI Copilot"),
    ("Reviewer Decision", "Claims Reviewer"),
    ("Settlement", "Finance / Settlement Team"),
]


def _level(score):
    return "High" if score >= 0.6 else "Medium" if score >= 0.3 else "Low"


def fraud_risk(coverage, clinical, billing, extracted, policy, hospital):
    factors = []

    def add(points, text):
        factors.append({"points": points, "text": text})

    weights = {"duplicate_claim": 60, "total_mismatch": 18, "inflated_total": 18, "inflated_implant": 15, "name_mismatch": 20,
               "admission_date_mismatch": 10, "discharge_date_mismatch": 10, "policy_no_mismatch": 15,
               "duplicate_line_item": 8, "room_days_exceed_los": 8, "non_payable_padding": 4, "arithmetic_error": 6, "above_range": 4}
    seen = set()
    for b in billing:
        if b["type"] in weights and b["type"] not in seen:
            seen.add(b["type"])
            add(weights[b["type"]], b["detail"])
    for c in clinical["checks"]:
        if c["name"] == "Length of stay" and c["status"] == "fail":
            add(8, "Length of stay exceeds guideline: " + c["detail"])
        if c["name"] == "Medical necessity" and c["status"] == "fail":
            add(10, "Admission criteria not documented")
    doa = parse_date(extracted["fields"].get("admission_date", {}).get("value"))
    start = parse_date(policy["start_date"]) if policy else None
    if doa and start:
        days = (doa - start).days
        if days < 90 and not coverage.get("accident"):
            add(10, f"Claim within {days} days of policy inception")
        elif days < 30:
            add(5, f"Accident claim within {days} days of inception (verify MLC)")
    if hospital and not hospital["network"]:
        add(5, "Treatment at non-network provider")
    score = min(100, sum(x["points"] for x in factors)) / 100
    return {"score": round(score, 2), "level": _level(score), "factors": sorted(factors, key=lambda x: -x["points"])}


def delay_risk(missing, coverage, clinical, billing, extracted, hospital, query_count=0, hours_open=0, status=None):
    factors = []

    def add(points, text):
        factors.append({"points": points, "text": text})

    if missing:
        add(min(45, 15 * len(missing)), "Missing documents: " + ", ".join(DOC_TYPE_LABELS[m] for m in missing))
    if hospital and not hospital["network"]:
        add(20, "Non-network hospital - reimbursement route needs re-submission")
    for c in clinical["checks"]:
        if c["name"] in ("Length of stay", "Medical necessity") and c["status"] == "fail":
            add(12, f"{c['name']} needs clinical justification")
        elif c["name"] == "Medical necessity" and c["status"] == "warn":
            add(5, "Medical necessity needs reviewer confirmation")
    hi = [b for b in billing if b["severity"] in ("high", "critical")]
    if hi:
        add(min(30, 10 * len(hi)), f"{len(hi)} high-severity billing finding(s) need verification")
    if extracted["extraction_confidence"] < 0.8:
        add(10, f"Low extraction confidence ({extracted['extraction_confidence']:.0%})")
    claimed = extracted["fields"].get("total_amount", {}).get("value") or 0
    if claimed > 300000:
        add(8, f"High-value claim ({inr(claimed)}) needs senior sign-off")
    if query_count:
        add(10 * query_count, f"{query_count} query cycle(s) already raised")
    sla = SLA_HOURS.get(status or "", 3)
    if hours_open > sla:
        add(min(20, int(5 * hours_open / sla)), f"Open {hours_open:.1f}h - beyond {sla}h SLA")
    score = min(100, sum(x["points"] for x in factors)) / 100
    return {"score": round(score, 2), "level": _level(score), "factors": sorted(factors, key=lambda x: -x["points"])}


def recommend(coverage, clinical, billing, missing, fraud, extracted):
    reasons, query_items = [], []
    hard = [c for c in coverage["checks"] if c["status"] == "fail" and c["severity"] == "hard"]
    soft = [c for c in coverage["checks"] if c["status"] == "fail" and c["severity"] == "soft"]
    dup = [b for b in billing if b["type"] == "duplicate_claim"]
    clin_fail = [c for c in clinical["checks"] if c["status"] == "fail"]
    clin_warn = [c for c in clinical["checks"] if c["status"] == "warn"]
    bill_hi = [b for b in billing if b["severity"] == "high"]
    ex_conf = extracted["extraction_confidence"]

    for c in hard:
        reasons.append({"text": c["detail"], "cite": f"Clause {c['clause']['id']} - {c['clause']['title']}", "kind": "negative"})
    for b in dup:
        reasons.append({"text": b["detail"], "cite": "Clause 7.3 - Duplicate Claims", "kind": "negative"})

    if hard or dup:
        decision = "Reject"
        conf = 0.82 + 0.05 * (len(hard) + len(dup) - 1) + 0.1 * (ex_conf - 0.8)
    else:
        for m in missing:
            query_items.append(f"Submit {DOC_TYPE_LABELS[m]}")
            reasons.append({"text": f"{DOC_TYPE_LABELS[m]} not received.", "cite": "Clause 7.1 - Claim Documents", "kind": "negative"})
        for c in soft:
            reasons.append({"text": c["detail"], "cite": f"Clause {c['clause']['id']} - {c['clause']['title']}", "kind": "negative"})
            query_items.append("Clarify: " + c["detail"])
        for c in clin_fail:
            reasons.append({"text": c["detail"], "cite": c["ref"], "kind": "negative"})
            query_items.append(("Provide clinical justification for extended stay (daily progress notes, vitals, lab trend)"
                                if c["name"] == "Length of stay" else "Provide documentation supporting need for in-patient admission"))
        for b in bill_hi:
            reasons.append({"text": b["detail"], "cite": f"Clause {b['clause']}" if b["clause"] else "Billing audit", "kind": "negative"})
            query_items.append("Explain / correct billing: " + b["detail"])
        if query_items or fraud["score"] >= 0.45:
            decision = "Query"
            if fraud["score"] >= 0.45 and not query_items:
                query_items.append("Provide supporting invoices and verification for flagged items")
            conf = 0.68 + 0.06 * min(len(query_items), 4) - 0.1 * (1 - ex_conf)
        else:
            decision = "Approve"
            conf = 0.97 - 0.05 * len(clin_warn) - 0.5 * fraud["score"] - 0.4 * max(0, 0.95 - ex_conf)
    positives = [c for c in coverage["checks"] if c["status"] == "pass"][:4]
    for c in positives:
        reasons.append({"text": c["detail"], "cite": f"Clause {c['clause']['id']} - {c['clause']['title']}", "kind": "positive"})
    for c in coverage["checks"]:
        if c["status"] == "warn" and c.get("impact"):
            reasons.append({"text": c["detail"], "cite": f"Clause {c['clause']['id']} - {c['clause']['title']}", "kind": "deduction"})
    for c in clinical["checks"]:
        if c["status"] == "pass" and c["name"] != "Guideline match":
            reasons.append({"text": c["detail"], "cite": c["ref"], "kind": "positive"})
    conf = round(max(0.5, min(0.98, conf)), 2)
    ambiguous = conf < 0.75 or (decision == "Approve" and fraud["score"] >= 0.3) or bool(clin_warn and decision == "Approve")
    return {"decision": decision, "confidence": conf, "reasons": reasons, "query_items": query_items,
            "ambiguous": ambiguous, "human_review_required": True}


def journey(status, analysis, created_at, events, last_query=None, now=None):
    now = now or datetime.now()
    created = datetime.fromisoformat(created_at)
    stage_entered = datetime.fromisoformat(events[-1]["created_at"]) if events else created
    hours_in_stage = (now - stage_entered).total_seconds() / 3600
    hours_open = (now - created).total_seconds() / 3600
    rec = analysis.get("recommendation", {})
    payable = (analysis.get("coverage", {}).get("payable") or {}).get("payable")
    missing = analysis.get("missing_docs", [])
    if status == "Awaiting Documents":
        owner, idx = "Hospital TPA Desk", 1
        pending = "Upload: " + ", ".join(DOC_TYPE_LABELS[m] for m in missing)
        reason = "Claim cannot be adjudicated - mandatory documents not yet received from hospital."
    elif status == "Pending Review":
        owner, idx = "Claims Reviewer", 3
        pending = f"Review AI recommendation ({rec.get('decision')}, {rec.get('confidence', 0):.0%}) and Approve / Query / Reject"
        fr = analysis.get("fraud", {})
        if fr.get("level") == "High":
            reason = "Flagged for fraud / billing verification before decision."
        elif rec.get("ambiguous"):
            reason = "Ambiguous case - needs reviewer judgement on " + (rec["reasons"][0]["text"][:90] if rec.get("reasons") else "flags")
        else:
            reason = "Awaiting reviewer sign-off (no blocking issues)."
    elif status == "Query Raised":
        owner, idx = "Hospital TPA Desk", 3
        pending = "Respond to reviewer query" + (f": {last_query}" if last_query else "")
        reason = "Waiting for hospital response to query."
    elif status == "Approved":
        owner, idx = "Finance / Settlement Team", 4
        pending = f"Release cashless payment of {inr(payable)} to hospital; issue discharge authorisation"
        reason = "Approved - settlement in progress."
    elif status == "Rejected":
        owner, idx = "Closed", 3
        pending = "None - rejection letter issued to patient and hospital"
        reason = "Claim closed (rejected)."
    elif status == "Settled":
        owner, idx = "Closed", 5
        pending = "None - payment released"
        reason = "Settled."
    else:
        owner, idx, pending, reason = "AI Copilot", 2, "Processing", "Analysis running."
    sla = SLA_HOURS.get(status)
    breach = sla is not None and hours_in_stage > sla
    if breach:
        reason += f" SLA breached by {hours_in_stage - sla:.1f}h (target {sla}h)."
    stages = []
    for i, (name, own) in enumerate(STAGES):
        state = "done" if i < idx else "current" if i == idx else "todo"
        if status in ("Rejected",) and i > idx:
            state = "skipped"
        if status == "Settled":
            state = "done"
        stages.append({"name": name, "owner": own if i != 3 or status != "Query Raised" else "Hospital (query)", "state": state})
    return {"owner": owner, "pending_action": pending, "delay_reason": reason, "stages": stages,
            "hours_in_stage": round(hours_in_stage, 1), "hours_open": round(hours_open, 1), "sla_hours": sla, "sla_breached": breach}
