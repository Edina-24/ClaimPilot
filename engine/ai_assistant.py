"""Grounded, read-only AI assistance for claims, with deterministic fallbacks."""
import json
import os
import re

from . import llm


def policy_clauses(query, limit=4):
    base = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "policy_wording.json")
    with open(base, encoding="utf-8") as fh:
        data = json.load(fh)
    words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) >= 3}
    ranked = []
    for clause in data["clauses"]:
        haystack = f"{clause['id']} {clause['section']} {clause['title']} {clause['text']}".lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            ranked.append((score, clause))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [clause for _score, clause in ranked[:limit]]


def ask_reviewer(claim, analysis, extracted, question):
    clauses = policy_clauses(question)
    for finding in analysis.get("coverage", {}).get("checks", []):
        cid = finding.get("clause", {}).get("id")
        if cid and all(c["id"] != cid for c in clauses):
            clause = finding["clause"]
            clauses.append({"id": clause["id"], "section": "Policy", "title": clause["title"], "text": clause.get("text", "")})
    clauses = clauses[:6]
    context = {
        "claim": {"claim_id": claim["claim_id"], "status": claim["status"], "patient_name": claim["patient_name"],
                  "hospital": claim["hospital_name"], "policy_no": claim["policy_no"]},
        "recommendation": analysis.get("recommendation"),
        "coverage": analysis.get("coverage", {}).get("checks", []),
        "clinical": analysis.get("clinical"),
        "billing": analysis.get("billing", []),
        "missing_documents": analysis.get("missing_docs", []),
        "fraud_factors": analysis.get("fraud", {}).get("factors", []),
        "delay_factors": analysis.get("delay", {}).get("factors", []),
        "consistency": extracted.get("consistency", []),
        "retrieved_policy_clauses": clauses,
        "evidence_rules": "Facts come from the supplied JSON. Policy text and guideline codes are evidence. AI interpretations are hypotheses. Never approve/reject.",
    }
    text, err = llm.chat(
        "You are an evidence-grounded claims reviewer assistant. Answer only from supplied claim facts and retrieved policy clauses/guidelines. "
        "Label facts, system flags, and interpretations separately. Cite clause IDs and guideline codes. "
        "Use short sections and bullets. If evidence is insufficient, say verification is required. Never approve or reject.",
        json.dumps(context, default=str) + "\n\nReviewer question: " + question,
        700,
    )
    if text:
        return text, None, clauses
    fallback = deterministic_reviewer_fallback(claim, analysis)
    return fallback, err or "AI service unavailable", clauses


def deterministic_reviewer_fallback(claim, analysis):
    coverage = analysis.get("coverage", {})
    rec = analysis.get("recommendation", {})
    clinical = analysis.get("clinical", {})
    missing = analysis.get("missing_docs", [])
    billing = analysis.get("billing", [])
    lines = [
        f"Fact: Claim {claim['claim_id']} is in {claim['status']} status.",
        f"System flag: Deterministic recommendation is {rec.get('decision')} at {int((rec.get('confidence') or 0) * 100)}% confidence.",
    ]
    if missing:
        lines.append("Missing documents: " + ", ".join(missing) + " [Clause 7.1].")
    if billing:
        lines.append("Billing findings: " + "; ".join(b["detail"] for b in billing[:4]))
    if clinical.get("los") is not None:
        lines.append(f"Recorded length of stay: {clinical['los']} day(s); guideline review is in the clinical findings.")
    if coverage.get("payable"):
        lines.append("Policy computation produced a payable amount; verify against the listed deductions.")
    lines.append("Interpretation: This is a system summary only. A human reviewer must verify evidence before a decision.")
    return "\n".join(lines)


def ask_patient(claim, analysis, question, language="English"):
    context = {
        "status": claim["status"],
        "journey": claim["journey"],
        "pending_action": claim["pending_action"],
        "missing_documents": analysis.get("missing_docs", []),
        "status_message": "Use only the supplied status and missing-document facts.",
        "restrictions": "Do not mention fraud, risk, reviewer notes, internal coverage findings, or confidential insurer information.",
    }
    text, err = llm.chat(
        "You are a kind patient claim-status assistant. Answer only from the supplied claim status facts. "
        "Use simple language. Do not mention approval, rejection, payment or coverage unless that status is explicitly supplied. "
        "Do not reveal internal reviewer or fraud information.",
        f"Language: {language}\nQuestion: {question}\nFacts: " + json.dumps(context, default=str),
        350,
    )
    if text:
        return text, None
    return deterministic_patient_fallback(claim, analysis), err or "AI service unavailable"


def deterministic_patient_fallback(claim, analysis):
    status = claim["status"]
    missing = analysis.get("missing_docs", [])
    next_step = claim["pending_action"] or "No action is needed until the next status update."
    result = f"Your claim is currently {status}. Next step: {next_step}"
    if missing:
        result += ". Documents still needed: " + ", ".join(missing) + "."
    return result


def explain_hospital_query(claim, query_items):
    question = "Explain these reviewer requests clearly and say what documents or information the hospital should provide:\n" + "; ".join(query_items)
    text, err = llm.chat(
        "You explain reviewer document queries for a hospital TPA desk. Preserve the meaning of the original query. "
        "Do not change the query, approve/reject the claim, or invent requirements.",
        f"Claim status: {claim['status']}\nReviewer queries: " + question,
        500,
    )
    if text:
        return text, None
    return "Please respond to each listed reviewer query and upload clear supporting documents. " + "; ".join(query_items), err
