# hermes-po-translations

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin for working with **gettext
translations**: the `.po` files Django, WordPress, GNOME, KDE and many other projects keep their
translations in. The agent can see how complete each language is, find untranslated and fuzzy
messages, look a string up in every language, and find translations that would break the program.

It reads the files on your machine, read-only and offline. It does not translate, and it does not
change a file: the agent edits `.po` files with its normal file tools, and checks the result here.

This plugin is not affiliated with the GNU gettext project. It uses only Python's standard library;
GNU gettext does not need to be installed.

## Tools

| Tool | What it does |
|---|---|
| `po_status` | Each catalog with its language and its numbers of translated, fuzzy and untranslated messages, least complete first, and totals. Templates (`.pot`) come last. |
| `po_search` | Messages by text in the original, the translation or the context, and by `state` (`translated`, `fuzzy`, `untranslated`, `obsolete`). Without `lang` it shows how every language translates a string. Each result has its file and line, context, plural forms, flags, comments, source references and, for a fuzzy message, the previous original. |
| `po_check` | Translations that would break a program, by the rules of `msgfmt -c` (below). |

All three take `file` (a catalog's name or part of it), `lang`, `limit` and `offset`. They are
offered to the model only while at least one path is configured.

## Install

```bash
hermes plugins install po-translations --enable
```

## Configure

```yaml
plugins:
  entries:
    po-translations:
      settings:
        paths:                  # folders to look for .po and .pot files in, or single files
          - ~/src/myproject
```

Subfolders are searched. Hidden folders, `node_modules`, `venv`, `site-packages`, `__pycache__` and
symbolic links are skipped.

## What `po_check` reports

The rules are those of GNU gettext's `msgfmt -c` (`msgl-check.c`, `format.c`, `format-python.c`):

- **Placeholders** of messages flagged `python-format`, `python-brace-format` or `c-format`: one that
  is missing, unknown, or of another type than in the original, and a translation that is no valid
  format string. As in `msgfmt`, a plural form that fewer than five numbers use ("one file") may
  leave the number out, unless it is an unnamed Python argument, where Python would fail.
- **Plural forms**: more or fewer than the header's `nplurals`, a missing or unusable `Plural-Forms`
  field, or a formula that picks a form that does not exist.
- **Newlines** at the start or end that only the original or only the translation has.
- **Duplicate messages**, and a catalog without a header entry.
- Files that do not parse are listed under `problems`, with the line.

Fuzzy and obsolete messages are not checked, because programs do not use them.

Differences from `msgfmt -c`:
- Other format flags (`php-format`, `java-format`, `qt-format` and so on) are not checked.
- `msgfmt` reports a wrong number of plural forms once per file; here each message is listed.
- A message flagged `range:` may leave placeholders out of any plural form.
- The header's other fields (`Last-Translator` and the like) are not checked.

## What it does on your machine (disclosure)

- **Reads only** `.po` and `.pot` files in the paths you configure. Folders are listed to find them.
  A tool's `file` argument only picks among the files found there.
- **Writes nothing**, and keeps nothing between calls.
- **No network, no commands, no credentials, no background work.**
- **Bounded.** A file over 32 MB is not read. At most 5,000 catalogs and 50,000 folders per path are
  used. A call stops reading catalogs after 60 seconds and says so (`stopped_early`). Strings over
  2,000 characters are cut in results.
- **Content is third-party text.** Messages and comments are returned as their authors wrote them.

## Tested with

- All 1,274 catalogs of Django 6.1.4 (86,332 messages): the parser agrees with
  [polib](https://pypi.org/project/polib/) on every message of the 1,273 that parse. The last one is
  a test file that Django broke on purpose. `po_check` finds 233 real problems there, such as the
  Italian and Argentinian catalogs with three plural forms where their header says two.
- Reading and checking all of them takes 0.5 s (Apple M4, Python 3.14).

## Development

```bash
python -m pip install pytest polib
python -m pytest -c tests/pytest.ini tests
PO_TRANSLATIONS_REAL=/path/to/django python -m pytest -c tests/pytest.ini tests -k real
hermes plugins validate .
```

## License

MIT
