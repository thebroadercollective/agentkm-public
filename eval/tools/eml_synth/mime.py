"""Deterministic MIME writer and the generator's OWN recipe decoder (DESIGN Rev 6 3.2, 3.6).

The writer emits bytes itself (LF line endings, seeded boundaries and Message-IDs), so every byte is the seed's and
a hostile case can break any byte rule on purpose. The decoder used by the self-check does NOT use the standard
library's email parser (which km's parse_eml uses): it splits the wire by the recorded boundaries and decodes the
recorded transfer encoding and charset with quopri/base64 and str.decode, so a defect shared with the system's
decoder cannot hide (the review's "self-check that shares the system's decoder")."""

from __future__ import annotations

import base64
import email.charset
import email.header
import email.utils
import quopri
import re
import urllib.parse
from dataclasses import dataclass, field


class MimeRefused(ValueError):
    """The writer refuses bytes that break a rule it was not told to break."""


@dataclass
class Leaf:
    content_type: str
    payload: bytes  # the DECODED payload bytes (already in the part's charset for text)
    cte: str  # 7bit | 8bit | quoted-printable | base64
    params: dict[str, str] = field(default_factory=dict)
    headers: list[tuple[str, str]] = field(
        default_factory=list
    )  # extra raw header lines (already encoded)


@dataclass
class Multi:
    subtype: str
    parts: list[Leaf | Multi]
    boundary: str
    params: dict[str, str] = field(default_factory=dict)
    headers: list[tuple[str, str]] = field(default_factory=list)


Part = Leaf | Multi


def encode_word(text: str, how: str = "B", charset: str = "utf-8") -> str:
    """RFC 2047 encoded words for a header value (B or Q); ASCII text is returned as is."""
    if text.isascii():
        return text
    cs = email.charset.Charset(charset)
    cs.header_encoding = email.charset.BASE64 if how == "B" else email.charset.QP
    return email.header.Header(text, cs, maxlinelen=76).encode()


def address(name: str, addr: str, how: str = "B") -> str:
    if name.isascii():
        return email.utils.formataddr((name, addr))
    return f"{encode_word(name, how)} <{addr}>"


def rfc2231_filename(name: str, *, force: bool = False) -> str:
    """A Content-Disposition filename parameter: RFC 2231 for a non-ASCII name, or always when ``force`` (a row that
    declares the 2231-filename level writes it whatever the name, REVIEW-r1 M-2)."""
    if name.isascii() and not force:
        return f'filename="{name}"'
    return "filename*=utf-8''" + urllib.parse.quote(name, safe="")


def _cte_bytes(payload: bytes, cte: str) -> bytes:
    if cte == "base64":
        return base64.encodebytes(payload)
    if cte == "quoted-printable":
        out = quopri.encodestring(payload)
        return out if out.endswith(b"\n") else out + b"\n"
    if cte == "7bit":
        if not payload.isascii():
            raise MimeRefused("7bit only for an all-ASCII body (3.3)")
    elif cte != "8bit":
        raise MimeRefused(f"unknown transfer encoding {cte}")
    if any(len(line) > 998 for line in payload.split(b"\n")):
        raise MimeRefused("a wire line over 998 bytes")
    return payload if payload.endswith(b"\n") else payload + b"\n"


def _ct_line(ct: str, params: dict[str, str]) -> str:
    ps = "".join(f'; {k}="{v}"' if k == "boundary" else f"; {k}={v}" for k, v in params.items())
    return f"Content-Type: {ct}{ps}"


def render_part(p: Part) -> bytes:
    lines: list[str] = []
    if isinstance(p, Leaf):
        lines.append(_ct_line(p.content_type, p.params))
        lines.append(f"Content-Transfer-Encoding: {p.cte}")
        lines += [f"{k}: {v}" for k, v in p.headers]
        return ("\n".join(lines) + "\n\n").encode("ascii") + _cte_bytes(p.payload, p.cte)
    lines.append(_ct_line(f"multipart/{p.subtype}", {**p.params, "boundary": p.boundary}))
    lines += [f"{k}: {v}" for k, v in p.headers]
    body = b""
    for child in p.parts:
        # the LF before each delimiter belongs to the delimiter (RFC 2046 5.1.1), so a part's own final LF survives
        body += f"--{p.boundary}\n".encode("ascii") + render_part(child) + b"\n"
    body += f"--{p.boundary}--\n".encode("ascii")
    return ("\n".join(lines) + "\n\n").encode("ascii") + body


def render_message(headers: list[tuple[str, str]], body: Part) -> bytes:
    for k, v in headers:
        if not (k + v).isascii():
            raise MimeRefused(f"raw 8-bit header {k} (encode it, 3.7)")
    top = "\n".join(f"{k}: {v}" for k, v in headers) + "\nMIME-Version: 1.0\n"
    return top.encode("ascii") + render_part(body)


# ---------------------------------------------------------------- the generator's own decoder
def _split_head(raw: bytes) -> tuple[bytes, bytes]:
    i = raw.find(b"\n\n")
    if i < 0:
        raise ValueError("no header/body separator")
    return raw[:i], raw[i + 2 :]


def leaf_at(raw: bytes, path: list[int], boundaries: list[str]) -> bytes:
    """The raw bytes (headers + encoded body) of the leaf at ``path`` (child indices), walking the RECORDED
    boundaries (one per multipart level on the path)."""
    _head, body = _split_head(raw)
    cur = raw if not path else body
    for depth, idx in enumerate(path):
        b = boundaries[depth].encode("ascii")
        whole = b"\n" + cur
        end = whole.find(b"\n--" + b + b"--")
        if end >= 0:
            whole = whole[:end]
        parts = whole.split(b"\n--" + b + b"\n")[1:]
        cur = parts[idx]
        if depth + 1 < len(path):
            cur = _split_head(cur)[1]
    return cur


def decode_leaf(leaf_raw: bytes, cte: str, charset: str | None) -> bytes | str:
    _head, body = _split_head(leaf_raw)
    if cte == "base64":
        data = base64.b64decode(body)
    elif cte == "quoted-printable":
        data = quopri.decodestring(body)
    else:
        data = body
    if charset is None:
        return data
    text = data.decode(charset)  # strict
    return text


# ---------------------------------------------------------------- the generator's own reader of what the FILE declares
# (REVIEW-r1 M-1: the self-check reads each part's own header lines and the written message headers with this reader,
# never with the standard library's email parser, so a wrong label or header is a generator defect found before any
# system reading.)
@dataclass
class OwnPart:
    """One MIME part as the file declares it: ``path`` is the child index at each multipart level (a message/rfc822
    part's inner message continues the path with index 0)."""

    path: list[int]
    headers: list[tuple[str, str]]
    content_type: str
    params: dict[str, str]
    cte: str
    body: bytes  # the part's ENCODED body bytes
    multipart: bool = False


def parse_header_lines(head: bytes) -> list[tuple[str, str]]:
    """Unfolded (name, value) pairs of a header block; a folded continuation joins with one space."""
    out: list[tuple[str, str]] = []
    for line in head.decode("ascii").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] = (out[-1][0], out[-1][1] + " " + line.strip())
        elif line:
            k, _sep, v = line.partition(":")
            out.append((k.strip(), v.strip()))
    return out


def header_value(headers: list[tuple[str, str]], name: str) -> str | None:
    for k, v in headers:
        if k.lower() == name.lower():
            return v
    return None


def split_params(value: str) -> tuple[str, dict[str, str]]:
    """``type/sub; a=b; c="d"`` as (lower-cased type, {lower-cased name: value without its quotes})."""
    items = [x.strip() for x in value.split(";")]
    params: dict[str, str] = {}
    for it in items[1:]:
        if "=" in it:
            k, _eq, v = it.partition("=")
            params[k.strip().lower()] = v.strip().strip('"')
    return items[0].lower(), params


def own_walk(raw: bytes, path: list[int] | None = None) -> list[OwnPart]:
    """Every part of ``raw`` in document order, split by the boundaries the FILE declares (not the recorded ones)."""
    path = path or []
    head, body = _split_head(raw)
    hs = parse_header_lines(head)
    ct, params = split_params(header_value(hs, "Content-Type") or "text/plain")
    cte = (header_value(hs, "Content-Transfer-Encoding") or "7bit").lower()
    out = [OwnPart(path, hs, ct, params, cte, body, ct.startswith("multipart/"))]
    if ct.startswith("multipart/"):
        b = params["boundary"].encode("ascii")
        whole = b"\n" + body
        end = whole.find(b"\n--" + b + b"--")
        if end >= 0:
            whole = whole[:end]
        for i, chunk in enumerate(whole.split(b"\n--" + b + b"\n")[1:]):
            out += own_walk(chunk, [*path, i])
    elif ct == "message/rfc822":
        out += own_walk(body, [*path, 0])
    return out


def own_payload(p: OwnPart) -> bytes:
    if p.cte == "base64":
        return base64.b64decode(p.body)
    if p.cte == "quoted-printable":
        return quopri.decodestring(p.body)
    return p.body


def own_text(p: OwnPart) -> str:
    """A text part's payload decoded with the charset its OWN header declares (strict)."""
    return own_payload(p).decode(p.params.get("charset", "us-ascii"))


def own_filename(p: OwnPart) -> str | None:
    """The filename a part declares (the RFC 2231 form or a plain quoted one), read without the email package."""
    cd = header_value(p.headers, "Content-Disposition") or ""
    _d, params = split_params(cd)
    if "filename*" in params:
        cs, _lang, val = params["filename*"].split("'", 2)
        return urllib.parse.unquote(val, encoding=cs or "utf-8", errors="strict")
    return params.get("filename")


_EW = re.compile(r"=\?([^?]+)\?([bBqQ])\?([^?]*)\?=")


def decode_2047(value: str) -> str:
    """RFC 2047 encoded words decoded by the generator itself; whitespace BETWEEN two adjacent encoded words is
    dropped (RFC 2047 6.2), other text kept as written. Strict: a wrong charset label raises."""
    out: list[str] = []
    pos = 0
    prev_end = -1
    for m in _EW.finditer(value):
        gap = value[pos : m.start()]
        if not (prev_end == pos and gap.strip() == ""):
            out.append(gap)
        cs, enc, txt = m.group(1), m.group(2).upper(), m.group(3)
        if enc == "B":
            data = base64.b64decode(txt)
        else:
            data = quopri.decodestring(txt.replace("_", " ").encode("ascii"), header=True)
        out.append(data.decode(cs))
        pos = prev_end = m.end()
    out.append(value[pos:])
    return "".join(out)


def split_address(value: str) -> tuple[str, str]:
    """``display <addr>`` as (decoded display name, address); a bare address gives ("", addr)."""
    m = re.fullmatch(r"\s*(.*?)\s*<([^<>]+)>\s*", value)
    if not m:
        return "", value.strip()
    name = m.group(1)
    if len(name) >= 2 and name[0] == name[-1] == '"':
        name = name[1:-1]
    return decode_2047(name), m.group(2)


def split_address_list(value: str) -> list[tuple[str, str]]:
    """A To line of one or more ``display <addr>`` items separated by commas outside angle brackets and quotes."""
    items: list[str] = []
    cur, depth, quoted = "", 0, False
    for ch in value:
        if ch == '"':
            quoted = not quoted
        elif ch == "<" and not quoted:
            depth += 1
        elif ch == ">" and not quoted:
            depth -= 1
        if ch == "," and depth == 0 and not quoted:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [split_address(x) for x in items if x.strip()]
