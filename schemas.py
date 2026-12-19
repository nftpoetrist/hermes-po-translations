"""Tool schemas the model reads."""

STATES = ("any", "translated", "fuzzy", "untranslated", "obsolete")

_FILE = {"type": "string",
         "description": "Only this catalog (a file from po_status), or every catalog whose name contains this text."}
_LANG = {"type": "string", "description": "Only this language, e.g. 'de' or 'pt_BR'."}


def _page(default: int) -> dict:
    return {
        "limit": {"type": "integer", "minimum": 1, "maximum": 200,
                  "description": f"Maximum number of results (default {default})."},
        "offset": {"type": "integer", "minimum": 0, "description": "Pass next_offset back to read on."},
    }


PO_STATUS = {
    "name": "po_status",
    "description": (
        "Translation progress of the user's gettext catalogs (.po files): for each file its language and how many "
        "messages are translated, fuzzy and untranslated, least complete first, with totals. Templates (.pot) are "
        "listed last."
    ),
    "parameters": {"type": "object", "properties": {"file": _FILE, "lang": _LANG, **_page(50)}},
}

PO_SEARCH = {
    "name": "po_search",
    "description": (
        "Find messages in the user's gettext catalogs. query is text in the original, the translation or the "
        "context (case ignored); without lang it shows how each language translates a string. state narrows to "
        "messages still untranslated or fuzzy, e.g. to translate them next. Each result has the file and line, "
        "context, plural forms, flags, comments, source references, and for a fuzzy message the previous msgid."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Text to look for; optional when state is given."},
            "state": {"type": "string", "enum": list(STATES), "description": "Default any (all but obsolete)."},
            "file": _FILE, "lang": _LANG, **_page(20),
        },
    },
}

PO_CHECK = {
    "name": "po_check",
    "description": (
        "Find translations that would break a program, by the rules of msgfmt -c: placeholders missing, unknown or "
        "of another type than in the original (c-format, python-format, python-brace-format), a wrong number of "
        "plural forms, a newline at the start or end that only one side has, duplicate messages, and files that do "
        "not parse (under problems). Fuzzy translations are not checked, since they are not used."
    ),
    "parameters": {"type": "object", "properties": {"file": _FILE, "lang": _LANG, **_page(20)}},
}
