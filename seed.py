"""(Re)build the demo database from the synthetic claim packets.

Usage:  python seed.py
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import db
from engine import pipeline, review

BASE = os.path.dirname(os.path.abspath(__file__))
PACKETS = os.path.join(BASE, "data", "sample_packets")


def seed(verbose=True):
    if not os.path.exists(os.path.join(PACKETS, "manifest.json")):
        subprocess.check_call([sys.executable, os.path.join(BASE, "scripts", "generate_packets.py")])
    with open(os.path.join(PACKETS, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    conn = db.connect()
    db.init_db(conn, reset=True)
    now = datetime.now()
    for m in sorted(manifest, key=lambda x: -x["hours_ago"]):
        folder = os.path.join(PACKETS, m["claim_id"])
        files = []
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                files.append((name, fh.read()))
        created = (now - timedelta(hours=m["hours_ago"])).isoformat(timespec="seconds")
        a = pipeline.create_claim(conn, m["claim_id"], m["policy_no"], m["hospital_id"], files, created_at=created)
        conn.commit()
        if verbose:
            r = a["recommendation"]
            print(f"{m['claim_id']}: {r['decision']:<8} {r['confidence']:.0%}  fraud={a['fraud']['level']:<6} "
                  f"delay={a['delay']['level']:<6} missing={len(a['missing_docs'])}  | {m['scenario']}")
    # A few historical reviewer actions so the audit trail and journey tracker have depth
    demo = [
        ("CLM-1004", "Query", "Dr. Anita Sharma (Medical Reviewer)", "LOS exceeds dengue guideline; platelets recovered by day 4.",
         None, ["Provide clinical justification for days 5-9 (daily progress notes, vitals, platelet trend)"], 20),
        ("CLM-1003", "Reject", "Rohit Bansal (Claims Officer)", "Cholecystectomy within 24-month specified disease waiting period (Clause 3.2).",
         None, None, 18),
        ("CLM-1011", "Approve", "Rohit Bansal (Claims Officer)", "Clinically justified pneumonia admission; co-pay applied per 5.4.",
         None, None, 1),
    ]
    for cid, action, who, comments, amt, q, hrs_ago in demo:
        review.apply_action(conn, cid, action, who, comments, amt, q, ts=(now - timedelta(hours=hrs_ago)).isoformat(timespec="seconds"))
    conn.close()
    if verbose:
        print(f"Seeded {len(manifest)} claims into {db.DB_PATH}")


if __name__ == "__main__":
    seed()
