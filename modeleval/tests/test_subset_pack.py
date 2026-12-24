"""subset-pack: first-in-pack-order vs stratified (evenly spaced) pilot / known-bad subsets."""

from __future__ import annotations

from pathlib import Path

from kmeval.__main__ import subset_pack
from kmeval.packs import Pack, write_pack

HERE = Path(__file__).parent / "packs" / "generate-trivial"


def _pack(tmp: Path) -> Path:
    src = Pack(HERE)
    items = []
    for lang in ("en", "ru", "zh"):
        for it in [i for i in src.items if i.language == lang]:  # point then synthesis
            items += [it.model_copy(update={"item_id": f"{it.item_id}-{k}"}) for k in range(3)]
    fields = src.manifest.model_dump(exclude={"items_sha256", "counts"})
    fields["pack_id"] = "src"
    write_pack(tmp / "src", fields, items)
    return tmp


def test_stratified_spans_families(tmp_path: Path) -> None:
    d = _pack(tmp_path)
    first = subset_pack(d, "src", 1 / 3, "first")
    strat = subset_pack(d, "src", 1 / 3, "strat", stratified=True)
    assert first["items"] == strat["items"] == 6
    fam = lambda pid: sorted({i.family for i in Pack(d / pid).items})  # noqa: E731
    assert fam("first") == ["point"]
    assert fam("strat") == ["point", "synthesis"]


def test_subset_rederives_thresholds_and_drops_floor(tmp_path: Path) -> None:
    """Review p6r2 MAJOR-R2-2: a subset of a thresholded pack fires at the subset-sized count."""
    import json

    from kmeval.calibrate import binom_quantile

    d = _pack(tmp_path)
    mf = d / "src" / "MANIFEST.json"
    m = json.loads(mf.read_text())
    m["calibration"] = {
        "noise_floor": {"all": 4.0},
        "issue_thresholds": {"G-FAB": {"count": 20}},
        "threshold_basis": {"G-FAB": {"hits": 27, "n": 180, "n_pack": 90}},
    }
    mf.write_text(json.dumps(m))
    subset_pack(d, "src", 1 / 3, "sub", stratified=True)
    cal = Pack(d / "sub").manifest.calibration
    assert cal["issue_thresholds"] == {"G-FAB": {"count": binom_quantile(6, 0.15)}}
    assert "noise_floor" not in cal and "subset_note" in cal


def test_subset_is_never_the_default_pack(tmp_path: Path) -> None:
    """A freshly cut subset must not become the newest pack picked for new runs."""
    from kmeval.api.deps import PackStore

    d = _pack(tmp_path)
    subset_pack(d, "src", 1 / 3, "sub", stratified=True)
    newest = PackStore(d).newest("generate")
    assert newest is not None and newest.manifest.pack_id == "src"
