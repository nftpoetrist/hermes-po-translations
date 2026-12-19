"""Tests against catalogs written the way xgettext, msgmerge and Django write them.

The expected problems follow GNU gettext's own source (``msgl-check.c``, ``format.c``,
``format-python.c``). Set ``PO_TRANSLATIONS_REAL`` to folders of real catalogs (separated by the OS
path separator) to also compare the parser with ``polib`` on every one of them.
"""
import hashlib
import importlib
import json
import os
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

HEADER = '''msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"
"Language: %s\\n"
"Plural-Forms: %s\\n"

'''
GERMAN = "nplurals=2; plural=(n != 1);"
POLISH = "nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<12 || n%100>14) ? 1 : 2);"

DE = '''# Translators:
# Jana, 2026
''' + HEADER % ("de", GERMAN) + '''#. Shown on the button
#: app/views.py:12 app/forms.py:3
msgid "Save"
msgstr "Speichern"

# please keep it short
msgctxt "verb"
msgid "Open"
msgstr "Öffnen"

#, fuzzy, python-format
#| msgid "Hello %(name)s"
msgid "Hello, %(name)s!"
msgstr "Hallo %(name)s"

msgid ""
"First line\\n"
"second \\"quoted\\" line\\\\"
msgstr ""

#, python-format
msgid "%(num)d file"
msgid_plural "%(num)d files"
msgstr[0] "eine Datei"
msgstr[1] "%(num)d Dateien"

#~ msgid "Old"
#~ msgstr "Alt"
'''
FR = HEADER % ("fr", "nplurals=2; plural=(n > 1);") + '''msgid "Save"
msgstr "Enregistrer"

#, python-format
msgid "Hello, %(name)s!"
msgstr "Bonjour, %(nom)s !"
'''
POT = '''#, fuzzy
msgid ""
msgstr ""
"Content-Type: text/plain; charset=CHARSET\\n"

msgid "Save"
msgstr ""
'''


@pytest.fixture(scope="module")
def plugin():
    sys.path.insert(0, str(ROOT.parent))
    try:
        return importlib.import_module(ROOT.name)
    finally:
        sys.path.remove(str(ROOT.parent))


@pytest.fixture(scope="module")
def catalog(plugin):
    return sys.modules[f"{ROOT.name}.catalog"]


class _Ctx:
    """The slice of Hermes's PluginContext this plugin uses."""

    def __init__(self, settings):
        self.settings, self.tools = settings, {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw


def _tools(plugin, *paths):
    ctx = _Ctx({"paths": [str(p) for p in paths]})
    plugin.register(ctx)
    return {name: (lambda handler: lambda **args: json.loads(handler(args)))(kw["handler"])
            for name, kw in ctx.tools.items()}


def _write(path: Path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode(encoding))


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    _write(root / "locale/de/LC_MESSAGES/app.po", DE)
    _write(root / "locale/fr/LC_MESSAGES/app.po", FR)
    _write(root / "locale/app.pot", POT)
    _write(root / ".git/x.po", DE)
    _write(root / "node_modules/x/de.po", DE)
    return root


@pytest.fixture
def tools(plugin, project):
    return _tools(plugin, project)


def _problems(catalog, body, plural=GERMAN):
    parsed = catalog.parse(HEADER % ("xx", plural) + body)
    loaded = catalog.Catalog(Path("xx.po"), "xx.po", parsed, catalog._header(parsed))
    return [problem for _, problem, _ in catalog.check(loaded)]


def _pair(flag, original, translation):
    return f'#, {flag}\nmsgid "{original}"\nmsgstr "{translation}"\n'


def test_registers_the_declared_tools_only_while_configured(plugin):
    ctx = _Ctx({})
    plugin.register(ctx)
    declared = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert list(ctx.tools) == ["po_status", "po_search", "po_check"]
    assert all(f"  - {name}\n" in declared for name in ctx.tools)
    assert not any(kw["check_fn"]() for kw in ctx.tools.values())
    ctx.settings["paths"] = ["/somewhere"]
    assert all(kw["check_fn"]() for kw in ctx.tools.values())
    ctx.settings["paths"] = [3]
    assert not any(kw["check_fn"]() for kw in ctx.tools.values())


def test_status_counts_like_msgfmt_statistics(tools):
    out = tools["po_status"]()
    assert out["totals"] == {"messages": 7, "translated": 5, "fuzzy": 1, "untranslated": 1}
    assert out["files"] == [
        {"file": "proj/locale/de/LC_MESSAGES/app.po", "lang": "de", "messages": 5, "translated": 3, "fuzzy": 1,
         "untranslated": 1, "percent": 60, "obsolete": 1},
        {"file": "proj/locale/fr/LC_MESSAGES/app.po", "lang": "fr", "messages": 2, "translated": 2, "fuzzy": 0,
         "untranslated": 0, "percent": 100},
        {"file": "proj/locale/app.pot", "messages": 1, "template": True},
    ]
    first = tools["po_status"](limit=1)
    assert len(first["files"]) == 1 and first["next_offset"] == 1 and first["totals"] == out["totals"]
    assert [f["lang"] for f in tools["po_status"](lang="FR")["files"]] == ["fr"]


def test_search_gives_a_string_in_every_language(tools):
    out = tools["po_search"](query="save")
    assert [(r["lang"], r["msgstr"]) for r in out["results"]] == [("de", "Speichern"), ("fr", "Enregistrer"),
                                                                 (None, "")]
    assert out["results"][0] == {
        "file": "proj/locale/de/LC_MESSAGES/app.po", "lang": "de", "line": 11, "state": "translated",
        "msgid": "Save", "msgstr": "Speichern", "programmer_comment": "Shown on the button",
        "references": ["app/views.py:12", "app/forms.py:3"]}


def test_search_reads_context_fuzzy_previous_text_plurals_and_escapes(tools):
    verb = tools["po_search"](query="VERB")["results"][0]
    assert (verb["msgctxt"], verb["msgstr"], verb["translator_comment"]) == ("verb", "Öffnen", "please keep it short")
    fuzzy = tools["po_search"](state="fuzzy")["results"]
    assert [(m["previous_msgid"], m["flags"]) for m in fuzzy] == [("Hello %(name)s", ["python-format"])]
    todo = tools["po_search"](state="untranslated", lang="de")["results"]
    assert [m["msgid"] for m in todo] == ['First line\nsecond "quoted" line\\']
    assert tools["po_search"](query="dateien")["results"][0]["msgstr"] == ["eine Datei", "%(num)d Dateien"]
    assert [m["msgstr"] for m in tools["po_search"](state="obsolete")["results"]] == ["Alt"]
    assert tools["po_search"](query="Old")["total"] == 0
    page = tools["po_search"](query="e", limit=2, offset=1)
    assert len(page["results"]) == 2 and page["next_offset"] == 3


def test_check_finds_the_unknown_placeholder_only(tools):
    out = tools["po_check"]()
    assert (out["checked_files"], out["total"]) == (3, 1)
    assert out["results"][0]["problem"] == "python-format: placeholder not in the original: nom"
    assert out["results"][0]["line"] == 11
    assert tools["po_check"](file="locale/de")["total"] == 0


@pytest.mark.parametrize("flag, original, translation, problem", [
    ("python-format", "%s of %d", "%d of %s", "placeholder 1 is any in the original but integer"),
    ("python-format", "%d of %d", "%d", "missing from the translation: 2"),
    ("python-format", "%(a)s", "%s", "one side uses named"),
    ("python-format", "%(a)s", "%(a)", "not a valid python-format string"),
    ("python-format", "%d%%", "%d %", "not a valid python-format string"),
    ("python-format", "%(a)d", "%(a)s", "placeholder a is integer in the original but any"),
    ("python-format", "%*d", "%d", "missing from the translation: 2"),
    ("python-brace-format", "{a} {b.c}", "{a}", "missing from the translation: b"),
    ("python-brace-format", "{} {}", "{0} {2}", "not in the original: 2"),
    ("python-brace-format", "{a}", "{a", "not a valid python-brace-format string"),
    ("c-format", "%ld", "%d", "is l integer in the original but integer"),
    ("c-format", "%s %d", "%2$d %1$d", "placeholder 1 is string in the original but integer"),
    ("c-format", "%s %d", "%2$d", "uses argument 2 but not every argument before it"),
    ("c-format", "%s", "%1$s %s", "numbered and unnumbered arguments are mixed"),
    ("c-format", "%<PRIu64>", "%u", "is unsigned integer 64 in the original but unsigned integer"),
])
def test_placeholder_problems(catalog, flag, original, translation, problem):
    found = _problems(catalog, _pair(flag, original, translation))
    assert len(found) == 1 and problem in found[0], found
    assert _problems(catalog, _pair("fuzzy, " + flag, original, translation)) == []
    assert _problems(catalog, _pair("no-" + flag, original, translation)) == []


@pytest.mark.parametrize("flag, original, translation", [
    ("python-format", "%(a)s %(b)d 100%%", "%(b)i %(a)r"),
    ("python-format", "100%!", "%d"),  # the original is no format string, so there is nothing to compare
    ("python-brace-format", "{a:>{w}} {{x}}", "{w} {a!r}"),
    ("python-brace-format", "{} {}", "{1} {0}"),
    ("c-format", "%s: %.*f %m", "%3$.*2$f %1$s"),
    ("c-format", "%-5d %5.2f%%", "%1$i %2$e"),
])
def test_matching_placeholders_are_fine(catalog, flag, original, translation):
    assert _problems(catalog, _pair(flag, original, translation)) == []


def test_a_plural_form_for_few_numbers_may_leave_the_number_out(catalog):
    body = ('#, python-format\nmsgid "%(n)d file"\nmsgid_plural "%(n)d files"\n'
            'msgstr[0] "plik"\nmsgstr[1] "{0}"\nmsgstr[2] "%(n)d plikow"\n')
    assert _problems(catalog, body.format("%(n)d pliki"), POLISH) == []
    found = _problems(catalog, body.format("pliki"), POLISH)
    assert found == ["msgstr[1]: python-format: placeholder missing from the translation: n"]
    # An unnamed argument can never be left out: "%" raises when one remains.
    unnamed = body.replace("%(n)d", "%d").format("%d pliki")
    assert _problems(catalog, unnamed, POLISH) == ["msgstr[0]: python-format: placeholder missing from the "
                                                   "translation: 1"]
    # A language with one form uses it for every number.
    one = '#, python-format\nmsgid "%(n)d file"\nmsgid_plural "%(n)d files"\nmsgstr[0] "fichier"\n'
    assert len(_problems(catalog, one, "nplurals=1; plural=0;")) == 1


def test_a_form_needs_five_numbers_to_count_as_often_used(catalog):
    body = ('#, python-format\nmsgid "%(n)d file"\nmsgid_plural "%(n)d files"\n'
            'msgstr[0] "some"\nmsgstr[1] "%(n)d"\n')
    assert _problems(catalog, body, "nplurals=2; plural=n>3;") == []
    assert len(_problems(catalog, body, "nplurals=2; plural=n>4;")) == 1
    assert _problems(catalog, body.replace("python-format", "python-format, range: 1..2"),
                     "nplurals=2; plural=n>4;") == []


@pytest.mark.parametrize("plural, problem", [
    ("nplurals=3; plural=n!=1;", "has 2 plural forms, but the header says nplurals=3"),
    ("nplurals=2; plural=n;", "picks a form outside nplurals=2"),
    ("nplurals=2; plural=0-n;", "picks a form outside nplurals=2"),
    ("nplurals=2; plural=1/n;", "cannot be evaluated"),
    ("nplurals=2; plural=__import__('os');", "cannot be evaluated"),
    ("nplurals=two", "cannot be read"),
])
def test_plural_forms_header(catalog, plural, problem):
    found = _problems(catalog, 'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "c"\nmsgstr[1] "d"\n', plural)
    assert len(found) == 1 and problem in found[0], found


def test_newlines_duplicates_and_headers(catalog):
    assert _problems(catalog, 'msgid "a\\n"\nmsgstr "b"\n') == ["original and translation do not both end with a newline"]
    assert _problems(catalog, 'msgid "a"\nmsgstr "\\nb"\n') == ["original and translation do not both begin with a newline"]
    assert _problems(catalog, 'msgid "a"\nmsgid_plural "b\\n"\nmsgstr[0] "c"\nmsgstr[1] "d"\n') == [
        "msgid and msgid_plural do not both end with a newline"]
    twice = 'msgid "a"\nmsgstr "b"\nmsgid "a"\nmsgstr ""\nmsgctxt "x"\nmsgid "a"\nmsgstr "c"\n'
    assert _problems(catalog, twice) == ["duplicate of the message at line 7"]
    bare = catalog.Catalog(Path("x.po"), "x.po", catalog.parse('msgid "a"\nmsgstr "b"\n'), {})
    assert [p for _, p, _ in catalog.check(bare)] == ["no header entry (the translation of the empty msgid)"]


@pytest.mark.parametrize("text, problem", [
    ('msgid "a"\n', "has no msgstr"),
    ('msgid "a\nmsgstr "b"\n', "line 1: expected a string in double quotes"),
    ('msgid "a"b"\nmsgstr ""\n', "double quote inside"),
    ('msgid "a\\"\nmsgstr ""\n', "not closed"),
    ('msgid "a\\q"\nmsgstr ""\n', "invalid control sequence"),
    ('"a"\n', "a string without msgid"),
    ('msgstr "b"\n', "msgstr is out of place"),
    ('msgid "a"\nmsgstr[0] "b"\n', "expected msgstr"),
    ('msgid "a"\nmsgid_plural "b"\nmsgstr[1] "b"\n', "expected msgstr[0]"),
    ('<<<<<<< HEAD\n', "expected msgid, msgstr"),
])
def test_syntax_errors_name_the_line(catalog, text, problem):
    with pytest.raises(catalog.SyntaxProblem, match="line ") as caught:
        catalog.parse(text)
    assert problem in str(caught.value)


def test_a_broken_file_does_not_hide_the_others(plugin, project):
    _write(project / "locale/es/LC_MESSAGES/app.po", 'msgid "a"\n')
    out = _tools(plugin, project)["po_check"]()
    assert out["checked_files"] == 3
    assert "es/LC_MESSAGES/app.po: line 2" in out["problems"][0]


def test_charsets_and_line_separators(catalog, tmp_path):
    latin = DE.replace("UTF-8", "ISO-8859-1")
    _write(tmp_path / "a.po", latin, "latin-1")
    assert "Öffnen" in [m.msgstr[0] for m in catalog.load(tmp_path / "a.po", "a").messages]
    _write(tmp_path / "b.po", latin.replace("ISO-8859-1", "nope"))
    with pytest.raises(catalog.LookupFailed, match="unknown charset 'nope'"):
        catalog.load(tmp_path / "b.po", "b")
    _write(tmp_path / "c.po", b'msgid "a"\nmsgstr "\xff"\n')
    with pytest.raises(catalog.LookupFailed, match="not valid utf-8"):
        catalog.load(tmp_path / "c.po", "c")
    _write(tmp_path / "d.po", b"\xef\xbb\xbf" + 'msgid "a"\r\nmsgstr "x\u2028\x85y"\r\n'.encode())
    assert catalog.load(tmp_path / "d.po", "d").messages[0].msgstr == {0: "x\u2028\x85y"}


def test_language_comes_from_the_header_or_the_path(catalog):
    expected = {"locale/pt_BR/LC_MESSAGES/x.po": "pt_BR", "po/de.po": "de", "lang/plugin-fr_FR.po": None,
                "fr/messages.po": "fr", "src/app.nl.po": "nl", "src/messages.po": None}
    assert {p: catalog._language_of_path(Path(p)) for p in expected} == expected


def test_paths_files_links_and_limits(plugin, project, tmp_path, monkeypatch, catalog):
    single = project / "locale/de/LC_MESSAGES/app.po"
    out = _tools(plugin, single, project, tmp_path / "missing", project / "locale/app.pot")["po_status"]()
    assert [f["file"] for f in out["files"]] == ["app.po", "proj/locale/fr/LC_MESSAGES/app.po", "proj/locale/app.pot"]
    assert out["problems"] == [f"{tmp_path / 'missing'}: no such file or folder"]
    _write(tmp_path / "secret/it.po", DE)
    (project / "it.po").symlink_to(tmp_path / "secret/it.po")
    (project / "loop").symlink_to(project)
    assert _tools(plugin, project)["po_status"]()["total_files"] == 3
    error = _tools(plugin, project)["po_search"](query="a", file="../secret/it.po")["error"]
    assert error.startswith("no configured catalog matches")
    monkeypatch.setattr(catalog, "MAX_FILE_BYTES", 300)
    assert "larger than" in _tools(plugin, project)["po_status"]()["problems"][0]


def test_reading_stops_after_its_time_budget(catalog, project):
    out = catalog.status(catalog.Library([project], seconds=-1), None, None, 10, 0)
    assert out["files"] == [] and "stopped_early" in out


@pytest.mark.parametrize("tool, args, message", [
    ("po_search", {}, "pass query"),
    ("po_search", {"state": "done"}, "state must be one of"),
    ("po_search", {"query": "x" * 501}, "at most 500"),
    ("po_status", {"limit": 0}, "limit must be an integer"),
    ("po_status", {"limit": True}, "limit must be an integer"),
    ("po_check", {"file": 3}, "file must be text"),
])
def test_bad_arguments_are_reported(tools, tool, args, message):
    assert message in tools[tool](**args)["error"]


def test_hostile_files_are_read_in_linear_time(plugin, catalog, tmp_path):
    import time
    start = time.monotonic()
    for body in ('msgid "' + "\\\\" * 500_000 + '"\nmsgstr "b"\n', 'msgid "a"\nmsgstr "b"\n' * 50_000,
                 "#| msgid \"a\"\n" + '#| "a"\n' * 100_000 + 'msgid "a"\nmsgstr "b"\n',
                 _pair("python-format", "%(" * 200_000, "%(" * 200_000),
                 _pair("python-brace-format", "{a}" * 100_000, "{" * 200_000),
                 _pair("c-format", "%d" * 100_000, "%1" * 100_000),
                 "#, " + "x," * 300_000 + "\n" + 'msgid "a"\nmsgstr "b"\n'):
        _problems(catalog, body)
    assert time.monotonic() - start < 20


def test_nothing_is_written_and_no_network(tools, project, monkeypatch):
    def snapshot():
        return {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                for p in project.rglob("*") if p.is_file()}

    def refuse(*args, **kwargs):
        raise AssertionError("network access")
    before = snapshot()
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    for out in (tools["po_status"](), tools["po_search"](query="a"), tools["po_check"]()):
        assert "error" not in out
    assert snapshot() == before


def test_real_catalogs_match_polib(catalog):
    roots = [Path(p) for p in os.environ.get("PO_TRANSLATIONS_REAL", "").split(os.pathsep) if p]
    if not roots:
        pytest.skip("set PO_TRANSLATIONS_REAL to folders of .po files")
    polib = pytest.importorskip("polib")
    compared = 0
    for path, name in catalog.discover(roots, []):
        try:
            ours = catalog.load(path, name)
        except catalog.SyntaxProblem as exc:
            print(exc)
            continue
        theirs = polib.pofile(str(path), encoding="utf-8")
        assert sorted((m.msgctxt or "", m.msgid, m.msgid_plural or "", str(sorted(m.msgstr.values())), m.obsolete,
                       "fuzzy" in m.flags) for m in ours.messages if m.msgid or m.msgctxt is not None) == sorted(
            (e.msgctxt or "", e.msgid, e.msgid_plural, str(sorted(e.msgstr_plural.values()) or [e.msgstr]),
             bool(e.obsolete), "fuzzy" in e.flags) for e in theirs), name
        compared += 1
    assert compared


def test_a_half_translated_plural_is_untranslated(catalog):
    half = catalog.parse('msgid "a"\nmsgid_plural "b"\nmsgstr[0] "c"\nmsgstr[1] ""\n')
    assert half[0].state == "untranslated"


def test_a_single_plural_form_is_checked_strictly_whatever_the_formula_says(catalog):
    body = '#, python-format\nmsgid "%(n)d file"\nmsgid_plural "%(n)d files"\nmsgstr[0] "plik"\n'
    assert _problems(catalog, body) == [
        "has 1 plural forms, but the header says nplurals=2",
        "msgstr[0]: python-format: placeholder missing from the translation: n"]


def test_a_formula_must_not_go_below_zero(catalog):
    body = 'msgid "a"\nmsgid_plural "b"\nmsgstr[0] "c"\nmsgstr[1] "d"\n'
    assert "picks a form outside" in _problems(catalog, body, "nplurals=2; plural=0-(n>3);")[0]


def test_plural_translations_are_compared_with_the_plural_original(catalog):
    body = ('#, python-format\nmsgid "One file"\nmsgid_plural "%(n)d files"\n'
            'msgstr[0] "Eine Datei"\nmsgstr[1] "%(n)d Dateien"\n')
    assert _problems(catalog, body) == []


def test_a_rarely_used_form_may_print_a_number_as_text(catalog):
    body = ('#, python-format\nmsgid "%(n)d file"\nmsgid_plural "%(n)d files"\n'
            'msgstr[0] "%(n)s"\nmsgstr[1] "%(n)d"\n')
    assert _problems(catalog, body) == []
    assert len(_problems(catalog, body.replace('[1] "%(n)d"', '[1] "%(n)s"'))) == 1


def test_obsolete_messages_are_neither_checked_nor_duplicates(catalog):
    body = 'msgid "a"\nmsgstr "b"\n\n#~ msgid "a"\n#~ msgstr "b\\n"\n'
    assert _problems(catalog, body) == []


def test_flags_may_stand_on_a_line_of_their_own_kind(catalog):
    # Newer gettext versions also have "#=" lines for sticky flags.
    assert catalog.parse('#= python-format\nmsgid "a"\nmsgstr "b"\n')[0].flags == ["python-format"]


def test_a_catalog_without_a_language_field_takes_it_from_its_path(plugin, tmp_path):
    _write(tmp_path / "x/it.po", 'msgid "a"\nmsgstr "b"\n')
    _write(tmp_path / "x/x.pot", POT)
    tools = _tools(plugin, tmp_path / "x")
    assert tools["po_status"](lang="it")["files"][0]["lang"] == "it"
    assert tools["po_status"](lang="it")["total_files"] == 1
    assert "next_offset" not in tools["po_status"](limit=2)
