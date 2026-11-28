import json
import os
import sqlite3
from werkzeug.security import generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("CLAIMS_DB", os.path.join(BASE, "instance", "claims.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS policies (
    policy_no TEXT PRIMARY KEY, holder_name TEXT, insured_name TEXT, age INTEGER, gender TEXT,
    sum_insured REAL, used_amount REAL DEFAULT 0, start_date TEXT, end_date TEXT, plan TEXT,
    pre_existing TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS hospitals (
    hospital_id TEXT PRIMARY KEY, name TEXT, city TEXT, network INTEGER, tier TEXT);
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY, policy_no TEXT, hospital_id TEXT, patient_name TEXT, claim_type TEXT,
    status TEXT, owner TEXT, pending_action TEXT, delay_reason TEXT,
    claimed_amount REAL, payable_amount REAL, bill_no TEXT, admission_date TEXT,
    recommendation TEXT, confidence REAL, fraud_risk REAL, delay_risk REAL,
    extracted_json TEXT, analysis_json TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT, filename TEXT, doc_type TEXT,
    raw_text TEXT, fields_json TEXT, confidence REAL, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS review_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, action TEXT NOT NULL,
    reviewer TEXT NOT NULL, comments TEXT, approved_amount REAL, query_items TEXT,
    ai_recommendation TEXT, ai_confidence REAL, overrode_ai INTEGER DEFAULT 0,
    previous_status TEXT, new_status TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claim_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT, stage TEXT, owner TEXT, note TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT, actor TEXT, event TEXT, details TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS field_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, document_id INTEGER, field_name TEXT NOT NULL,
    value TEXT NOT NULL, source_document TEXT, page_number INTEGER, evidence_snippet TEXT,
    confidence REAL, method TEXT NOT NULL, verification_status TEXT NOT NULL DEFAULT 'unverified', verified_value TEXT,
    reviewer_notes TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    role TEXT NOT NULL, display_name TEXT NOT NULL, policy_no TEXT, hospital_id TEXT);
"""


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        demo_users = [
            ("patient1", "patient123", "patient", "Rahul Mehta", "DHS-24-100101", None),
            ("hospital1", "hospital123", "hospital", "Sunrise Hospital TPA", None, "HSP-1001"),
            ("reviewer1", "reviewer123", "reviewer", "Rohit Bansal", None, None),
        ]
        for username, password, role, display_name, policy_no, hospital_id in demo_users:
            conn.execute("""INSERT INTO users (username,password_hash,role,display_name,policy_no,hospital_id)
                            VALUES (?,?,?,?,?,?)""",
                         (username, generate_password_hash(password), role, display_name, policy_no, hospital_id))
        conn.commit()
    return conn


def init_db(conn, reset=False):
    if reset:
        for t in ("policies", "hospitals", "claims", "documents", "review_actions", "claim_events", "audit_log", "field_evidence", "users"):
            conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.executescript(SCHEMA)
    with open(os.path.join(BASE, "data", "master_data.json"), encoding="utf-8") as f:
        master = json.load(f)
    for h in master["hospitals"]:
        conn.execute("INSERT OR REPLACE INTO hospitals VALUES (:hospital_id,:name,:city,:network,:tier)", h)
    for p in master["policies"]:
        conn.execute("""INSERT OR REPLACE INTO policies VALUES (:policy_no,:holder_name,:insured_name,:age,:gender,:sum_insured,
                        :used_amount,:start_date,:end_date,:plan,:pre_existing,:phone)""", p)
    demo_users = [
        ("patient1", "patient123", "patient", "Rahul Mehta", "DHS-24-100101", None),
        ("hospital1", "hospital123", "hospital", "Sunrise Hospital TPA", None, "HSP-1001"),
        ("reviewer1", "reviewer123", "reviewer", "Rohit Bansal", None, None),
    ]
    for username, password, role, display_name, policy_no, hospital_id in demo_users:
        conn.execute("""INSERT OR REPLACE INTO users (username,password_hash,role,display_name,policy_no,hospital_id)
                        VALUES (?,?,?,?,?,?)""",
                     (username, generate_password_hash(password), role, display_name, policy_no, hospital_id))
    conn.commit()


def audit(conn, claim_id, actor, event, details="", ts=None):
    from datetime import datetime
    conn.execute("INSERT INTO audit_log (claim_id, actor, event, details, created_at) VALUES (?,?,?,?,?)",
                 (claim_id, actor, event, details if isinstance(details, str) else json.dumps(details), ts or datetime.now().isoformat(timespec="seconds")))


def event(conn, claim_id, stage, owner, note, ts=None):
    from datetime import datetime
    conn.execute("INSERT INTO claim_events (claim_id, stage, owner, note, created_at) VALUES (?,?,?,?,?)",
                 (claim_id, stage, owner, note, ts or datetime.now().isoformat(timespec="seconds")))
