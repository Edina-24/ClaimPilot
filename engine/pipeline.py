"""End-to-end claim pipeline: ingest -> extract -> validate -> audit -> risk -> recommend -> track."""
import io
import json
from datetime import datetime

import db
from . import extractor, clinical as clinical_mod, policy_engine, billing_audit, decision
from .utils import similarity


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def file_to_text(filename, data):
    name = filename.lower()
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            try:
                import fitz
            except Exception:
                fitz = None
            try:
                import pytesseract
            except Exception:
                pytesseract = None
            parts = []
            fit_doc = fitz.open(stream=data, filetype="pdf") if fitz else None
            for i, page in enumerate(reader.pages):
                digital = (page.extract_text() or "").strip()
                if len(digital) >= 30:
                    parts.append(f"[Page {i + 1} | digital text]\n{digital}")
                    continue
                ocr_text = ""
                ocr_error = None
                if fit_doc is not None and pytesseract is not None:
                    try:
                        pix = fit_doc[i].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                        ocr_text = pytesseract.image_to_string(pix.tobytes("png"), config="--psm 6").strip()
                    except Exception as e:
                        ocr_error = str(e)
                if not ocr_text:
                    from . import llm
                    if fit_doc is not None:
                        pix = fit_doc[i].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                        ocr_text, gemini_err = llm.transcribe_image(pix.tobytes("png"), f"page-{i + 1}.png")
                        ocr_error = gemini_err or ocr_error
                    if not ocr_text:
                        return "", f"Scanned PDF page {i + 1} OCR failed{(': ' + ocr_error) if ocr_error else ' (Tesseract unavailable)'}"
                parts.append(f"[Page {i + 1} | OCR]\n{ocr_text}")
            if fit_doc is not None:
                fit_doc.close()
            return "\n\n".join(parts), None
        except Exception as e:
            return "", f"PDF text extraction failed: {e}"
    if name.endswith((".png", ".jpg", ".jpeg", ".webp")):
        try:
            import pytesseract
            from PIL import Image
            import io as pil_io
            image = Image.open(pil_io.BytesIO(data))
            text = pytesseract.image_to_string(image).strip()
            if text:
                return f"[Image OCR]\n{text}", None
        except Exception:
            text = ""
        from . import llm
        text, err = llm.transcribe_image(data, name)
        return (text or ""), err
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="ignore"), None


def ingest_document(conn, claim_id, filename, text, ts=None):
    doc_type, cls_conf = extractor.classify(text, filename)
    fields = extractor.extract_fields(text, doc_type)
    conf = round(0.5 * cls_conf + 0.5 * extractor.doc_confidence(doc_type, fields), 2)
    cur = conn.execute("INSERT INTO documents (claim_id, filename, doc_type, raw_text, fields_json, confidence, uploaded_at) VALUES (?,?,?,?,?,?,?)",
                 (claim_id, filename, doc_type, text, json.dumps(fields), conf, ts or now_iso()))
    document_id = cur.lastrowid
    for field_name, evidence in fields.items():
        if field_name == "line_items":
            continue
        value = evidence.get("value")
        if value is None:
            continue
        conn.execute("""INSERT INTO field_evidence
                        (claim_id,document_id,field_name,value,source_document,page_number,evidence_snippet,confidence,method,verification_status,created_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (claim_id, document_id, field_name, str(value), filename, None,
                      evidence.get("raw", "")[:500], evidence.get("confidence", 0), "regex",
                      "unverified", ts or now_iso()))
    try:
        from . import llm
        if llm.provider():
            ai_fields, ai_error = llm.extract_document_json(text, doc_type, filename)
            if ai_fields and isinstance(ai_fields.get("fields"), list):
                for item in ai_fields["fields"]:
                    if not isinstance(item, dict):
                        continue
                    field_name = str(item.get("field") or "").strip().lower()[:80]
                    value = item.get("value")
                    if not field_name or value in (None, ""):
                        continue
                    confidence = item.get("confidence")
                    try:
                        confidence = max(0.0, min(1.0, float(confidence)))
                    except (TypeError, ValueError):
                        confidence = 0.5
                    page_number = item.get("page")
                    try:
                        page_number = int(page_number)
                    except (TypeError, ValueError):
                        page_number = None
                    evidence = str(item.get("evidence") or "")[:500]
                    conn.execute("""INSERT INTO field_evidence
                                    (claim_id,document_id,field_name,value,source_document,page_number,evidence_snippet,confidence,method,verification_status,created_at)
                                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                                 (claim_id, document_id, field_name, json.dumps(value, ensure_ascii=False),
                                  filename, page_number, evidence, confidence, "ai",
                                  "unverified", ts or now_iso()))
    except Exception:
        pass
    db.audit(conn, claim_id, "AI Copilot", "Document ingested",
             f"{filename} classified as {extractor.DOC_TYPE_LABELS[doc_type]} (confidence {conf:.0%}); {len(fields)} fields extracted", ts)
    return doc_type, conf


def find_hospital(conn, fields, fallback_id=None):
    hid = fields.get("hospital_id", {}).get("value") or fallback_id
    if hid:
        row = conn.execute("SELECT * FROM hospitals WHERE hospital_id=?", (hid.upper(),)).fetchone()
        if row:
            return dict(row)
    name = fields.get("hospital_name", {}).get("value")
    if name:
        best = max((dict(r) for r in conn.execute("SELECT * FROM hospitals")), key=lambda h: similarity(h["name"], name), default=None)
        if best and similarity(best["name"], name) > 0.75:
            return best
    return None


def analyze(conn, claim_id, actor="AI Copilot", ts=None, reason="Analysis"):
    claim = dict(conn.execute("SELECT * FROM claims WHERE claim_id=?", (claim_id,)).fetchone())
    rows = conn.execute("SELECT * FROM documents WHERE claim_id=? ORDER BY id", (claim_id,)).fetchall()
    docs = [{"doc_type": r["doc_type"], "fields": json.loads(r["fields_json"]), "raw_text": r["raw_text"], "filename": r["filename"]} for r in rows]
    extracted = extractor.merge(docs)
    f = extracted["fields"]
    policy_no = claim.get("policy_no") or f.get("policy_no", {}).get("value")
    prow = conn.execute("SELECT * FROM policies WHERE policy_no=?", (policy_no,)).fetchone() if policy_no else None
    policy = dict(prow) if prow else None
    hospital = find_hospital(conn, f, claim.get("hospital_id"))

    clin = clinical_mod.validate(extracted)
    coverage = policy_engine.evaluate(extracted, policy, hospital, clin)
    missing = billing_audit.missing_documents(extracted["doc_types"], coverage["accident"])
    others = [dict(r) for r in conn.execute(
        "SELECT claim_id, bill_no, policy_no, admission_date, hospital_id FROM claims WHERE claim_id != ? AND created_at < ?",
        (claim_id, claim["created_at"]))]
    billing = billing_audit.audit(extracted, clin, others, hospital["hospital_id"] if hospital else None, coverage.get("payable"))
    fraud = decision.fraud_risk(coverage, clin, billing, extracted, policy, hospital)

    query_count = conn.execute("SELECT COUNT(*) FROM review_actions WHERE claim_id=? AND action='Query'", (claim_id,)).fetchone()[0]
    current = claim.get("status")
    if current in ("Approved", "Rejected", "Settled"):
        new_status = current
    else:
        new_status = "Awaiting Documents" if missing else "Pending Review"
    now = datetime.fromisoformat(ts) if ts else datetime.now()
    hours_open = (now - datetime.fromisoformat(claim["created_at"])).total_seconds() / 3600
    delay = decision.delay_risk(missing, coverage, clin, billing, extracted, hospital, query_count, hours_open, new_status)
    rec = decision.recommend(coverage, clin, billing, missing, fraud, extracted)

    clin_store = dict(clin)
    analysis = {"coverage": coverage, "clinical": clin_store, "billing": billing, "missing_docs": missing, "fraud": fraud,
                "delay": delay, "recommendation": rec, "policy": policy, "hospital": hospital,
                "extraction_confidence": extracted["extraction_confidence"], "analyzed_at": now.isoformat(timespec="seconds")}
    ex_store = {k: v for k, v in extracted.items() if k != "full_text"}

    if new_status != current:
        db.event(conn, claim_id, new_status, "Hospital TPA Desk" if new_status == "Awaiting Documents" else "Claims Reviewer",
                 f"{reason}: AI recommends {rec['decision']} ({rec['confidence']:.0%})", ts)
    events = [dict(e) for e in conn.execute("SELECT * FROM claim_events WHERE claim_id=? ORDER BY id", (claim_id,))]
    j = decision.journey(new_status, analysis, claim["created_at"], events, now=now)
    analysis["journey"] = j
    payable = (coverage.get("payable") or {}).get("payable")
    conn.execute("""UPDATE claims SET status=?, owner=?, pending_action=?, delay_reason=?, claimed_amount=?, payable_amount=?,
                    bill_no=?, admission_date=?, patient_name=?, hospital_id=?, policy_no=?, recommendation=?, confidence=?, fraud_risk=?, delay_risk=?,
                    extracted_json=?, analysis_json=?, updated_at=? WHERE claim_id=?""",
                 (new_status, j["owner"], j["pending_action"], j["delay_reason"], f.get("total_amount", {}).get("value"),
                  claim["payable_amount"] if current in ("Approved", "Settled") else payable,
                  f.get("bill_no", {}).get("value"), f.get("admission_date", {}).get("value"),
                  (policy or {}).get("insured_name") or f.get("patient_name", {}).get("value") or claim.get("patient_name"),
                  hospital["hospital_id"] if hospital else claim.get("hospital_id"),
                  (policy or {}).get("policy_no") or policy_no,
                  rec["decision"], rec["confidence"], fraud["score"], delay["score"],
                  json.dumps(ex_store, default=str), json.dumps(analysis, default=str), now.isoformat(timespec="seconds"), claim_id))
    db.audit(conn, claim_id, actor, "AI analysis completed",
             f"{reason}. Recommendation {rec['decision']} @ {rec['confidence']:.0%}; fraud {fraud['level']} ({fraud['score']:.2f}); "
             f"delay {delay['level']} ({delay['score']:.2f}); missing docs: {len(missing)}; billing flags: {len(billing)}", ts)
    return analysis


def create_claim(conn, claim_id, policy_no, hospital_id, files, created_at=None, actor="Hospital TPA Desk"):
    ts = created_at or now_iso()
    conn.execute("""INSERT INTO claims (claim_id, policy_no, hospital_id, patient_name, claim_type, status, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""", (claim_id, policy_no, hospital_id, "", "Cashless - Final Settlement", "Submitted", ts, ts))
    db.event(conn, claim_id, "Submitted", actor, f"Claim packet submitted with {len(files)} document(s)", ts)
    db.audit(conn, claim_id, actor, "Claim submitted", f"{len(files)} documents; policy {policy_no or 'n/a'}", ts)
    for name, text in files:
        ingest_document(conn, claim_id, name, text, ts)
    db.event(conn, claim_id, "Document Check", "AI Copilot", "Documents classified and fields extracted", ts)
    return analyze(conn, claim_id, ts=ts, reason="Initial AI review")


def next_claim_id(conn):
    row = conn.execute("SELECT claim_id FROM claims ORDER BY claim_id DESC LIMIT 1").fetchone()
    n = int(row["claim_id"].split("-")[1]) + 1 if row else 1001
    return f"CLM-{n}"
