"""Passwords and keys out of what a test run prints (OI-1398).

``Masker.mask`` writes ``user:***@`` for the password of any URL, ``***`` for a known secret value of ``MIN_ALONE``
characters or more wherever it stands, and ``***`` for a shorter one only in a password's place. The known values are
read ONCE (``known_secrets``): /etc/km/env, the personal owner file and the process environment. ``install_pytest``
puts it on everything a pytest run reports; both suites' conftest.py call it.

pytest is imported only inside ``install_pytest``: nothing in production imports it.
NOT reached: a secret under ``MIN_ALONE`` characters printed by itself; ``-s`` output; a conftest that fails to import;
``pytest.exit`` before the session starts (pytest writes that one itself); test ids; a value the test itself cut in two.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import quote, unquote

PLUGIN_NAME = "km-secretmask"
#: A shorter value is masked only in a password's place (``password=...``, ``:value@``; any URL's password by its
#: form): it can be a word, and blanked everywhere it would take the sentences the gate counts with it.
MIN_ALONE = 16

_URL = re.compile(r"""([A-Za-z][A-Za-z0-9+.-]{0,30}://[^\s/:@'"]*):[^\s/'"]*@""")
_QUERY = re.compile(r"""([?&]password=)[^&\s'"]+""")
_URL_PASSWORD = re.compile(r"""://[^\s/:@'"]*:([^\s/'"]*)@""")
_SECRET_NAME = re.compile(r"(API_KEY|_KEY_KM_\w+|PASSWORD|PASSWD|SECRET|TOKEN)$")
_ENV_FILES = ("/etc/km/env", "/etc/km/personal-maint.env")


def known_secrets(environs: Iterable[Mapping[str, str]] | None = None) -> set[str]:
    """Key values and URL passwords (as written and percent-decoded) of the env files and this process."""
    if environs is None:
        from km.common.config import _parse_env_file

        read: list[Mapping[str, str]] = [os.environ]
        for path in _ENV_FILES:
            try:
                read.append(_parse_env_file(Path(path)))
            except (OSError, ValueError):
                pass
        environs = read
    found: set[str] = set()
    for env in environs:
        for name, value in list(env.items()):
            if _SECRET_NAME.search(name):
                found.add(value)
            for password in _URL_PASSWORD.findall(value):
                found.update((password, unquote(password), quote(unquote(password), safe="")))
    # also as repr() writes it inside quotes
    found |= {repr(value)[1:-1] for value in found}
    return {value for value in found if value.strip("*")}


class Masker:
    def __init__(self, secrets: Iterable[str]) -> None:
        ordered = sorted(set(secrets), key=len, reverse=True)
        # A value under 16 characters can be a word, a name or a number: it is masked only in a password's place.
        # Blanked everywhere it would hide ordinary text, and the known text around the gap would tell the secret.
        long = [re.escape(s) for s in ordered if len(s) >= MIN_ALONE]
        short = "|".join(re.escape(s) for s in ordered if len(s) < MIN_ALONE)
        self._alone = re.compile("|".join(long)) if long else None
        self._placed = (
            re.compile(
                rf"""(?i:(passw(?:or)?d['"]?\s*[=:]\s*['"]?))(?:{short})(?!\w)|(?<=:)(?:{short})(?=@)"""
            )
            if short
            else None
        )

    def mask(self, text: str) -> str:
        if "://" in text:
            text = _URL.sub(r"\1:***@", text)
        if "password=" in text:
            text = _QUERY.sub(r"\1***", text)
        if self._alone is not None:
            text = self._alone.sub("***", text)
        if self._placed is not None:
            text = self._placed.sub(lambda m: (m[1] or "") + "***", text)
        return text

    def walk(self, obj: object, seen: set[int] | None = None) -> object:
        """``obj`` masked: strings, lists, tuples, dicts, and pytest's own repr objects (changed IN PLACE, so junit
        and the short summary still find ``reprcrash.message``)."""
        if isinstance(obj, str):
            return self.mask(obj)
        seen = set() if seen is None else seen
        if isinstance(obj, list):
            return [self.walk(item, seen) for item in obj]
        if type(obj) is tuple:
            return tuple(self.walk(item, seen) for item in obj)
        if isinstance(obj, dict):
            return {key: self.walk(value, seen) for key, value in obj.items()}
        if (
            type(obj).__module__.startswith("_pytest.")
            and hasattr(obj, "__dict__")
            and id(obj) not in seen
        ):
            seen.add(id(obj))
            for name, value in list(vars(obj).items()):
                object.__setattr__(obj, name, self.walk(value, seen))
        return obj


def install_pytest(config: object) -> None:
    """Mask everything this run reports. ``-p no:km-secretmask`` turns it off."""
    pm = getattr(config, "pluginmanager", None)  # the conftest-guard tests pass a stand-in config
    if pm is None or pm.has_plugin(PLUGIN_NAME) or pm.is_blocked(PLUGIN_NAME):
        return

    import pytest
    from _pytest._io import saferepr
    from _pytest.assertion import truncate, util

    masker = Masker(known_secrets())

    # pytest CUTS long values (the middle of a repr, the common head of a diff, the tail of an explanation); a cut
    # password no longer matches, so these three mask before pytest cuts.
    ellipsize, repr_str = saferepr._ellipsize, saferepr.SafeRepr.repr_str
    diff_text, shorten = util._diff_text, truncate.truncate_if_required

    def masked_ellipsize(s, maxsize):
        return ellipsize(masker.mask(s), maxsize)

    def masked_repr_str(self, x, level):
        return repr_str(self, masker.mask(x), level)

    def masked_diff_text(left, right, *args, **kwargs):
        return diff_text(masker.mask(left), masker.mask(right), *args, **kwargs)

    def masked_shorten(explanation, item):
        return shorten([masker.mask(line) for line in explanation], item)

    patches = (
        (saferepr, "_ellipsize", ellipsize, masked_ellipsize),
        (saferepr.SafeRepr, "repr_str", repr_str, masked_repr_str),
        (util, "_diff_text", diff_text, masked_diff_text),
        (truncate, "truncate_if_required", shorten, masked_shorten),
    )

    class Plugin:
        def _report(self, report) -> None:
            for name in ("longrepr", "sections", "user_properties", "wasxfail"):
                value = getattr(report, name, None)
                if value:
                    setattr(report, name, masker.walk(value))

        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_logreport(self, report):
            self._report(report)

        @pytest.hookimpl(tryfirst=True)
        def pytest_collectreport(self, report):
            self._report(report)

        @pytest.hookimpl(tryfirst=True)
        def pytest_internalerror(self, excrepr):
            masker.walk(excrepr)

        @pytest.hookimpl(tryfirst=True)
        def pytest_keyboard_interrupt(self, excinfo):  # Ctrl-C and pytest.exit()
            excinfo.value.args = masker.walk(excinfo.value.args)
            if hasattr(excinfo.value, "msg"):
                excinfo.value.msg = masker.walk(excinfo.value.msg)

        @pytest.hookimpl(tryfirst=True)
        def pytest_warning_recorded(self, warning_message):
            said = str(warning_message.message)
            if masker.mask(said) != said:
                warning_message.message = masker.mask(
                    said
                )  # shown with str(); a category may need more arguments

        def pytest_unconfigure(self):
            for owner, name, original, _ in patches:
                setattr(owner, name, original)

    for owner, name, _, masked in patches:
        setattr(owner, name, masked)
    pm.register(Plugin(), PLUGIN_NAME)
