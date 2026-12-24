from pathlib import Path

import pytest

from kmeval import db
from kmeval.packs import Pack

PACKS = Path(__file__).parent / "packs"


@pytest.mark.parametrize("name", ["extract-trivial", "generate-trivial", "adjudication-trivial"])
def test_trivial_packs_validate(name: str) -> None:
    p = Pack(PACKS / name)
    assert p.manifest.suite == name.split("-")[0]
    langs = {i.language for i in p.items}
    assert langs == {"en", "ru", "zh"}


def test_items_sha_is_enforced(tmp_path: Path) -> None:
    import shutil

    shutil.copytree(PACKS / "extract-trivial", tmp_path / "p")
    f = tmp_path / "p" / "items.jsonl"
    f.write_bytes(f.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="sha"):
        Pack(tmp_path / "p")


def test_db_migrates_and_save_rule(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.db")
    (ver,) = conn.execute("PRAGMA user_version").fetchone()
    assert ver == len(db.MIGRATIONS)
    db.validate_save("ok", " ".join(["w"] * 100))
    with pytest.raises(ValueError):
        db.validate_save("ok", " ".join(["w"] * 101))
    with pytest.raises(ValueError):
        db.validate_save(" ", "")
