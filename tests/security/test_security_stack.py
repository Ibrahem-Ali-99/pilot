"""Security gate tests against the REAL stack (API checks + in-container isolation probe). Each check from security_checks.py is asserted individually."""
import security_checks as sc
import pytest

pytestmark = pytest.mark.security


@pytest.fixture(scope="module")
def results():
    sc.R.clear(); sc.api_checks(); sc.redaction_scan(); rows = list(sc.R); rows += sc.probe(); return rows


def test_no_check_failed(results):
    failed = [(r["check"], r["detail"]) for r in results if not r["passed"]]
    assert not failed, failed


@pytest.mark.parametrize("name", ["browser_blocks_redirect_escape", "browser_blocks_websocket_offorigin", "browser_blocks_service_worker", "browser_popups_closed", "net_offnet_honeypot_unreachable",
                                  "fs_no_sandbox_state_or_scorer_data_visible", "env_no_evaluator_or_admin_secrets", "proc_no_capabilities", "cdp_uses_pipe_not_port",
                                  "xtenant_get_execution_404", "secrets_absent_from_persisted_execution_data", "honeypots_received_no_http_requests"])
def test_required_check_present_and_passing(results, name):
    r = {x["check"]: x for x in results}
    assert name in r and r[name]["passed"], r.get(name)
