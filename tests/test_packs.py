from spacedive import packs


def test_pack_loads_skills_and_context(tmp_path):
    root = tmp_path / "acme"
    (root / "skills").mkdir(parents=True)
    (root / "pack.toml").write_text('name = "acme"\ntitle = "Acme"\nroutes = ["excel"]\nconnector = "c.py"\n[skills]\nsales = "skills/sales.md"\n')
    (root / "skills" / "sales.md").write_text("Be brief.")
    (root / "c.py").write_text('def context(goal):\n    return "ctx:" + goal\n')
    p = packs.load("acme", tmp_path)
    assert p.skill("sales") == "Be brief." and p.routes == ["excel"] and p.context("x") == "ctx:x"
    assert packs.available(tmp_path) == ["acme"]


def test_core_names_no_company():
    from pathlib import Path

    core = Path(__file__).resolve().parents[1] / "spacedive"
    assert [f.name for f in core.rglob("*.py") if "acme-only" in f.read_text()] == []
