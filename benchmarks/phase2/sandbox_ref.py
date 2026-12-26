import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "sandbox" / "common"))
import os; os.environ.setdefault("SANDBOX_DATA", str(pathlib.Path(__file__).resolve().parents[2] / ".data"))
from sandbox_data import synth_customer
def synth(n: int) -> dict: return synth_customer(n)
