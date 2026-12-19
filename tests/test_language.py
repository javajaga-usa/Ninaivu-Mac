"""Ninaivu in English — the family app and the admin console.

The Spectrum edition is in English only (the owner's decision, 2026-12-19):
there is no language to choose, Tamil's translations are gone, and every
switch that used to offer a language draws nothing. The words still go
through `i18n.t()`, and English is still the source, so the guards below keep
the keys honest and a language could come back by adding a locale file.

Most of what can go wrong here is not a bug in a function, it is a page that
says `gallery.empty.title` to somebody's mother, or a locale file that has
drifted away from the template it is supposed to translate. So these read the
markup and the locale files and check they still agree.

The rules being protected:

* English is the *source*. The keys are English sentences, so a missing
  translation falls back to something readable.
* Every key in the page has a translation, and no locale carries strings the
  page no longer has.
* Nothing that is not this application's words — a folder name on disk, a
  product name — is marked for translation at all.

"""

from __future__ import annotations

from js_sources import family_app
import ast
import html
import html.parser
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "ninaivu" / "templates" / "index.html"
#: Every template that is translated: the family app, a shared link, and —
#: since 2026-09-29 — the admin console.
PAGES = (PAGE, ROOT / "ninaivu" / "templates" / "share.html",
         ROOT / "ninaivu" / "templates" / "admin.html")
LOCALES = ROOT / "ninaivu" / "static" / "i18n"
SCRIPT = ROOT / "ninaivu" / "static" / "js" / "i18n.js"
JS = ROOT / "ninaivu" / "static" / "js"


#: Scripts that cannot ask for a translation: a third-party library, and the
#: workers, which run where i18n.js is not loaded.
NOT_OURS = {"leaflet.js", "editor-worker.js", "worker.mjs"}


def scripts() -> list[Path]:
    """Every script the app writes, subfolders included: Sudar lives in
    `ai-playground/` and its `.mjs` modules, which a top-level `*.js` glob
    never read."""
    found = [*JS.rglob("*.js"), *JS.rglob("*.mjs")]
    return sorted(p for p in found if p.name not in NOT_OURS)


def page() -> str:
    """Every translated template, read as one. A shared link is the only page
    somebody outside the household ever sees, so it is translated too."""
    return "\n".join(p.read_text(encoding="utf-8") for p in PAGES)


def locale(code: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))


def rich_keys(source: str) -> list[str]:
    """Every `data-i18n-rich` sentence, as the browser will hand it to
    i18n.js: the attribute is written `&lt;strong&gt;…` so the page stays
    valid, and it is the decoded `<strong>…` that is looked up."""
    return [html.unescape(k) for k in re.findall(r'data-i18n-rich="([^"]+)"', source)]


def marked_keys() -> set[str]:
    """Every string the template asks to have translated."""
    source = page()
    keys = set(re.findall(r'data-i18n="([^"]+)"', source))
    # One marker per attribute. A single `data-i18n-attr="title:..."` list
    # split on commas broke on the first string that had a comma in it.
    for marker in ("data-i18n-title", "data-i18n-label",
                   "data-i18n-placeholder"):
        keys |= set(re.findall(rf'{marker}="([^"]+)"', source))
    # Decoded, as the browser hands every attribute to i18n.js: a key kept
    # as "Review &amp;amp; clean up" was looked up as "Review & clean up",
    # never found, and the button stayed in English in Tamil.
    keys = {html.unescape(k) for k in keys} | set(rich_keys(source))
    return (keys | asked_for_in_script()
            | said_by_the_server())


#: `said("…")` or `said('…')`: fixed English the server sends and the console
#: translates, marked where it is written — see ninaivu/words.py. Read the same
#: way as `ASKED`; `def said(` is some other function of that name.
SAID = re.compile(r"""(?<!def )\bsaid\(\s*(['"])((?:(?!\1)[^\\]|\\.)+?)\1""")


def python_sources() -> list[Path]:
    return sorted([*(ROOT / "ninaivu").rglob("*.py"), *(ROOT / "extensions").rglob("*.py")])


def said_by_the_server() -> set[str]:
    """Every string the server's modules mark for the console to translate."""
    keys: set[str] = set()
    for source in python_sources():
        for quote, key in SAID.findall(source.read_text(encoding="utf-8")):
            # Read as Python reads it: "C:\\Users" is the key C:\Users.
            keys.add(ast.literal_eval(quote + key + quote))
    return keys


def test_said_is_given_one_literal_and_nothing_else():
    """`said(f"…")`, `said(name)` or `said("a " + b)` marks nothing the guard
    can see, or marks the wrong string — the same failure as a JS key built
    from two strings. One plain literal, closed on the same line."""
    call = re.compile(r"(?<!def )\bsaid\(")
    whole = re.compile(r"""\s*(['"])(?:(?!\1)[^\\\n]|\\.)+\1\s*\)""")
    loose = []
    for source in python_sources():
        text = source.read_text(encoding="utf-8")
        for found in call.finditer(text):
            if not whole.match(text, found.end()):
                line = text.count("\n", 0, found.start()) + 1
                loose.append(f"{source.relative_to(ROOT)}:{line}")
    assert not loose, "said() must be given one literal: " + ", ".join(loose)


#: `i18n.t('…')` or `i18n.t("…")`. The body excludes only the quote that opened
#: it, so "Who's watching?" is one string rather than a broken pair.
#: `key()` names a key without translating it there — see i18n.js.
ASKED = re.compile(r"""i18n\.(?:t|key)\(\s*(['"])((?:(?!\1)[^\\]|\\.)+?)\1""")


def asked_for_in_script() -> set[str]:
    """Every string the scripts ask to have translated.

    The sign-in screen is built in JavaScript rather than written into the
    template — `.gate` covers the whole page, so the card has to be built — and
    its strings arrive as `i18n.t(...)` calls. A guard that read only the
    template called all of them stale.
    """
    keys: set[str] = set()
    for source in scripts():
        for quote, key in ASKED.findall(source.read_text(encoding="utf-8")):
            keys.add(key.replace("\\" + quote, quote))
    return keys


# -- the locales and the page agree -----------------------------------------

def test_the_page_asks_for_something_to_translate():
    assert len(marked_keys()) > 50, "the template has lost its translation markup"


@pytest.mark.parametrize("code", ["en"])
def test_a_locale_carries_nothing_the_page_no_longer_says(code):
    """A stale string is a translator's time spent on a page that is gone."""
    stale = sorted(set(locale(code)) - marked_keys())
    assert not stale, f"{code} has {len(stale)} unused: {stale[:8]}"


@pytest.mark.parametrize("code", ["en"])
def test_nothing_is_translated_to_nothing(code):
    empty = [k for k, v in locale(code).items() if not str(v).strip()]
    assert not empty, f"{code} has empty strings: {empty[:8]}"


def test_english_is_the_source_not_a_translation():
    """Every key *is* its English text, so a fallback is readable."""
    for key, value in locale("en").items():
        assert key == value, f"{key!r} -> {value!r}"


#: A tag in a `data-i18n-rich` string: i18n.js knows these and nothing else.
RICH_TAG = re.compile(r"</?(?:strong|em|b|i|code|kbd|a|span)>")


class _Rich(html.parser.HTMLParser):
    """Each `data-i18n-rich` element's English, written the way its key is."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self.open: list[list] = []   # [key, text-so-far, depth, opaque-depth]

    def handle_starttag(self, tag, attrs):
        if self.open:
            rich = self.open[-1]
            rich[2] += 1
            if rich[3] or not RICH_TAG.fullmatch(f"<{tag}>"):
                rich[3] += 1   # an icon, say: not words, not in the key
            else:
                rich[1] += f"<{tag}>"
        elif "data-i18n-rich" in dict(attrs):
            self.open.append([dict(attrs)["data-i18n-rich"], "", 0, 0])

    def handle_startendtag(self, tag, attrs):
        pass   # an svg's <path/>, inside something already opaque

    def handle_endtag(self, tag):
        if not self.open:
            return
        rich = self.open[-1]
        if rich[2] == 0:
            self.found.append((rich[0], re.sub(r"\s+", " ", rich[1]).strip()))
            self.open.pop()
            return
        rich[2] -= 1
        if rich[3]:
            rich[3] -= 1
        else:
            rich[1] += f"</{tag}>"

    def handle_data(self, data):
        if self.open and not self.open[-1][3]:
            self.open[-1][1] += data.replace("<", "&lt;").replace(">", "&gt;")


def test_a_rich_key_is_the_english_it_marks():
    """The key is written out by hand beside the sentence it names, so the two
    can drift: edit the English and the key goes on naming the old
    sentence. An empty tag in the key (`<code></code>`) stands for whatever is
    in it — a `{{image}}`, an icon."""
    parser = _Rich()
    parser.feed(page())
    assert parser.found, "no data-i18n-rich markup found"
    for key, english in parser.found:
        pattern = "".join(
            re.escape(part) if i % 2 == 0 else f"<{part}>(?:(?!</{part}>).)*</{part}>"
            for i, part in enumerate(re.split(r"<([a-z]+)></\1>", key)))
        assert re.fullmatch(pattern, english, re.S), f"{key[:60]!r} is not {english[:60]!r}"


# -- what must never be marked ----------------------------------------------

#: Words that are the same in every language, or are not words at all. A
#: folder Ninaivu makes on disk is named that on disk, whatever the person
#: reading the page speaks.
NEVER_TRANSLATE = ("_deleted", "_deleted/_originals", "AI")


@pytest.mark.parametrize("word", NEVER_TRANSLATE)
def test_names_that_are_not_words_are_left_alone(word):
    assert word not in marked_keys()


def test_no_key_runs_over_more_than_one_line():
    """A key with a newline in it is a key nobody can look up in a file."""
    for key in marked_keys():
        assert "\n" not in key and "  " not in key, repr(key)


def test_jinja_is_not_marked_for_translation():
    """The template decides those, and it decides them per request."""
    for key in marked_keys():
        assert "{{" not in key and "{%" not in key, repr(key)


# -- the module's own promises ----------------------------------------------

def script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_a_missing_translation_falls_back_to_the_key():
    """`t()` returns the key, which is the English sentence."""
    assert re.search(r"table\[key\]\s*\|\|\s*key", script())


def test_the_choice_is_kept_on_the_device():
    """Same rule as the theme: it has to work before anybody has signed in."""
    assert "localStorage" in script()
    assert "ninaivu.lang" in script()


def test_a_locale_that_will_not_load_leaves_the_page_readable():
    """A locale that cannot be fetched leaves English, never a blank page."""
    assert re.search(r"catch\s*\{[^}]*loaded\[code\]\s*=\s*\{\}", script(), re.S)


def test_an_attribute_marker_survives_a_comma_in_the_sentence():
    """The flaw the first format had, in the string that found it."""
    assert 'data-i18n-title="Everyone, including guests"' in page()
    assert "Everyone, including guests" in marked_keys()
    assert "data-i18n-attr=" not in page(), "the ambiguous format is back"


def test_english_is_the_only_language():
    """Nothing to choose: one language listed, no locale but English's, and
    no button for it in the family app's top bar."""
    listed = re.search(r"LANGUAGES = \[(.*?)\];", script(), re.S)
    assert listed
    assert re.findall(r"code: '([a-z]+)'", listed.group(1)) == ["en"]
    assert sorted(p.stem for p in LOCALES.glob("*.json")) == ["en"]
    assert 'id="lang-btn"' not in page()
    app = family_app()
    assert "i18n.start()" in app, "the language is not set before the first paint"


def test_every_switch_draws_nothing_with_one_language():
    """The switches stay in the code, each drawing nothing when there is only
    one language — the sign-in card, the lock screen, the console, the
    profile, the ask page and the handover sheet."""
    for name, guard in (("accounts.js", "i18n.LANGUAGES.length < 2"),
                        ("lock.js", "i18n.LANGUAGES.length > 1"),
                        ("admin.js", "i18n.LANGUAGES.length < 2"),
                        ("ask.js", "i18n.LANGUAGES.length < 2"),
                        ("handover.js", "i18n.LANGUAGES.length > 1")):
        assert guard in (JS / name).read_text(encoding="utf-8"), name


def test_every_locale_file_is_valid_json():
    for path in LOCALES.glob("*.json"):
        json.loads(path.read_text(encoding="utf-8"))


# -- the sign-in screen, which is where somebody arrives --------------------

def test_the_sign_in_screen_asks_for_its_strings_to_be_translated():
    """It is built in JavaScript, so none of it was marked at all."""
    asked = asked_for_in_script()
    for line in ("Who's watching?", "Just looking", "Password",
                 "Continue as a guest"):
        assert line in asked, line


# -- a key must be the string the app really looks up ------------------------

def test_a_key_is_one_literal_and_not_a_sum_of_two():
    """`i18n.t('a ' + 'b')` looks up "a b" and reads as the key "a ".

    Which means the guard above would collect a key nothing asks for, find it
    translated, and pass while that sentence stayed in English on the screen.
    Two of them were written that way before this test existed.
    """
    joined = re.compile(r"""i18n\.t\(\s*(['"])(?:(?!\1)[^\\]|\\.)+?\1\s*\+""")
    for source in scripts():
        text = source.read_text(encoding="utf-8")
        assert not joined.search(text), (
            f"{source.name} builds a key by adding two strings; write it as one")


def test_a_key_is_written_as_the_characters_it_is():
    r"""`'\u2019'` is one escape in the source and one apostrophe at runtime.

    The same mismatch as above, from the other direction: the scanner reads
    six characters, `t()` is handed one.
    """
    escaped = re.compile(r"""i18n\.t\(\s*(['"])(?:(?!\1)[^\\]|\\.)*?\\u[0-9a-fA-F]{4}""")
    for source in scripts():
        text = source.read_text(encoding="utf-8")
        assert not escaped.search(text), (
            f"{source.name} has a unicode escape inside a key; write the character")


def test_nothing_is_translated_while_a_file_is_still_loading():
    """`i18n.t()` at module scope runs during import, before `start()` has
    fetched anything — so it returns the key and that English is frozen for
    the life of the page.

    It was `BOOT_STEPS`, whose four lines are the first words anybody sees.
    A default parameter is fine: that is evaluated per call, not at import.
    """
    offenders = []
    for source in scripts():
        depth = 0
        for number, line in enumerate(
                source.read_text(encoding="utf-8").split("\n"), start=1):
            at = line.find("i18n.t(")
            if at >= 0:
                before = line[:at]
                # Depth where the call is, not where its line began: a file
                # that writes a whole arrow function on one line has plenty of
                # calls that are nested even though the line starts at zero.
                here = depth + before.count("{") - before.count("}")
                inside_a_function = "=>" in before or "function" in before
                if (here == 0 and not inside_a_function
                        and not re.match(r"\s*(//|\*)", line)):
                    offenders.append(f"{source.name}:{number}")
            depth += line.count("{") - line.count("}")
    assert not offenders, (
        "translated at import, so frozen in English: " + ", ".join(offenders))


def test_the_server_message_catalogue_is_current():
    """ninaivu/messages.py lists every sentence the server can send, so each
    is a key the page can look up. A sentence added to the server without
    running tools/server_messages.py is missing there."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    done = subprocess.run([sys.executable, str(ROOT / "tools" / "server_messages.py"), "--check"],
                          capture_output=True, text=True, cwd=ROOT, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_refusal_with_a_name_in_it_sends_its_sentence():
    """A refusal that puts a name or a number into its sentence sends the
    sentence it was made from, so the page can translate it and put the name
    back where the translation has it."""
    from ninaivu.words import Said, body_for, refusal  # noqa: PLC0415
    body = refusal("“{target}” is a file, not a folder.", target="/x/y.jpg")
    assert body == {"error": "“/x/y.jpg” is a file, not a folder.",
                    "said": "“{target}” is a file, not a folder.",
                    "params": {"target": "/x/y.jpg"}}
    assert body_for(Said("{what} must be a number.", what="face_id"))["said"] == "{what} must be a number."
    assert refusal("Not found.") == {"error": "Not found."}
    assert body_for("Not found.") == {"error": "Not found."}
