import pathlib, sys, httpx, pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "benchmarks" / "phase1"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))


@pytest.fixture(scope="session", autouse=True)
def stack_up():
    try:
        import harness as h
        assert httpx.get(f"{h.API}/ready", timeout=3).status_code == 200
        assert httpx.get(f"{h.CRM_ADMIN}/admin/health", timeout=3).status_code == 200
    except Exception as e:
        pytest.skip(f"PILOT stack not running ({type(e).__name__}); install or start it with scripts/pilot_install.py")
