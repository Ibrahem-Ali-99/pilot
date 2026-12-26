"""Generate the per-service credential files (local, git-ignored). Kept for the documented Phase 1 steps: scripts/pilot_install.py does the whole installation.
Only missing keys are added; existing credentials are never rewritten."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pilot_deploy as D  # noqa: E402
from pilot_install import write_secrets  # noqa: E402

write_secrets(D.SECRETS, port_base=D.PORT_BASE, net=D.NET)
print("configuration ready")
