# Pinned pre-registrations — W8-4 step 5 (zh rehearsal)

| file | tag | commit | sha256 at the pin |
|---|---|---|---|
| `PREREG-b3-zh.md` | `w8-4-pin-b3-zh-prereg` | `15c7a19f` | `c475adfcc88290a52a3264475098de3388f88b25362a8a1b8eb89472d87c44a7` |
| `PREREG-b3-zh.md` (Rev 3, ablation §7) | `w8-4-pin-b3-zh-prereg-rev3` | `51962b72` | `2d61fb4e89507fb8b710ac07c21c0458105ce210bb749ff922affe2294e35291` |

## Erratum 2026-09-22 (session 103, row 4a) — the pack's PATH moved; the pin is unchanged

The pinned PREREG's §4 rows name `eval/gold/extraction/zh-pack/passages-zh.jsonl` and
`eval/gold/extraction/zh-pack/alignment.jsonl` with their sha256. Row 4a MOVED the files (`git mv`, bytes
unchanged): the passages to `eval/gold/extraction/passages-zh.jsonl` (now a top-level suite file) and the
alignment table to `eval/packs/zh-b3/alignment.jsonl`. The PREREG is NOT edited — `km-eval run --prereg`
refuses a file changed since its tag — and its §6.1 already governs: the pack is frozen BY SHA256, not by
path. This paragraph is a pointer to §6.1, not a new rule. The suite `content_hash` moved from the pre-zh
`8267ae902f6a736b4980e69be863a3e3f807cc3e649dfa141da09ac608da6808` (392 items) to the value
`eval/gold/extraction/manifest.json` carries after `km-eval hash --write` (476 items, seven zh cells); every
citation of the old value is the PRE-zh hash. The B3 throwaway-root builder
`scripts/session-102/e6_zh_gold_root.sh` reads the new path.
