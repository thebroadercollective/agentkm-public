from kmeval.registry import SUITES


def test_registry_headlines_and_unique_ids() -> None:
    for s in SUITES.values():
        ids = [m.id for m in s.metrics]
        assert len(ids) == len(set(ids)), s.id
        assert s.headline in ids
        iss = [i.id for i in s.issues]
        assert len(iss) == len(set(iss)), s.id
