"""Read gettext catalogs (.po and .pot): parsing, states, and the checks ``msgfmt -c`` makes.

The file syntax is the one of the GNU gettext manual ("The Format of PO Files"). A translation's
placeholders are compared with the original's the way ``msgfmt --check-format`` does it, for
``c-format``, ``python-format`` and ``python-brace-format`` messages.
"""
from __future__ import annotations

import gettext
import os
import re
import string
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_FILES = 5_000
WALK_BUDGET = 50_000  # folders looked at under one configured path
SECONDS = 60.0  # for reading catalogs in one call
MAX_TEXT = 2_000  # characters of one string in a result
OFTEN = 5  # msgfmt: a plural form used by this many numbers must not leave a placeholder out
PLURAL_SAMPLE = 1_000  # msgfmt also looks at n = 0..1000 to see which numbers a plural form covers

_SKIPPED_FOLDERS = {"node_modules", "__pycache__", "venv", "site-packages"}
_LANGUAGE = re.compile(r"^[a-z]{2,3}(?:[_-][A-Za-z0-9]{2,8})*(?:@[A-Za-z0-9]+)?$")
_CHARSET = re.compile(rb"charset=([A-Za-z0-9_.:-]+)")


class SettingsError(ValueError):
    """The plugin settings are unusable."""


class LookupFailed(ValueError):
    """A file or message asked for cannot be read."""


class SyntaxProblem(LookupFailed):
    """The file is not a valid PO file."""


def configured_paths(value: Any) -> list[Path]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(p, str) and p.strip() for p in value):
        raise SettingsError("settings.paths must be a list of folders or .po files")
    return [Path(p.strip()).expanduser() for p in value]


# --- Messages --------------------------------------------------------------------------------------------

@dataclass
class Message:
    line: int
    msgid: str = ""
    msgctxt: str | None = None
    msgid_plural: str | None = None
    msgstr: dict[int, str] = field(default_factory=dict)  # a message without plural has only [0]
    flags: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)  # the translator's
    extracted: list[str] = field(default_factory=list)  # the programmer's
    references: list[str] = field(default_factory=list)
    previous: str | None = None  # the msgid the fuzzy translation was made for
    obsolete: bool = False

    @property
    def state(self) -> str:
        """``msgfmt --statistics``: fuzzy counts as fuzzy, and one empty plural form as untranslated."""
        if not self.msgstr or not all(self.msgstr.values()):
            return "untranslated"
        return "fuzzy" if "fuzzy" in self.flags else "translated"


@dataclass
class Catalog:
    path: Path
    name: str
    messages: list[Message]
    header: dict[str, str]

    @property
    def template(self) -> bool:
        return self.path.suffix == ".pot"

    @property
    def language(self) -> str | None:
        named = self.header.get("language", "").strip()
        return named or _language_of_path(self.path)

    def active(self) -> list[Message]:
        return [m for m in self.messages if not m.obsolete and not (m.msgid == "" and m.msgctxt is None)]


def _language_of_path(path: Path) -> str | None:
    """``de`` for ``de.po``, ``de/LC_MESSAGES/x.po``, ``locales/de/x.po`` and ``x.de.po``."""
    if path.parent.name == "LC_MESSAGES":
        return path.parent.parent.name
    for candidate in (path.stem, path.stem.rpartition(".")[2], path.parent.name):
        if _LANGUAGE.match(candidate) and (len(candidate) == 2 or "_" in candidate or "-" in candidate):
            return candidate
    return None


_ESCAPE = re.compile(r'\\(?:([0-7]{1,3})|x([0-9A-Fa-f]{1,2})|(.))', re.S)
_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "\\": "\\", '"': '"'}


def _unquote(text: str, line: int) -> str:
    text = text.strip()
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        raise SyntaxProblem(f"line {line}: expected a string in double quotes")
    body = text[1:-1]
    if '"' not in body and "\\" not in body:
        return body

    def replace(found: re.Match) -> str:
        octal, hexadecimal, char = found.groups()
        if octal or hexadecimal:
            return chr(int(octal, 8) & 0xFF if octal else int(hexadecimal, 16))
        if char not in _SIMPLE:
            raise SyntaxProblem(f"line {line}: invalid control sequence \\{char}")
        return _SIMPLE[char]

    if '"' in _ESCAPE.sub("", body):
        raise SyntaxProblem(f"line {line}: a double quote inside a string must be written \\\"")
    value = _ESCAPE.sub(replace, body)
    if len(body) - len(body.rstrip("\\")) & 1:
        raise SyntaxProblem(f"line {line}: the string is not closed")
    return value


def decode(data: bytes) -> str:
    """By the header's charset, as gettext does; ``CHARSET`` is a template's placeholder."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    found = _CHARSET.search(data[:20_000])
    charset = found.group(1).decode("ascii") if found else "utf-8"
    if charset == "CHARSET":
        charset = "utf-8"
    try:
        return data.decode(charset)
    except LookupError:
        raise SyntaxProblem(f"unknown charset {charset!r} in the header") from None
    except UnicodeDecodeError as exc:
        raise SyntaxProblem(f"not valid {charset} text (byte {exc.start})") from None


_KEYWORD = re.compile(r"(msgctxt|msgid_plural|msgid|msgstr)(?:\[(\d{1,3})\])?(?=[\s\"])\s*(.*)", re.S)


def parse(text: str) -> list[Message]:
    messages: list[Message] = []
    current = Message(0)
    stage = ""  # the keyword whose string may go on in the next line
    index = 0
    parts: list[str] = []

    def finish_string() -> None:
        nonlocal parts
        if stage:
            value = "".join(parts)
            if stage == "msgstr":
                current.msgstr[index] = value
            else:
                setattr(current, stage, value)
        parts = []

    def finish_message(line: int) -> None:
        nonlocal current, stage
        finish_string()
        if stage and stage != "msgstr":
            raise SyntaxProblem(f"line {line}: the message at line {current.line} has no msgstr")
        if stage:
            messages.append(current)
            current = Message(0)
        stage = ""

    # Only line feeds end a line: other separators str.splitlines() knows may stand inside a string.
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.strip(" \t\r\f\v")
        if not line:
            continue
        obsolete = line.startswith("#~")
        if obsolete:
            line = line[2:].strip()
            if line.startswith("|"):  # previous text of an obsolete message
                if stage == "msgstr":
                    finish_message(number)
                continue
            if not line:
                continue
        elif line.startswith("#"):
            if stage == "msgstr":
                finish_message(number)
            elif stage:
                raise SyntaxProblem(f"line {number}: a comment inside the message at line {current.line}")
            kind, rest = line[1:2], line[2:].strip()
            if kind in (",", "="):
                current.flags += [f.strip() for f in rest.split(",") if f.strip()]
            elif kind == ".":
                current.extracted.append(rest)
            elif kind == ":":
                current.references += rest.split()
            elif kind == "|":
                if rest.startswith("msgid ") or (rest.startswith('"') and current.previous is not None):
                    current.previous = (current.previous or "") + _unquote(rest.removeprefix("msgid "), number)
            else:
                comment = line[1:].strip()
                if comment:
                    current.comments.append(comment)
            continue
        if line.startswith('"'):
            if not stage:
                raise SyntaxProblem(f"line {number}: a string without msgid or msgstr")
            parts.append(_unquote(line, number))
            continue
        found = _KEYWORD.fullmatch(line)
        if not found:
            raise SyntaxProblem(f"line {number}: expected msgid, msgstr, a string or a comment")
        keyword, form, rest = found.groups()
        if form is not None and keyword != "msgstr":
            raise SyntaxProblem(f"line {number}: {keyword} takes no [{form}]")
        if keyword == "msgctxt" or (keyword == "msgid" and stage != "msgctxt"):
            finish_message(number)
            current.line = number
            current.obsolete = obsolete
        else:
            expected = {"msgid": ("msgctxt",), "msgid_plural": ("msgid",),
                        "msgstr": ("msgid", "msgid_plural", "msgstr")}[keyword]
            if stage not in expected:
                raise SyntaxProblem(f"line {number}: {keyword} is out of place")
            finish_string()
            if keyword == "msgstr":
                plural = current.msgid_plural is not None
                if plural != (form is not None) or int(form or 0) != len(current.msgstr):
                    raise SyntaxProblem(f"line {number}: expected msgstr"
                                        + (f"[{len(current.msgstr)}]" if plural else " of the next message's msgid"
                                           if current.msgstr else ""))
        stage, index = keyword, int(form or 0)
        parts = [_unquote(rest, number)]
    finish_message(text.count("\n") + 1)
    return messages


def _header(messages: list[Message]) -> dict[str, str]:
    for message in messages:
        if message.msgid == "" and message.msgctxt is None and not message.obsolete:
            fields = {}
            for line in message.msgstr.get(0, "").split("\n"):
                name, colon, value = line.partition(":")
                if colon:
                    fields[name.strip().lower()] = value.strip()
            return fields
    return {}


def load(path: Path, name: str) -> Catalog:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise LookupFailed(f"{name}: larger than {MAX_FILE_BYTES // 2**20} MB, not read")
        with open(path, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise LookupFailed(f"{name}: {exc.strerror or exc}") from None
    try:
        messages = parse(decode(data))
    except SyntaxProblem as exc:
        raise SyntaxProblem(f"{name}: {exc}") from None
    return Catalog(path, name, messages, _header(messages))


# --- Finding catalogs ------------------------------------------------------------------------------------

def discover(paths: list[Path], problems: list[str]) -> list[tuple[Path, str]]:
    """Every .po and .pot file under *paths* with the name the tools use for it."""
    found: dict[str, tuple[Path, str]] = {}
    labels: set[str] = set()
    for root in paths:
        if root.is_file():
            if root.suffix not in (".po", ".pot"):
                problems.append(f"{root}: not a .po or .pot file")
                continue
            files = [(root, root.name)]
        elif root.is_dir():
            label = base = root.resolve().name or "root"
            number = 2
            while label in labels:
                label, number = f"{base}-{number}", number + 1
            labels.add(label)
            files = [(path, f"{label}/{path.relative_to(root).as_posix()}") for path in _walk(root, problems)]
        else:
            problems.append(f"{root}: no such file or folder")
            continue
        for path, name in files:
            found.setdefault(os.path.realpath(path), (path, name))
            if len(found) >= MAX_FILES:
                problems.append(f"only the first {MAX_FILES} catalogs are used; configure narrower paths")
                return list(found.values())
    return list(found.values())


def _walk(root: Path, problems: list[str]) -> Iterator[Path]:
    """Catalogs under *root*. Hidden folders, installed packages and symbolic links are skipped."""
    seen = 0
    for folder, names, files in os.walk(root, onerror=lambda exc: problems.append(str(exc))):
        seen += 1
        if seen > WALK_BUDGET:
            problems.append(f"{root}: stopped looking after {WALK_BUDGET} folders")
            return
        names[:] = sorted(n for n in names if not n.startswith(".") and n not in _SKIPPED_FOLDERS)
        for name in sorted(files):
            path = Path(folder, name)
            if name.endswith((".po", ".pot")) and not name.startswith(".") and not path.is_symlink():
                yield path


# --- Checks ----------------------------------------------------------------------------------------------

_PYTHON_FORMAT = re.compile(
    r"%(?:(?P<percent>%)|(?:\((?P<name>[^()]*)\))?[#0\- +]*(?P<width>\*|\d+)?(?:\.(?P<precision>\*|\d*))?[hlL]?"
    r"(?P<kind>[diouxXeEfFgGcrsa%]))")
_C_FORMAT = re.compile(
    r"%(?:(?P<percent>%)|(?P<at>\d{1,4}\$)?[#0\- +'I]*(?P<width>\*(?:\d{1,4}\$)?|\d+)?"
    r"(?:\.(?P<precision>\*(?:\d{1,4}\$)?|\d*))?(?:(?P<length>hh|h|ll|l|L|q|j|z|t)?(?P<kind>[diouxXeEfFgGaAcCsSpnm])"
    r"|<(?P<macro>(?:PRI)[diouxX][A-Z0-9a-z]+)>))")
_PYTHON_KINDS = {**dict.fromkeys("diouxX", "integer"), **dict.fromkeys("eEfFgG", "float"),
                 **dict.fromkeys("rsa", "any"), "c": "character"}
_C_KINDS = {**dict.fromkeys("di", "integer"), **dict.fromkeys("ouxX", "unsigned integer"),
            **dict.fromkeys("eEfFgGaA", "float"), "c": "character", "C": "wide character", "s": "string",
            "S": "wide string", "p": "pointer", "n": "count"}


class FormatError(ValueError):
    pass


def _percent_arguments(text: str, flag: str) -> dict[Any, str]:
    """Argument name or number -> kind, for a ``%`` format string."""
    pattern = _PYTHON_FORMAT if flag == "python-format" else _C_FORMAT
    named: dict[Any, str] = {}
    count = 0
    numbered = unnumbered = False
    at = text.find("%")

    def add(key: Any, kind: str) -> None:
        if named.setdefault(key, kind) != kind:
            raise FormatError(f"argument {key} is used both as {named[key]} and as {kind}")

    while at != -1:
        found = pattern.match(text, at)
        if not found:
            raise FormatError(f"'{text[at:at + 6]}' is not a valid format directive")
        at = text.find("%", found.end())
        if found["percent"] or found["kind"] in ("%", "m"):
            continue
        stars = [s for s in (found["width"], found["precision"]) if s and s.startswith("*")]
        if flag == "python-format":
            if found["name"] is not None:
                if stars:
                    raise FormatError("'*' cannot be used with a named argument")
                numbered = True
                add(found["name"], _PYTHON_KINDS[found["kind"]])
                continue
            kind = _PYTHON_KINDS[found["kind"]]
        elif found["macro"]:
            kind = ("integer " if found["macro"][3] in "di" else "unsigned integer ") + found["macro"][4:]
        else:
            kind = " ".join(x for x in (found["length"], _C_KINDS[found["kind"]]) if x)
        if flag == "c-format" and found["at"]:
            numbered = True
            for star in stars:
                if star == "*":
                    raise FormatError("numbered and unnumbered arguments are mixed")
                add(int(star[1:-1]), "integer")
            add(int(found["at"][:-1]), kind)
            continue
        unnumbered = True
        for _ in stars:
            count += 1
            add(count, "integer")
        count += 1
        add(count, kind)
    if numbered and unnumbered:
        raise FormatError("named and unnamed arguments are mixed" if flag == "python-format"
                          else "numbered and unnumbered arguments are mixed")
    if numbered and flag == "c-format" and len(named) != max(named):
        raise FormatError(f"uses argument {max(named)} but not every argument before it")
    return named


def _brace_arguments(text: str) -> dict[Any, str]:
    named: dict[Any, str] = {}
    count = 0

    def visit(part: str, depth: int) -> None:
        nonlocal count
        try:
            fields = list(string.Formatter().parse(part))
        except ValueError as exc:
            raise FormatError(str(exc)) from None
        for _, name, spec, _ in fields:
            if name is None:
                continue
            base = re.match(r"[^.\[]*", name).group()
            if base == "":
                base, count = str(count), count + 1
            named[base] = "any"
            if spec and "{" in spec:
                if depth:
                    raise FormatError("replacement fields are nested too deeply")
                visit(spec, depth + 1)

    visit(text, 0)
    return named


FORMATS = ("c-format", "python-format", "python-brace-format")


def format_arguments(text: str, flag: str) -> dict[Any, str]:
    return _brace_arguments(text) if flag == "python-brace-format" else _percent_arguments(text, flag)


def _compare_formats(original: str, translation: str, flag: str, strict: bool) -> str | None:
    """What ``msgfmt`` reports for this pair. Without *strict*, arguments may be left out."""
    try:
        wanted = format_arguments(original, flag)
    except FormatError:
        return None  # msgfmt does not check against an original that is not a format string
    try:
        given = format_arguments(translation, flag)
    except FormatError as exc:
        return f"not a valid {flag} string: {exc}"
    if flag == "python-format" and {type(k) for k in wanted} != {type(k) for k in given} and wanted and given:
        return f"{flag}: one side uses named arguments, the other unnamed ones"
    unknown = sorted(str(k) for k in given.keys() - wanted.keys())
    if unknown:
        return f"{flag}: placeholder not in the original: {', '.join(unknown)}"
    missing = sorted(str(k) for k in wanted.keys() - given.keys())
    # "%d files" % n fails when the number is left out, so unnamed Python arguments must always all be there.
    if missing and (strict or (flag == "python-format" and any(isinstance(k, int) for k in wanted))):
        return f"{flag}: placeholder missing from the translation: {', '.join(missing)}"
    for key, kind in given.items():
        if kind != wanted[key] and (strict or "any" not in (kind, wanted[key])):
            return f"{flag}: placeholder {key} is {wanted[key]} in the original but {kind} in the translation"
    return None


_PLURAL = re.compile(r"\s*nplurals\s*=\s*(\d{1,3})\s*;\s*plural\s*=\s*([^;]+);?\s*")


def plural_forms(header: dict[str, str]) -> tuple[int, list[int]] | None:
    """(nplurals, how many of n = 0..1000 use each form), or None without a Plural-Forms field."""
    value = header.get("plural-forms")
    if value is None or "EXPRESSION" in value:
        return None
    found = _PLURAL.fullmatch(value)
    if not found:
        raise LookupFailed(f"Plural-Forms cannot be read: {value[:200]!r}")
    count = int(found.group(1))
    try:
        choose = gettext.c2py(found.group(2).strip())
        used = [0] * count
        for n in range(PLURAL_SAMPLE + 1):
            form = choose(n)
            if form < 0:
                raise IndexError
            used[form] += 1
    except IndexError:
        raise LookupFailed(f"Plural-Forms picks a form outside nplurals={count}") from None
    except (ValueError, OverflowError, RecursionError, ZeroDivisionError) as exc:
        raise LookupFailed(f"Plural-Forms cannot be evaluated: {exc}") from None
    return count, used


def check(catalog: Catalog) -> Iterator[tuple[int, str, Message | None]]:
    """(line, problem, message) for everything ``msgfmt -c`` would refuse in the catalog."""
    forms = None
    if not catalog.header:
        yield 1, "no header entry (the translation of the empty msgid)", None
    else:
        try:
            forms = plural_forms(catalog.header)
        except LookupFailed as exc:
            yield 1, str(exc), None
    seen: dict[tuple[str | None, str], int] = {}
    for message in catalog.messages:
        if message.obsolete:
            continue
        key = (message.msgctxt, message.msgid)
        if key in seen:
            yield message.line, f"duplicate of the message at line {seen[key]}", message
        seen.setdefault(key, message.line)
        if catalog.template or message.state != "translated" or (message.msgid == "" and message.msgctxt is None):
            continue
        if message.msgid_plural is not None and catalog.header:
            if forms is None:
                if "plural-forms" not in catalog.header:
                    yield message.line, "has plural forms, but the header has no Plural-Forms field", message
            elif len(message.msgstr) != forms[0]:
                yield (message.line, f"has {len(message.msgstr)} plural forms, but the header says "
                       f"nplurals={forms[0]}", message)
        if message.msgid_plural is not None:
            for name, test in (("begin", str.startswith), ("end", str.endswith)):
                if test(message.msgid, "\n") != test(message.msgid_plural, "\n"):
                    yield message.line, f"msgid and msgid_plural do not both {name} with a newline", message
        for index, translation in sorted(message.msgstr.items()):
            where = f"msgstr[{index}]: " if message.msgid_plural is not None else ""
            original = message.msgid if message.msgid_plural is None else message.msgid_plural
            if message.msgid.startswith("\n") != translation.startswith("\n"):
                yield message.line, f"{where}original and translation do not both begin with a newline", message
            if message.msgid.endswith("\n") != translation.endswith("\n"):
                yield message.line, f"{where}original and translation do not both end with a newline", message
            # A plural form that stands for a single number ("one file") may leave the number out.
            strict = len(message.msgstr) == 1 or bool(
                forms and index < len(forms[1]) and forms[1][index] >= OFTEN
                and not any(f.startswith("range:") for f in message.flags))
            for flag in FORMATS:
                if flag in message.flags:
                    problem = _compare_formats(original, translation, flag, strict)
                    if problem:
                        yield message.line, where + problem, message


# --- What the tools answer -------------------------------------------------------------------------------

def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + f"… ({len(text)} characters)"


def payload(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"line": message.line, "state": "obsolete" if message.obsolete else message.state}
    if message.msgctxt is not None:
        out["msgctxt"] = _cut(message.msgctxt)
    out["msgid"] = _cut(message.msgid)
    if message.msgid_plural is not None:
        out["msgid_plural"] = _cut(message.msgid_plural)
        out["msgstr"] = [_cut(message.msgstr[i]) for i in sorted(message.msgstr)]
    else:
        out["msgstr"] = _cut(message.msgstr.get(0, ""))
    if message.previous is not None and message.previous != message.msgid:
        out["previous_msgid"] = _cut(message.previous)
    flags = [f for f in message.flags if f != "fuzzy"]
    if flags:
        out["flags"] = flags
    if message.extracted:
        out["programmer_comment"] = _cut("\n".join(message.extracted))
    if message.comments:
        out["translator_comment"] = _cut("\n".join(message.comments))
    if message.references:
        out["references"] = message.references[:10]
    return out


class Library:
    """The configured catalogs for one call."""

    def __init__(self, paths: list[Path], seconds: float = SECONDS):
        self.problems: list[str] = []
        self.files = sorted(discover(paths, self.problems), key=lambda f: (f[0].suffix == ".pot", f[1]))
        self.deadline = time.monotonic() + seconds
        self.stopped = False

    def catalogs(self, file: str | None, lang: str | None, templates: bool) -> Iterator[Catalog]:
        chosen = self.files
        if file is not None:
            chosen = [f for f in self.files if f[1] == file] or [f for f in self.files if file in f[1]]
            if not chosen:
                raise LookupFailed(f"no configured catalog matches {file!r} (po_status lists them)")
        wanted = _fold_language(lang) if lang else None
        for path, name in chosen:
            if time.monotonic() > self.deadline:
                self.stopped = True
                return
            if path.suffix == ".pot" and (wanted or not templates):
                continue
            try:
                catalog = load(path, name)
            except LookupFailed as exc:
                self.problems.append(str(exc))
                continue
            if wanted and _fold_language(catalog.language or "") != wanted:
                continue
            yield catalog

    def finish(self, out: dict[str, Any]) -> dict[str, Any]:
        if self.stopped:
            out["stopped_early"] = "not every catalog was read in time; pass file or lang to read fewer"
        if self.problems:
            out["problems"] = self.problems[:50]
            if len(self.problems) > 50:
                out["more_problems"] = len(self.problems) - 50
        return out


def _fold_language(lang: str) -> str:
    return lang.replace("-", "_").casefold()


def status(library: Library, file: str | None, lang: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = []
    for catalog in library.catalogs(file, lang, templates=True):
        active = catalog.active()
        row: dict[str, Any] = {"file": catalog.name, "messages": len(active)}
        if catalog.template:
            row["template"] = True
        else:
            count = {"translated": 0, "fuzzy": 0, "untranslated": 0}
            for message in active:
                count[message.state] += 1
            row = {"file": catalog.name, "lang": catalog.language, "messages": len(active), **count,
                   "percent": int(100 * count["translated"] / len(active)) if active else 100}
        obsolete = sum(1 for m in catalog.messages if m.obsolete)
        if obsolete:
            row["obsolete"] = obsolete
        rows.append(row)
    rows.sort(key=lambda r: (bool(r.get("template")), r.get("percent", 100), r["file"]))
    real = [r for r in rows if not r.get("template")]
    out: dict[str, Any] = {
        "total_files": len(rows),
        "totals": {k: sum(r[k] for r in real) for k in ("messages", "translated", "fuzzy", "untranslated")},
        "files": rows[offset:offset + limit],
    }
    if offset + limit < len(rows):
        out["next_offset"] = offset + limit
    return library.finish(out)


def search(library: Library, query: str | None, file: str | None, lang: str | None, state: str,
           limit: int, offset: int) -> dict[str, Any]:
    needle = query.casefold() if query else None
    total, results = 0, []
    for catalog in library.catalogs(file, lang, templates=state == "any"):
        for message in catalog.messages:
            if message.msgid == "" and message.msgctxt is None:
                continue
            if state == "obsolete":
                if not message.obsolete:
                    continue
            elif message.obsolete or (state != "any" and message.state != state):
                continue
            if needle is not None and not any(
                    needle in text.casefold()
                    for text in (message.msgid, message.msgid_plural or "", message.msgctxt or "",
                                 *message.msgstr.values())):
                continue
            total += 1
            if offset < total <= offset + limit:
                results.append({"file": catalog.name, "lang": None if catalog.template else catalog.language,
                                **payload(message)})
    out: dict[str, Any] = {"total": total, "results": results}
    if total > offset + limit:
        out["next_offset"] = offset + limit
    return library.finish(out)


def check_all(library: Library, file: str | None, lang: str | None, limit: int, offset: int) -> dict[str, Any]:
    total = files = 0
    results = []
    for catalog in library.catalogs(file, lang, templates=True):
        files += 1
        for line, problem, message in check(catalog):
            total += 1
            if offset < total <= offset + limit:
                row: dict[str, Any] = {"file": catalog.name, "line": line, "problem": problem}
                if message is not None:
                    row["message"] = payload(message)
                results.append(row)
    out: dict[str, Any] = {"checked_files": files, "total": total, "results": results}
    if total > offset + limit:
        out["next_offset"] = offset + limit
    return library.finish(out)
