"""THE NEW WAYS OF ASKING THE LINK DECIDER (LINKPERF stage 1: owner R-147-295 S1-4; DESIGN-LINKPERF r2.1 3 B and 6). Each is
its own km.toml switch under [graph.link], OFF at landing; while all are off nothing here is on any request's path and the
link plane sends today's requests byte for byte (tests/unit/graph/link/test_asking_off_golden.py).

  reply = "compact"  B7 (+ B4): one short line a pair (``<id> <verdict> <confidence>``; the hypernym re-ask puts its relation
                     before the verdict), no free-text reason. The line is turned back into the JSON rows the plane's own
                     parser reads; a line that is not exactly that, a duplicate id, a confidence that is no number in
                     [0, 1]: that pair was NOT HEARD (never a DIFFERENT): it takes the plane's one singleton retry and then
                     stays open, as an unreadable JSON row does today.
  sides = "once"     B6: a pass-1 call shows each record once ('records', by a short label) and its pairs by label
                     ('pairs'); the batches keep an anchor's candidates together where they fit. The swapped and the
                     containment re-asks stay one pair a call, laid out as today (design 3 B, R6).
  group = true       B5: after a round, a group of wholes joined by verified, joinable SAMEs (3 to :data:`GROUP_MAX`) is
                     asked ONE question, twice: is each record the same thing as every other? Only a group in which every
                     record is a heard, unanimous, confident MERGE in every look is confirmed; anything else falls back to
                     today's rounds. A confirmed group answers the later rounds' pairs INSIDE it, after the vetoes, a
                     person's records and a recorded DIFFERENT against a member were asked as today (km.graph.link.plan),
                     and the commit asks them all again under the locks. No join is made by closure: each joined whole has
                     the model's answer about that whole.
  pack = "compact"   B3: the same evidence, compact JSON, a short per-call label for each document hash, empty fields left
                     out.

THE LINK SHA (design 6). Any switch on adds :func:`Asking.sha_part` to the link scoring sha: the switches and every text a
request carries that today's does not. A cell's gate row pins the old sha, so under it the new asking applies nothing and
forms no joins: a cell lit for the new asking needs its own certificate (INV.03a, INV.04).

LINK-ONLY SEAMS (design 6 (i)). Nothing in km.claims.adjudication changes: the batch scorer, the swap verifier and the
parser are called as they are, through a pass-local client (:class:`Adapter`) that re-renders the request the plane built
and hands the plane's parser its usual JSON rows. Every request still bypasses the response cache."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from km.claims.adjudication.packs import _VERDICT_ALIASES, parse_batch_decisions, replicate_from_row
from km.claims.adjudication.verdict import (
    ACTION_MERGE,
    ACTION_REJECT,
    DecisionRecord,
    ReplicateVerdict,
)
from km.graph.contract.levers import GraphLevers
from km.graph.errors import ContractViolation
from km.graph.link.without_facts import AGREE_RULE, agree

__all__ = [
    "ASKING_VERSION",
    "GROUP_MAX",
    "GROUP_PROMPT_FILE",
    "Adapter",
    "Asking",
    "anchor_units",
    "anchors_of",
    "compact_reply",
    "group_prompt",
    "lines_to_rows",
]

#: Part of the link sha whenever a switch is on: a change of how any of these asks is another plane.
#: link-asking-4: only where the request SHOWS one pair, not where it shows eight and asks for one (:class:`SecondLook`)
#: link-asking-3: a one-pair call's one line is that pair's, whatever label it gives it, or none (:func:`lines_to_rows`)
#: link-asking-2: a group record shows fragment_name only when it is true (REVIEW-FABLE-PROMPTS r2 L2)
ASKING_VERSION: Final = "link-asking-4"
#: The largest group one confirmation question shows (a larger one keeps today's rounds).
GROUP_MAX: Final = 8
#: The group question's system prompt, repo-relative; its CONTENT is in the sha.
GROUP_PROMPT_FILE: Final = "prompts/link/group-confirm-v2.md"

_REPO_ROOT = Path(__file__).resolve().parents[4]

#: Today's reply sentence, in each of the three link prompts and the group prompt; the compact reply replaces exactly it.
_JSON_REPLY_RE = re.compile(
    r"Reply with a JSON array ONLY, one object per input id: \[\{.*?\}\]", re.DOTALL
)
#: How a reader tells the compact reply's request (and the containment re-ask's form of it) from today's.
COMPACT_MARKER: Final = "ONE LINE per input id"
RELATION_MARKER: Final = "then the relation"
#: No example line: a number in the prompt would anchor the confidence every bar reads (REVIEW-FABLE-PROMPTS-r1 P2 a).
COMPACT_REPLY: Final = (
    "Reply with ONE LINE per input id and nothing else. Each line holds three fields separated by single spaces: first "
    "the id exactly as given (no brackets, no quotes, no colon), then the verdict (one of merge, reject, abstain), then "
    "the confidence as a number from 0.0 to 1.0 written with a decimal point, not a comma. No reason, no other text."
)
COMPACT_RELATION_REPLY: Final = (
    "Reply with ONE LINE per input id and nothing else. Each line holds four fields separated by single spaces: first "
    "the id exactly as given (no brackets, no quotes, no colon), then the relation (one of same, variant, subset, "
    "different), then the verdict (one of merge, reject, abstain), then the confidence as a number from 0.0 to 1.0 "
    "written with a decimal point, not a comma. No reason, no other text."
)
SIDES_ONCE_ADDENDUM: Final = (
    "\nTHE INPUT IS AN OBJECT: 'records' holds each record under a short label (r1, r2, ...); 'pairs' lists the pairs "
    "to judge, each with its own 'id', naming its 'left' and its 'right' record by label, with its own 'features' and "
    "'code_evidence'. Inside a pair, 'left' and 'right' (in its 'features', such as fragment_name, and in its "
    "'code_evidence', such as left_name and right_name) mean THAT pair's left and right record. Answer once per pair, by "
    "the pair's 'id'; never by a record label. Judge every pair on its own evidence: a record may appear in several "
    "pairs, and one pair's answer never depends on another's. The candidates of one record are not rivals: none, one "
    "or several of them may be the same thing as it."
)
#: said only with [graph.link].evidence = "located" (R-147-343), where a passage carries this field for the file name
EVIDENCE_ADDENDUM: Final = "\nA passage's 'document' is how the document it stands in begins."
#: [graph.link].second_look = "unsure" (R-147-341): a first look at or over this, merge or reject, is not looked at again. Of
#: 180,980 such pairs of the ingest of 20 December the second look changed 20 (14 rejects, 6 merges, all to UNSURE).
SURE_LOOK: Final = 0.97
#: [graph.link].short = "vectors" (R-147-341): the short first question's text, repo-relative; its CONTENT is in the sha
SHORT_PROMPT_FILE: Final = "prompts/link/link-short-v1.md"
#: ... how sure a "different" must be to set a pair aside, the pairs a request, and how much of a side is shown (names, letters
#: of its description, letters of one passage). Chosen on one half of the ingest of 20 December, read on the other: of 158
#: joins of this kind it set aside 1 and 0 in two runs, of the different pairs 96 in 100.
SHORT_SURE: Final = 0.95
SHORT_SIZE: Final = 24
SHORT_SHOWN: Final = (5, 200, 300)
#: ... and what code sees of a pair that keeps it off the short road: what the two share, and what the store says of both
#: ("X changed its name to Y" stands in ONE passage that names them: the short question ended it 4 times in 6)
SHORT_SHARES: Final = (
    "name_equal", "translit_variant_hit", "alias_intersection", "identifier_identity",
    "identifier_overlap_unverified", "fragment_name",
)  # fmt: skip
SHORT_SAID_OF_BOTH: Final = ("statement", "passages_naming_both", "related_to_both")
#: [graph.link].first_without_claims (R-147-341): what of a side the first pass shows as an empty list. The claims are 39
#: letters in 100 of a full question; the re-asks of a merge show them all. The prompt does not say that they are left out:
#: read with such a sentence, two right joins of 58 more fell just under the merge line.
FIRST_WITHOUT: Final = ("claims",)
#: After the same request, so that the engine has read all but this line before.
SECOND_LOOK_LINE: Final = "\nTHIS TIME answer ONLY for these ids: "
#: What an empty field says in the compact pack.
EMPTY: Final = "none"
PACK_ADDENDUM: Final = (
    "\nA document is named by its file name and by a short label (d1, d2, ...) that holds within this request only. A "
    'field that says "none" is empty.'
)

#: The verdict words today's JSON reader folds (km.claims.adjudication.packs._VERDICT_ALIASES), folded here too so a
#: compact line is heard exactly when a JSON row would be (REVIEW-FABLE-PROMPTS-r1 P2 b).
_VERDICTS: Final = dict(_VERDICT_ALIASES)
_RELATIONS: Final = frozenset({"same", "variant", "subset", "different"})


def _text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_group_prompt() -> str:
    return (_REPO_ROOT / GROUP_PROMPT_FILE).read_text(encoding="utf-8")


@dataclass(frozen=True)
class Asking:
    """Which of the new ways of asking are on (km.toml [graph.link]; :meth:`GraphLevers.asking`)."""

    switches: Mapping[str, str] = field(default_factory=dict)
    #: the group question's text, READ ONCE where the serve is configured: the text sent is the text the sha names
    group_text: str = ""
    #: the short first question's, read once as well
    short_text: str = ""

    @classmethod
    def of(cls, levers: GraphLevers) -> Asking:
        switches = dict(sorted(levers.asking().items()))
        return cls(
            switches,
            read_group_prompt() if switches.get("group") == "confirm" else "",
            (_REPO_ROOT / SHORT_PROMPT_FILE).read_text(encoding="utf-8")
            if "short" in switches
            else "",
        )

    @property
    def on(self) -> bool:
        return bool(self.switches)

    @property
    def compact_reply(self) -> bool:
        return self.switches.get("reply") == "compact"

    @property
    def sides_once(self) -> bool:
        return self.switches.get("sides") == "once"

    @property
    def group(self) -> bool:
        return self.switches.get("group") == "confirm"

    @property
    def compact_pack(self) -> bool:
        return self.switches.get("pack") == "compact"

    @property
    def located(self) -> bool:
        """The evidence shown is the "located" one (km.graph.link.packs builds it, before any request)."""
        return self.switches.get("evidence") == "located"

    @property
    def second_look(self) -> str | None:
        """``None``: today's, every pair twice. "unsure" asks for the unsure ones by name, with one more line; "repeat" sends
        the same request word for word and reads the unsure ones of it."""
        return self.switches.get("second_look")

    @property
    def short(self) -> bool:
        return self.switches.get("short") == "vectors"

    def first_without_claims(self, pack: Any) -> bool:
        """Is this pair asked first without its claims? Only where EVERY cell its rows fall in is listed: a row of another
        language joined to one side, or a pack that does not say its cells, keeps them (the stricter cell decides). Not
        where the plan asks for them (``with_facts``), nor where the claims shown agree in something
        (:mod:`km.graph.link.without_facts`); a pair that has none is today's request."""
        cells = pack.extra.get("cells") or ("",)
        listed = set(self.switches.get("first_without_claims", "").split(",")) - {""}
        if not set(cells) <= listed or pack.extra.get("with_facts"):
            return False
        a, b = pack.left.claims, pack.right.claims
        return bool(a or b) and not agree(a, b)

    def spares_the_swap(self, record: DecisionRecord, cell: str) -> bool:
        """A SAME of a spared cell that every look gave at :data:`SURE_LOOK` or more (:attr:`GraphLevers.link_swap_spared`)."""
        cells = self.switches.get("swap_spared", "").split(",")
        return cell in cells and all(
            r.action == ACTION_MERGE and sure_look(r) for r in record.replicates
        )

    def sha_part(self) -> dict[str, Any] | None:
        """What the link sha adds for these switches; ``None`` while all are off (today's sha)."""
        if not self.on:
            return None
        texts: dict[str, str] = {}
        if self.compact_reply:
            texts["reply"] = _text_sha(COMPACT_REPLY + "\n" + COMPACT_RELATION_REPLY)
        if self.sides_once:
            texts["sides"] = _text_sha(SIDES_ONCE_ADDENDUM)
        if self.compact_pack:
            texts["pack"] = _text_sha(PACK_ADDENDUM)
        if self.located:
            texts["evidence"] = _text_sha(EVIDENCE_ADDENDUM)
        if "swap_spared" in self.switches:
            texts["swap_spared"] = _text_sha(f"{SURE_LOOK}")
        if self.second_look:
            line = SECOND_LOOK_LINE if self.second_look == "unsure" else ""
            texts["second_look"] = _text_sha(f"{SURE_LOOK}{line}")
        if self.short:
            texts["short"] = _text_sha(
                f"{self.short_text}|{SHORT_SURE}|{SHORT_SIZE}|{SHORT_SHOWN}|{SHORT_SHARES}|{SHORT_SAID_OF_BOTH}"
            )
        if "first_without_claims" in self.switches:
            texts["first_without_claims"] = _text_sha(f"{FIRST_WITHOUT}|{AGREE_RULE}")
        if self.group:
            texts["group"] = _text_sha(self.group_system_prompt())
        return {
            "version": ASKING_VERSION,
            "switches": dict(self.switches),
            "texts": texts,
            **({"group_max": GROUP_MAX} if self.group else {}),
        }

    # ------------------------------------------------------------------------------------------------------ the prompts

    def system_prompt(self, prompt: str, *, first: bool) -> str:
        """A link prompt as this asking sends it. ``first``: pass 1 (the only pass laid out with sides once)."""
        if not self.on or not prompt:
            return prompt
        out = compact_reply(prompt) if self.compact_reply else prompt
        if first and self.sides_once:
            out += SIDES_ONCE_ADDENDUM
        if self.compact_pack:
            out += PACK_ADDENDUM
        if self.located:
            out += EVIDENCE_ADDENDUM
        return out

    def group_system_prompt(self) -> str:
        prompt = self.group_text or read_group_prompt()
        if self.compact_reply:
            prompt = compact_reply(prompt)
        if self.compact_pack:
            prompt += PACK_ADDENDUM
        if self.located:
            prompt += EVIDENCE_ADDENDUM
        return prompt

    def client(
        self, llm: Any, *, first: bool, relation: bool = False, bare: Collection[str] = ()
    ) -> Any:
        """The pass-local client of one pass: ``llm`` itself where this pass sends today's request. ``bare``: the pairs of the
        first pass that are shown without their claims (:meth:`first_without_claims`)."""
        sides, second = first and self.sides_once, first and self.second_look
        if not (sides or second or bare or self.compact_reply or self.compact_pack):
            return llm
        adapter = Adapter(
            llm,
            sides_once=sides,
            compact_pack=self.compact_pack,
            compact_reply=self.compact_reply,
            relation=relation,
            bare=bare,
        )
        return SecondLook(adapter, name_them=second == "unsure") if second else adapter


def compact_reply(prompt: str) -> str:
    """The prompt with today's JSON reply sentence replaced by the compact one (relation first where the sentence asks
    for one). A prompt without exactly one such sentence is refused: a reply format the model was never told is no
    format."""
    found = _JSON_REPLY_RE.findall(prompt)
    if len(found) != 1:
        raise ContractViolation(
            f"a link prompt must carry exactly one JSON reply sentence for the compact reply (found {len(found)})"
        )
    line = COMPACT_RELATION_REPLY if '"relation"' in found[0] else COMPACT_REPLY
    return _JSON_REPLY_RE.sub(lambda _m: line, prompt, count=1)


def group_prompt(asking: Asking) -> str:
    return asking.group_system_prompt()


# ------------------------------------------------------------------------------------------------------- the reply


def _cause(tokens: list[str], width: int, sent: set[str], relation: bool) -> str | None:
    """Why one non-blank line is not read, or ``None`` when it is."""
    head = tokens[0] if tokens else ""
    if head not in sent:
        bare = head.strip("[]<>()\"'`*:,.;-")
        return "punctuation" if bare in sent else "foreign_id"
    if len(tokens) != width:
        return "trailing_text" if len(tokens) > width else "too_few_fields"
    if tokens[-2].lower() not in _VERDICTS:
        return "verdict_word"
    if relation and tokens[1].lower() not in _RELATIONS:
        return "relation_word"
    raw = tokens[-1]
    try:
        conf = float(raw)
    except ValueError:
        return (
            "decimal_comma"
            if "," in raw
            else "decimal_separator"
            if any(not c.isascii() for c in raw)
            else "not_a_number"
        )
    if not math.isfinite(conf) or not 0.0 <= conf <= 1.0:
        return "out_of_range"
    return None


_LABEL_RE = re.compile(r"^([prmd])(\d{1,4})$")


def _label_shape(head: str) -> str:
    """The SHAPE of a line's first token that names no sent id (T-1: 107 such lines, nearly all in single-pair re-asks):
    which label family it is, never the token itself (it could be text)."""
    m = _LABEL_RE.match(head.strip("[]<>()\"'`*:,.;-"))
    if m:
        family = {"p": "pair", "r": "record", "m": "member", "d": "document"}[m.group(1)]
        return f"{family}_label_0" if m.group(2) == "0" else f"{family}_label"
    if head.isdigit():
        return "number"
    return "other"


def lines_to_rows(
    raw: str,
    sent_ids: Sequence[str],
    *,
    relation: bool = False,
    causes: Counter[str] | None = None,
    alone: bool = True,
) -> list[dict[str, Any]]:
    """The compact reply read STRICTLY: one row per line that is exactly ``<sent id> [<relation>] <verdict> <conf>``.

    Blank lines and code fences are skipped. Any other line is not read; an id answered on two lines is dropped (both
    lines); a confidence that is not a finite number in [0, 1] drops its line. The verdict word is folded as today's JSON
    reader folds it. What is not read is NOT HEARD: the plane gives it its one singleton retry and then leaves the pair
    open. A call that SHOWED one pair (``alone``) and got ONE line under another label, or under none ("merge 0.97": near
    half of the re-asks on real jobs), is that pair's answer: there is nothing else it could be about. Nothing here ever
    writes a verdict of its own. ``causes``: each unread line's cause and each sent id with no
    line ('missing') or two ('duplicate') are counted there (read by cell: REVIEW-FABLE-PROMPTS-r1 P5 a)."""
    sent = {str(s) for s in sent_ids}
    width = 4 if relation else 3
    seen: dict[str, list[dict[str, Any]]] = {}
    lines = [
        text.split()
        for line in (raw or "").splitlines()
        if (text := line.strip().strip("`").strip()) and text.lower() not in ("json", "text")
    ]
    if alone and len(sent) == len(lines) == 1:
        (line,) = lines
        if _LABEL_RE.match(line[0]):
            lines = [[*sent, *line[1:]]]
        elif len(line) == width - 1:
            lines = [[*sent, *line]]
    for tokens in lines:
        why = _cause(tokens, width, sent, relation)
        if why is not None:
            if causes is not None:
                causes[why] += 1
                if why == "foreign_id":
                    causes[f"foreign_shape.{_label_shape(tokens[0] if tokens else '')}"] += 1
            continue
        row: dict[str, Any] = {"id": tokens[0]}
        if relation:
            row["relation"] = tokens[1].lower()
        row.update(verdict=_VERDICTS[tokens[-2].lower()], confidence=float(tokens[-1]))
        seen.setdefault(tokens[0], []).append(row)
    if causes is not None:
        causes["missing"] += len(sent - set(seen))
        causes["duplicate"] += sum(1 for rows in seen.values() if len(rows) > 1)
    return [rows[0] for rows in seen.values() if len(rows) == 1]


# ------------------------------------------------------------------------------------------------------- the request


def _say_empty(value: Any) -> Any:
    """Every empty field says so in a word. Left out, on a page without white space, an absence is not seen: no passage that
    names both, no shared alias. The model was then sure of more pairs that are two (of 53 known ones 46.7 for 42.0 in its
    first looks; with the word 42.0, for 2 in 100 more tokens; R-147-343)."""
    if isinstance(value, Mapping):
        return {k: _say_empty(v) for k, v in value.items()} if value else EMPTY
    if isinstance(value, list):
        return [_say_empty(v) for v in value] if value else EMPTY
    return EMPTY if value in ("", None) else value


def _label_documents(value: Any, labels: dict[str, str]) -> Any:
    """Every ``doc_sha256`` value replaced by the call's short label, in first-seen order."""
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            if k == "doc_sha256" and isinstance(v, str) and v:
                out[k] = labels.setdefault(v, f"d{len(labels) + 1}")
            else:
                out[k] = _label_documents(v, labels)
        return out
    if isinstance(value, list):
        return [_label_documents(v, labels) for v in value]
    return value


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def render(items: list[dict[str, Any]], *, sides_once: bool, compact_pack: bool) -> str:
    """The user message of one call. ``items`` are the plane's own payloads (Pack.as_model_json), in order."""
    if compact_pack:
        labels: dict[str, str] = {}
        items = [_say_empty(_label_documents(i, labels)) for i in items]
    payload: Any = items
    if sides_once:
        records: dict[str, Any] = {}
        by_canon: dict[str, str] = {}
        pairs = []
        for item in items:
            pair = {"id": item["id"]}
            for side in ("left", "right"):
                canon = _canon(item.get(side))
                label = by_canon.get(canon)
                if label is None:
                    label = by_canon[canon] = f"r{len(by_canon) + 1}"
                    records[label] = item.get(side)
                pair[side] = label
            pair.update({k: v for k, v in item.items() if k not in ("id", "left", "right")})
            pairs.append(pair)
        payload = {"records": records, "pairs": pairs}
    if compact_pack:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=1)


class Adapter:
    """A pass-local client: re-renders the plane's request for the switches on, and returns the plane's parser JSON rows."""

    def __init__(
        self,
        llm: Any,
        *,
        sides_once: bool = False,
        compact_pack: bool = False,
        compact_reply: bool = False,
        relation: bool = False,
        bare: Collection[str] = (),
    ) -> None:
        self._llm = llm
        self.bare = bare
        self.sides_once = sides_once
        self.compact_pack = compact_pack
        self.compact_reply = compact_reply
        self.relation = relation

    def generate(self, messages: list[dict], *, only: Sequence[str] = (), **kw: Any) -> str:
        """``only``: the ids to answer for, of a request sent before (:class:`SecondLook`)."""
        items = json.loads(messages[-1]["content"])
        ids = list(only) or [str(i["id"]) for i in items]
        user = messages[-1]["content"]
        for item in items if self.bare else ():
            for side in ("left", "right") if item["id"] in self.bare else ():
                item[side].update({k: [] for k in FIRST_WITHOUT})
        if self.sides_once or self.compact_pack or self.bare:
            user = render(items, sides_once=self.sides_once, compact_pack=self.compact_pack)
        if only:
            user += SECOND_LOOK_LINE + ", ".join(only)
        raw = self._llm.generate([*messages[:-1], {**messages[-1], "content": user}], **kw)
        if not self.compact_reply:
            return raw
        rows = lines_to_rows(raw, ids, relation=self.relation, alone=len(items) == 1)
        return json.dumps(rows, ensure_ascii=False)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)


class SecondLook:
    """The client of ONE batch's first pass: its second look, the same request again, is asked only for the pairs whose
    first look was not sure (:data:`SURE_LOOK`), and not sent where every one was. What the plane then reads as the second
    look of a sure pair is its first; the record keeps one look for such a pair (km.graph.link.decide).

    ``name_them``: the second request names the unsure ones in a line of its own. That line changes what is said: the two
    looks part over a sure merge 21 to 29 times in 300 to 380 pairs, without it 7 to 16 (R-147-341). Else the request is
    today's, word for word, and what it says of a sure pair is not read."""

    def __init__(self, adapter: Adapter, *, name_them: bool = True) -> None:
        self._adapter = adapter
        self._name_them = name_them
        self._seen: tuple[str, str] | None = None
        #: the pairs whose second look was not asked
        self.once: set[str] = set()

    def generate(self, messages: list[dict], **kw: Any) -> str:
        asked = messages[-1]["content"]
        if self._seen is None:
            raw = self._adapter.generate(messages, **kw)
            self._seen = (asked, raw)
            return raw
        if asked != self._seen[0]:
            return self._adapter.generate(messages, **kw)  # the retry of one that was not heard
        ids = [str(i["id"]) for i in json.loads(asked)]
        rows = parse_batch_decisions(self._seen[1], ids).rows
        unsure = [i for i in ids if not sure_look(replicate_from_row(rows.get(i)))]
        sure = [rows[i] for i in ids if i not in unsure]
        self.once = set(ids) - set(unsure)
        if not unsure:
            return json.dumps(sure, ensure_ascii=False)
        only = unsure if self._name_them else ()
        again = parse_batch_decisions(self._adapter.generate(messages, only=only, **kw), ids).rows
        return json.dumps([*sure, *(again[i] for i in unsure if i in again)], ensure_ascii=False)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)


def short_road(item: Mapping[str, Any]) -> bool:
    """May this pair (the plane's own payload) be asked the short question first? Only the vectors proposed it, code sees
    nothing the two share (no name in any spelling or script, no listed alias, no identifier, no name inside the other), and
    the store holds no passage that names both, no statement about the two and nothing related to both: the short question
    shows none of that, so a pair that has it goes to the full one."""
    evidence = item.get("code_evidence") or {}
    return (
        evidence.get("found_by") == ["g_vec"]
        and not any(item["features"].get(k) for k in SHORT_SHARES)
        and not any(evidence.get(k) for k in SHORT_SAID_OF_BOTH)
    )


def short_payload(items: Sequence[Mapping[str, Any]]) -> str:
    """The user message of one short question; its ids are the request's own (p0, p1, ...)."""
    names, about, passage = SHORT_SHOWN

    def side(s: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "names": list(dict.fromkeys([s["name"], *s["aliases"]]))[:names],
            "type": s["type"],
        }
        if s.get("description"):
            out["about"] = s["description"][:about]
        if s.get("passages"):
            out["passage"] = s["passages"][0]["text"][:passage]
        return out

    pairs = [
        {"id": f"p{n}", "left": side(i["left"]), "right": side(i["right"])}
        for n, i in enumerate(items)
    ]
    return json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))


_SHORT_LINE: Final = re.compile(r"\s*p(\d+)\s+(different|open)\s+(0(?:\.\d+)?|1(?:\.0+)?)\s*")


def short_answers(raw: str, size: int) -> dict[int, float]:
    """{place in the request: how sure} of the pairs called different, read STRICTLY: a line of another form, a place that was
    not asked, or one with two lines says nothing, and the pair goes to the full question."""
    seen: dict[int, list[float | None]] = {}
    for line in (raw or "").splitlines():
        if m := _SHORT_LINE.fullmatch(line):
            seen.setdefault(int(m[1]), []).append(float(m[3]) if m[2] == "different" else None)
    return {n: v[0] for n, v in seen.items() if n < size and len(v) == 1 and v[0] is not None}


def sure_look(look: ReplicateVerdict) -> bool:
    return (
        not look.fallback
        and look.action in (ACTION_MERGE, ACTION_REJECT)
        and look.confidence is not None
        and look.confidence >= SURE_LOOK
    )


# ------------------------------------------------------------------------------------------------------- the batches


def anchors_of(sides: Sequence[tuple[str, str]]) -> list[str]:
    """Each pair's anchor (B6): of its two sides, the one more pairs of the round share (a tie: the left). The plan orders a
    pair's sides by name, so an anchor stands on the right of a pair as often as on the left."""
    seen: dict[str, int] = {}
    for a, b in sides:
        seen[a] = seen.get(a, 0) + 1
        seen[b] = seen.get(b, 0) + 1
    return [a if seen[a] >= seen[b] else b for a, b in sides]


def anchor_units(anchors: Sequence[str], size: int) -> list[list[int]]:
    """Pack indices into calls of at most ``size``, keeping each anchor's pairs together where they fit (B6): the anchors
    in the order they first appear, each one's pairs in their own order; a group goes whole into the current call if it
    fits, else whole into a new one; a group longer than ``size`` is cut."""
    by: dict[str, list[int]] = {}
    for i, a in enumerate(anchors):
        by.setdefault(a, []).append(i)
    runs = list(by.values())
    units: list[list[int]] = []
    for run in runs:
        while len(run) > size:
            units.append(run[:size])
            run = run[size:]
        if units and len(units[-1]) + len(run) <= size:
            units[-1].extend(run)
        else:
            units.append(list(run))
    return units
