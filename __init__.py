"""gettext translations for Hermes: progress, search and checks over .po files, read-only.

Configure ``plugins.entries.po-translations.settings.paths`` with the folders that hold the
catalogs (see README.md). The plugin registers three fixed tools, ``po_status``, ``po_search`` and
``po_check``, offered to the model only while a path is configured. Everything is read locally with
the standard library; nothing is written and nothing goes over the network.
"""
from __future__ import annotations

import json
import logging

from . import catalog, schemas

logger = logging.getLogger(__name__)

TOOLSET = "po_translations"
MAX_QUERY_CHARS = 500


class _BadArgument(ValueError):
    pass


def _text(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_QUERY_CHARS:
        raise _BadArgument(f"{key} must be text of at most {MAX_QUERY_CHARS} characters")
    return value


def _number(args: dict, key: str, default: int, low: int, high: int) -> int:
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise _BadArgument(f"{key} must be an integer from {low} to {high}")
    return value


def register(ctx):
    def paths():
        return catalog.configured_paths(ctx.get_config("paths", default=[]))

    def library():
        chosen = paths()
        if not chosen:
            raise catalog.SettingsError("no paths are configured (plugins.entries.po-translations.settings.paths)")
        return catalog.Library(chosen)

    def page(args, default):
        return _number(args, "limit", default, 1, 200), _number(args, "offset", 0, 0, 10_000_000)

    def status(args):
        file, lang = _text(args, "file"), _text(args, "lang")
        return catalog.status(library(), file, lang, *page(args, 50))

    def search(args):
        query, file, lang = _text(args, "query"), _text(args, "file"), _text(args, "lang")
        state = args.get("state") or "any"
        if state not in schemas.STATES:
            raise _BadArgument("state must be one of " + ", ".join(schemas.STATES))
        if query is None and state == "any":
            raise _BadArgument("pass query, or a state other than any")
        return catalog.search(library(), query, file, lang, state, *page(args, 20))

    def check(args):
        file, lang = _text(args, "file"), _text(args, "lang")
        return catalog.check_all(library(), file, lang, *page(args, 20))

    def handler(name, work):
        def handle(args: dict, **kwargs) -> str:
            try:
                result = work(args or {})
            except (_BadArgument, catalog.SettingsError, catalog.LookupFailed) as exc:
                result = {"error": str(exc)}
            except Exception as exc:
                logger.warning("%s failed: %s", name, exc)
                result = {"error": f"{name} failed: {exc}"}
            return json.dumps(result, ensure_ascii=False)
        return handle

    def available() -> bool:
        try:
            return bool(paths())
        except catalog.SettingsError:
            return False

    for name, schema, work, description in (
        ("po_status", schemas.PO_STATUS, status, "Translation progress of gettext catalogs"),
        ("po_search", schemas.PO_SEARCH, search, "Search gettext messages and translations"),
        ("po_check", schemas.PO_CHECK, check, "Find broken gettext translations"),
    ):
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler(name, work),
                          check_fn=available, description=description)
