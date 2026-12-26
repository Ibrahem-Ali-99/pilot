"""The demonstration loader must write records the workflows accept: a pre-registered customer is linked, not sent to review."""
import os
import pathlib
import re
import sqlite3
import subprocess
import sys

from pilot.workflows.registration import definition_dict

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOAD = """
import admin_app, sandbox_data
c = sandbox_data.synth_customer(7025)
admin_app.load_demo(admin_app.DemoLoad(portal_customers=[{**c, "approval_status": "approved"}]))
"""


def test_preregistered_demo_customers_pass_registration_verification(tmp_path):
    env = {**os.environ, "SANDBOX_DATA": str(tmp_path), "SANDBOX_ADMIN_TOKEN": "test", "PYTHONPATH": str(ROOT / "sandbox" / "common")}
    subprocess.run([sys.executable, "-c", LOAD], env=env, check=True, capture_output=True)
    db = sqlite3.connect(tmp_path / "portal.db")
    (registration_id,), = db.execute("SELECT registration_id FROM customers WHERE source_id='SRC-7025'").fetchall()
    db.close()
    verify = next(s for s in definition_dict()["steps"] if s["id"] == "verify_registration")
    pattern = next(c["right"]["literal"] for c in verify["checks"] if c["op"] == "matches")
    assert re.fullmatch(pattern, registration_id), registration_id
