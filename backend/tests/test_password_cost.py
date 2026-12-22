"""The real cost of Krama's password hashes (22 Dec 2026).

tests/conftest.py hashes at bcrypt's minimum so the suite is quick. This
checks, in a process without it, that the app itself hashes at full cost:
the hash is judged by bcrypt directly, so a label alone can't pass.
"""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

_CHECK = """
import bcrypt
from app.core.security import hash_first_password, hash_password, verify_password

chosen = hash_password("Correct-Horse-7")
first = hash_first_password("Xk3mPq9RtVw2")
assert chosen.startswith("$2b$12$"), chosen[:7]
assert first.startswith("$2b$08$"), first[:7]
# bcrypt itself, not the app: the work named in the label was really done.
assert bcrypt.checkpw(b"Correct-Horse-7", chosen.encode())
assert bcrypt.checkpw(b"Xk3mPq9RtVw2", first.encode())
assert not bcrypt.checkpw(b"correct-horse-7", chosen.encode())
assert verify_password("Correct-Horse-7", chosen) and not verify_password("wrong", chosen)
print("REAL COST OK")
"""


def test_the_app_hashes_at_full_cost_outside_the_tests():
    done = subprocess.run([sys.executable, "-c", _CHECK], cwd=BACKEND, env=dict(os.environ), capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "REAL COST OK" in done.stdout


def test_a_hash_made_in_the_tests_keeps_its_label_and_tells_passwords_apart():
    from app.core.security import hash_first_password, hash_password, verify_password

    chosen, first = hash_password("Correct-Horse-7"), hash_first_password("Xk3mPq9RtVw2")
    assert chosen.startswith("$2b$12$") and first.startswith("$2b$08$")
    assert len(chosen) == 60 and hash_password("Correct-Horse-7") != chosen  # its own salt each time
    assert verify_password("Correct-Horse-7", chosen) and not verify_password("Correct-Horse-8", chosen)
    assert verify_password("Xk3mPq9RtVw2", first) and not verify_password("Xk3mPq9RtVw3", first)
