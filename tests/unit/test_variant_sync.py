"""The sandbox copy of the variant generator must stay structurally identical to the benchmark's original."""
import importlib.util, pathlib, re, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec); sys.modules[name] = m; spec.loader.exec_module(m); return m


def norm(h): return re.sub(r"\b[tcin][0-9a-f]{6,8}x?\b", "X", h)


def test_generators_match():
    a = load("variants_bench", ROOT / "benchmarks/phase2/variants.py"); b = load("variants_sandbox", ROOT / "sandbox/common/ui_variants.py")
    for seed in (1, 7, 42, 99):
        for kw in ({}, {"layout": "grid", "shuffle_fields": True}, {"actions_present": tuple(a.ACTIONS), "action_label_mode": "pool", "button_tag": "mixed"}, {"missing": ("submit",)}, {"duplicate_form": "sectioned"}):
            va = a.Variant(seed=seed, label_mode={f: "pool" for f in a.FIELDS}, **kw); vb = b.Variant(**va.__dict__)
            ha, _ = a.build(va); hb, _ = b.build(vb)
            assert norm(ha) == norm(hb)


def test_portal_mode_posts_a_real_form_and_hides_truth():
    b = load("variants_sandbox2", ROOT / "sandbox/common/ui_variants.py"); v = b.Variant(seed=5, label_mode={f: "pool" for f in b.FIELDS}, actions_present=("submit", "draft", "cancel"))
    h, o = b.build(v, rec_mode="portal"); assert "action='/register'" in h or "f.action='/register'" in h and "__PID__" in h
    assert not any(lg.split(":")[-1] in h for lg in o.tok.values() if lg.startswith("action:") and lg.split(":")[-1] not in ("submit",) and f"data-a='{lg}'" in h)   # logical names never appear in the page
