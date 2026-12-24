"""The structured, per-group coverage table and its no-empty test (DESIGN Rev 6 section 2.1; a port of the design's
probes/rev5/coverage_r5.py). Every P row and every M row carries explicit level tags; the check runs PER GROUP over
P and M and, inside Other, per language for the legacy charsets, the five base clients and the P rows."""

from __future__ import annotations

from typing import Any

from eml_synth.spec import (
    ATTACHMENT_FREE,
    BASE_CLIENTS,
    GROUPS,
    H_ONLY,
    LEGACY,
    LEVELS,
    M_COMMON,
    M_EXTRA_FIXED,
    OTHER,
    OTHER_SPLIT,
    P_CHILDREN,
    REPLY_ROWS,
    SELECTION,
    WEBMAIL,
    p_rows,
    row_language,
)

Tags = dict[str, Any]


def p_table() -> dict[tuple[str, str], Tags]:
    out: dict[tuple[str, str], Tags] = {}
    for g in GROUPS:
        for r in p_rows("en"):
            lang = row_language(g, r)
            t = dict(p_rows(lang)[r])
            t["lang"] = lang
            out[(g, r)] = t
    return out


def m_table(p: dict[tuple[str, str], Tags]) -> dict[str, list[tuple[str, Tags]]]:
    m: dict[str, list[tuple[str, Tags]]] = {}
    for g in GROUPS:
        rows: list[tuple[str, Tags]] = []
        for i, (name, t0) in enumerate(M_COMMON):
            t = dict(t0)
            t["lang"] = g if g != "other" else OTHER[i % 5]
            rows.append((name, t))
        for name, t0 in M_EXTRA_FIXED[g]:
            t = dict(t0)
            t.setdefault("lang", g)
            rows.append((name, t))
        need: list[tuple[str, str]] = []
        for lang in [g] if g != "other" else OTHER:
            p02_lang = p[(g, "P02")]["lang"]
            need += [
                (lang, cs)
                for cs in LEGACY[lang]
                if not (lang == p02_lang and cs == LEGACY[lang][0])
            ]
        for lang, cs in need:
            slot = next(
                (
                    (n, t)
                    for n, t in rows
                    if t.get("carrier")
                    and "legacy" not in t
                    and (g != "other" or t["lang"] == lang)
                ),
                None,
            )
            if slot is None:
                slot = (
                    f"ME plain new message in {cs} ({lang})",
                    dict(D1=["S1"], D2=["8bit"], D5=["new"], lang=lang, carrier=True),
                )
                rows.append(slot)
            slot[1]["legacy"] = cs
            slot[1]["D3"] = list(slot[1].get("D3", [])) + ["legacy:" + cs]
        m[g] = rows
    for g in GROUPS:
        for lang in [g] if g != "other" else OTHER:
            for c in BASE_CLIENTS:
                if c not in clients_of(p, m, g, lang):
                    html = c == "gmail-html-top-posted"
                    m[g].append(
                        (
                            f"ME localized {c} reply ({lang})",
                            dict(
                                D6=[c],
                                D5=["top-posted"],
                                D1=["S2"] if html else ["S1"],
                                D2=["quoted-printable"] if html else ["8bit"],
                                lang=lang,
                                reply=True,
                            ),
                        )
                    )
    return m


def clients_of(
    p: dict[tuple[str, str], Tags], m: dict[str, list[tuple[str, Tags]]], g: str, lang: str
) -> set[str]:
    s: set[str] = set()
    for (gg, _r), t in p.items():
        if gg == g and t["lang"] == lang:
            s.update(t.get("D6", []))
    for _n, t in m.get(g, []):
        if t["lang"] == lang and not t.get("mixed"):
            s.update(t.get("D6", []))
    return s


def _tags(
    p: dict[tuple[str, str], Tags], m: dict[str, list[tuple[str, Tags]]], g: str, dim: str
) -> set[str]:
    s: set[str] = set()
    for (gg, _r), t in p.items():
        if gg == g:
            s.update(t.get(dim, []))
    for _n, t in m[g]:
        s.update(t.get(dim, []))
    return s


def empty_levels(
    p: dict[tuple[str, str], Tags], m: dict[str, list[tuple[str, Tags]]]
) -> dict[str, list[str]]:
    empty: dict[str, list[str]] = {}
    for g in GROUPS:
        langs = [g] if g != "other" else OTHER
        miss: list[str] = []
        for d in ["D1", "D2", "D4", "D5", "D8", "D9"]:
            for lv in LEVELS[d]:
                if (d, lv) not in H_ONLY and lv not in _tags(p, m, g, d):
                    miss.append(f"{d}:{lv}")
        for lv in LEVELS["D3"]:
            if lv == "legacy(per language)":
                for lang in langs:
                    for cs in LEGACY[lang]:
                        if "legacy:" + cs not in _tags(p, m, g, "D3"):
                            miss.append(f"D3:legacy:{cs}({lang})")
            elif ("D3", lv) not in H_ONLY and lv not in _tags(p, m, g, "D3"):
                miss.append(f"D3:{lv}")
        for lang in langs:
            for c in BASE_CLIENTS:
                if c not in clients_of(p, m, g, lang):
                    miss.append(f"D6:{c}({lang})")
            for c in WEBMAIL.get(lang, []):
                if c not in _tags(p, m, g, "D6"):
                    miss.append(f"D6:{c}")
            if not any(t["lang"] == lang for (gg, _r), t in p.items() if gg == g):
                miss.append(f"D7:{lang} has no P row")
            if not any(
                t["lang"] == lang and r in REPLY_ROWS for (gg, r), t in p.items() if gg == g
            ):
                miss.append(f"D7:{lang} has no P reply row")
        for lv in [
            "outlook-separator",
            "outlook-underscore",
            "outlook-owa-divRplyFwdMsg",
            "outlook-word-html",
        ]:
            if lv not in _tags(p, m, g, "D6"):
                miss.append(f"D6:{lv}")
        if miss:
            empty[g] = miss
    return empty


def compute() -> dict[str, Any]:
    p = p_table()
    m = m_table(p)
    n_p = len(p_rows("en"))
    cpg = sum(P_CHILDREN.values())
    m_rows = {g: len(m[g]) for g in GROUPS}
    m_files = {
        g: sum(int(t.get("files", 1)) + (1 if t.get("reply") else 0) for _n, t in m[g])
        for g in GROUPS
    }
    for lang, rs in OTHER_SPLIT.items():
        assert any(r in ATTACHMENT_FREE for r in rs), (
            f"Other language {lang} has no attachment-free row"
        )
        assert any(r in REPLY_ROWS for r in rs), f"Other language {lang} has no reply row"
    return {
        "P.rows_per_group": n_p,
        "P.total": n_p * len(GROUPS),
        "P.attachment_free_rows_per_group": ATTACHMENT_FREE,
        "P.children_per_group_distinct": cpg,
        "M.rows_per_group": m_rows,
        "M.rows_total": sum(m_rows.values()),
        "M.files_per_group_planned": m_files,
        "M.files_total_planned": sum(m_files.values()),
        "M.rows": {g: [n for n, _t in m[g]] for g in GROUPS},
        "levels_total": sum(len(v) for v in LEVELS.values()),
        "levels_empty_per_group": empty_levels(p, m),
        "lane.reply_legs_ancestor_present_per_group": {
            g: 5 + sum(1 for _n, t in m[g] if t.get("reply")) for g in GROUPS
        },
        **selection_keys(),
    }


def selection_keys() -> dict[str, Any]:
    """The selection rows' figures (R-142-72, R-142-88), derived from SELECTION, P_CHILDREN and GROUPS."""
    rows = [r for r in SELECTION["rows"] if r in p_rows("en")]
    kids = sum(n for r, n in P_CHILDREN.items() if r in rows)
    groups = [g for g in SELECTION["groups"] if g not in SELECTION["held_groups"]]
    held = [g for g in GROUPS if g not in groups]
    return {
        "Q35.answer": SELECTION["q35_answer"],
        "P.promotable_now": len(rows) * len(groups),
        "P.held_for_D-FMT(en,ru)": len(rows) * len([g for g in held if g in ("en", "ru")]),
        "P.allowance_used_per_group": len(rows),
        "P.children_beside_allowance_per_group": kids,
        "P.children_beside_allowance_total": kids * len(groups),
        "P.group_documents_per_group": len(rows) + kids,
        "P.promotion_precondition": SELECTION["precondition"],
    }


def tags_of_row(group: str, row: str) -> Tags:
    """The declared tags of a P row (``P01``..``P15``) or an M row (its full name) in ``group``."""
    p = p_table()
    if (group, row) in p:
        return p[(group, row)]
    for name, t in m_table(p)[group]:
        if name == row or name.split(" ", 1)[0] == row:
            return t
    raise KeyError((group, row))
