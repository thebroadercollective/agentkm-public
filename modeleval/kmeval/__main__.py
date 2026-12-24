"""The ``kmeval`` admin CLI (installed as ``/usr/local/bin/kmeval`` by deploy/install.sh).

``kmeval set-password [--env-file /etc/kmeval/env]`` reads the new admin password from STDIN (never from argv,
so it is in no shell history or process list), bcrypt-hashes it and writes ``KMEVAL_ADMIN_PASSWORD_HASH`` into
the env file (atomically, keeping its mode and owner). Run it as root; restart ``kmeval-api`` to apply.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import tempfile
from pathlib import Path

ENV_FILE = Path("/etc/kmeval/env")
HASH_KEY = "KMEVAL_ADMIN_PASSWORD_HASH"
MIN_LEN = 8


def read_password(stream: object = None) -> str:
    s = stream if stream is not None else sys.stdin
    if getattr(s, "isatty", lambda: False)():
        return getpass.getpass("new kmeval admin password: ")
    line = s.readline()  # type: ignore[attr-defined]
    return str(line).rstrip("\r\n")


def set_env_value(path: Path, key: str, value: str) -> None:
    """Replace (or append) ``key=value`` in an env file, atomically, keeping mode / owner."""
    if "\n" in value:
        raise ValueError("an env value cannot hold a newline")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, done = [], False
    for ln in lines:
        if ln.startswith(f"{key}="):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(ln)
    if not done:
        out.append(f"{key}={value}")
    st = path.stat() if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".env.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
        os.chmod(tmp, st.st_mode & 0o777 if st else 0o600)
        if st is not None and os.geteuid() == 0:
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def set_password(env_file: Path, password: str) -> None:
    import bcrypt

    if len(password) < MIN_LEN:
        raise ValueError(f"the password needs at least {MIN_LEN} characters")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("bcrypt reads at most 72 bytes; use a shorter password")
    h = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(12)).decode("ascii")
    set_env_value(env_file, HASH_KEY, h)


def subset_pack(
    packs_dir: Path, pack_id: str, fraction: float, new_id: str, stratified: bool = False
) -> dict[str, object]:
    """A pilot pack: ceil(fraction * n) items of EACH language — the first ones in pack order, or with
    ``stratified`` evenly spaced through the language's items (pack order groups topics and families)."""
    import json
    import math

    from kmeval.packs import Pack, write_pack

    src = Pack(packs_dir / pack_id)
    by_lang: dict[str, list[object]] = {}
    for it in src.items:
        by_lang.setdefault(it.language, []).append(it)
    keep = []
    for _lang, its in sorted(by_lang.items()):
        k = max(1, math.ceil(fraction * len(its)))
        if stratified:
            keep.extend(its[math.floor(i * len(its) / k)] for i in range(k))
        else:
            keep.extend(its[:k])
    fields = src.manifest.model_dump(exclude={"items_sha256", "counts"})
    fields["pack_id"] = new_id
    # A subset changes the pack size: count thresholds are re-derived at the subset's size from the pooled
    # incumbent basis, and the full-pack noise floor does not transfer (review p6r2 MAJOR-R2-2).
    cal = dict(fields.get("calibration") or {})
    if cal.get("issue_thresholds") or cal.get("noise_floor") is not None:
        from kmeval.calibrate import thresholds_at

        if cal.get("threshold_basis"):
            cal["issue_thresholds"] = thresholds_at(cal, len(keep))
            cal["threshold_basis"] = {
                k: {**b, "n_pack": len(keep)} for k, b in cal["threshold_basis"].items()
            }
        cal.pop("noise_floor", None)
        cal.pop("noise_floor_provisional", None)
        cal["subset_note"] = (
            f"subset of {pack_id}: thresholds re-derived at n={len(keep)}; noise floor not calibrated"
        )
        fields["calibration"] = cal
    fields["budget_output_tokens"] = int(
        src.manifest.budget_output_tokens * len(keep) / max(1, len(src.items))
    )
    fields["notes"] = f"PILOT subset ({fraction:.3f} per language) of {pack_id}. " + src.manifest.notes
    m = write_pack(packs_dir / new_id, fields, keep)  # type: ignore[arg-type]
    if src.canaries:
        (packs_dir / new_id / "judge").mkdir(exist_ok=True)
        (packs_dir / new_id / "judge" / "canaries.jsonl").write_bytes(
            (packs_dir / pack_id / "judge" / "canaries.jsonl").read_bytes()
        )
    return {
        "pack_id": new_id,
        "items": len(keep),
        "counts": m.counts,
        "budget": m.budget_output_tokens,
        "json": json.dumps(m.counts),
    }


def api_run(base: str, password_file: Path, key_file: Path, body: dict[str, object]) -> dict[str, object]:
    """Create a run through the LOCAL API: login with the admin password file, preflight, then POST /api/runs.
    The candidate key is read from ``key_file`` and sent only to the local API; it is never printed."""
    import httpx

    pw = password_file.read_text(encoding="utf-8").strip()
    key = key_file.read_text(encoding="utf-8").strip()
    with httpx.Client(base_url=base, timeout=600) as c:
        r = c.post("/api/login", json={"password": pw})
        r.raise_for_status()
        pf = c.post(
            "/api/preflight",
            json={
                "endpoint_url": body["endpoint_url"],
                "candidate_model": body["candidate_model"],
                "api_key": key,
            },
        )
        pf.raise_for_status()
        pre = pf.json()
        r = c.post("/api/runs", json={**body, "api_key": key, "preflight": pre})
        if r.status_code >= 400:
            return {"error": r.status_code, "detail": r.json().get("detail")}
        checks = {x.get("id"): x.get("status") for x in pre.get("checks", [])}
        return {
            "run": r.json(),
            "root": pre.get("root"),
            "max_model_len": pre.get("max_model_len"),
            "checks": checks,
        }


def main(argv: list[str] | None = None) -> int:
    import json

    ap = argparse.ArgumentParser(prog="kmeval")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("set-password", help="set the admin password (read from stdin)")
    sp.add_argument("--env-file", type=Path, default=ENV_FILE)
    ss = sub.add_parser("subset-pack", help="write a per-language pilot subset of an installed pack")
    ss.add_argument("--packs", type=Path, default=Path("/srv/kmeval/packs"))
    ss.add_argument("--pack", required=True)
    ss.add_argument("--fraction", type=float, default=1 / 3)
    ss.add_argument("--stratified", action="store_true", help="evenly spaced items instead of the first ones")
    ss.add_argument("--new-id", required=True)
    ar = sub.add_parser(
        "api-run", help="create a run via the local API (key read from a file, never printed)"
    )
    ar.add_argument("--base", default="http://127.0.0.1:8090")
    ar.add_argument("--password-file", type=Path, default=Path("/etc/kmeval/admin-password.initial"))
    ar.add_argument("--key-file", type=Path, required=True)
    ar.add_argument("--endpoint-url", required=True)
    ar.add_argument("--candidate-model", required=True)
    ar.add_argument("--model-name", required=True)
    ar.add_argument("--quantization", required=True)
    ar.add_argument("--suite", action="append", required=True)
    ar.add_argument("--pack", action="append", default=[], help="suite=pack_id")
    ar.add_argument("--concurrency", type=int, default=8)
    ar.add_argument(
        "--test-corruption",
        choices=["truncate-system", "drop-system", "wrong-chunk"],
        help="TEST-ONLY calibration known-bad arm (C3)",
    )
    a = ap.parse_args(argv)
    if a.cmd == "subset-pack":
        print(json.dumps(subset_pack(a.packs, a.pack, a.fraction, a.new_id, a.stratified), indent=1))
        return 0
    if a.cmd == "api-run":
        body: dict[str, object] = {
            "endpoint_url": a.endpoint_url,
            "candidate_model": a.candidate_model,
            "model_name": a.model_name,
            "quantization": a.quantization,
            "suites": a.suite,
            "concurrency": a.concurrency,
        }
        if a.test_corruption:
            body["test_corruption"] = a.test_corruption
        if a.pack:
            body["pack_ids"] = dict(p.split("=", 1) for p in a.pack)
        print(json.dumps(api_run(a.base, a.password_file, a.key_file, body), indent=1))
        return 0
    if a.cmd == "set-password":
        try:
            set_password(a.env_file, read_password())
        except (ValueError, OSError) as exc:
            print(f"kmeval set-password: {exc}", file=sys.stderr)
            return 1
        print(f"admin password hash written to {a.env_file}; restart kmeval-api to apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
