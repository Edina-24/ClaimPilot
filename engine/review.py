"""Reviewer-in-the-loop actions. Every action is written to review_actions + audit_log."""
import json
from datetime import datetime

import db
from . import decision

ACTION_STATUS = {"Approve": "Approved", "Query": "Query Raised", "Reject": "Rejected", "Settle": "Settled"}


class ActionError(ValueError):
    pass


def apply_action(conn, claim_id, action, reviewer, comments="", approved_amount=None, query_items=None, ts=None):
    if action not in ACTION_STATUS:
        raise ActionError("Unknown action")
    row = conn.execute("SELECT * FROM claims WHERE claim_id=?", (claim_id,)).fetchone()
    if not row:
        raise ActionError("Claim not found")
    claim = dict(row)
    analysis = json.loads(claim["analysis_json"] or "{}")
    rec = analysis.get("recommendation", {})
    prev = claim["status"]
    reviewer = (reviewer or "").strip()
    comments = (comments or "").strip()
    if not reviewer:
        raise ActionError("Reviewer name is required for the audit trail.")
    if prev in ("Rejected", "Settled"):
        raise ActionError(f"Claim is already {prev}; no further actions allowed.")
    if action == "Settle" and prev != "Approved":
        raise ActionError("Only approved claims can be marked settled.")
    if action in ("Approve", "Query", "Reject") and prev == "Approved":
        raise ActionError("Claim already approved; only settlement is allowed.")
    if action == "Reject" and not comments:
        raise ActionError("A rejection reason is mandatory.")
    if action == "Query" and not (query_items or comments):
        raise ActionError("Specify at least one query item.")
    ts = ts or datetime.now().isoformat(timespec="seconds")
    ai_payable = ((analysis.get("coverage") or {}).get("payable") or {}).get("payable")
    if action == "Approve":
        approved_amount = float(approved_amount) if approved_amount not in (None, "") else ai_payable
        if approved_amount is None or approved_amount < 0:
            raise ActionError("Approved amount is invalid.")
        if claim["claimed_amount"] and approved_amount > claim["claimed_amount"]:
            raise ActionError("Approved amount cannot exceed the claimed amount.")
    elif action == "Settle":
        approved_amount = claim["payable_amount"]
    else:
        approved_amount = None
    overrode = int(action in ("Approve", "Query", "Reject") and action != rec.get("decision"))
    new_status = ACTION_STATUS[action]
    q_text = json.dumps(query_items or [])
    conn.execute("""INSERT INTO review_actions (claim_id, action, reviewer, comments, approved_amount, query_items, ai_recommendation,
                    ai_confidence, overrode_ai, previous_status, new_status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (claim_id, action, reviewer, comments, approved_amount, q_text, rec.get("decision"), rec.get("confidence"),
                  overrode, prev, new_status, ts))
    if action == "Approve":
        conn.execute("UPDATE policies SET used_amount = COALESCE(used_amount,0) + ? WHERE policy_no=?", (approved_amount, claim["policy_no"]))
        conn.execute("UPDATE claims SET payable_amount=? WHERE claim_id=?", (approved_amount, claim_id))
    owner = {"Approved": "Finance / Settlement Team", "Query Raised": "Hospital TPA Desk", "Rejected": "Closed", "Settled": "Closed"}[new_status]
    note = {"Approve": f"Approved for {approved_amount:,.0f}" if approved_amount is not None else "Approved",
            "Query": "Query: " + "; ".join(query_items or [comments]), "Reject": "Rejected: " + comments,
            "Settle": "Payment released"}[action]
    db.event(conn, claim_id, new_status, owner, f"{reviewer} - {note}", ts)
    db.audit(conn, claim_id, reviewer, f"Reviewer action: {action}",
             f"{prev} -> {new_status}. AI recommended {rec.get('decision')} ({(rec.get('confidence') or 0):.0%})."
             f"{' OVERRIDE of AI recommendation.' if overrode else ''} Comments: {comments or '-'}", ts)
    events = [dict(e) for e in conn.execute("SELECT * FROM claim_events WHERE claim_id=? ORDER BY id", (claim_id,))]
    last_q = "; ".join(query_items or []) if action == "Query" else None
    j = decision.journey(new_status, analysis, claim["created_at"], events, last_query=last_q)
    conn.execute("UPDATE claims SET status=?, owner=?, pending_action=?, delay_reason=?, updated_at=? WHERE claim_id=?",
                 (new_status, j["owner"], j["pending_action"], j["delay_reason"], ts, claim_id))
    conn.commit()
    return new_status
