"""Safe values for PostgREST query strings (MBT-024).

Filters are built as text (`col=eq.<value>`), so a value with `&`, `,`,
`(` or `.` could add or change filters. Use:
  eq_value(v)     for col=eq.<v> / neq / gt / lt style filters
  list_value(v)   for a value inside or=(...) or in.(...)
  ilike_list(v)   for a *contains* match inside or=(...)
"""
from __future__ import annotations

from urllib.parse import quote


def eq_value(value) -> str:
    return quote(str(value if value is not None else ''), safe='')


def _double_quoted(text: str) -> str:
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def list_value(value) -> str:
    """A value PostgREST reads as one literal inside a logic tree or list."""
    return quote(_double_quoted(str(value if value is not None else '')), safe='')


def ilike_list(term) -> str:
    """'*term*' for ilike inside or=(...); the term cannot add conditions."""
    text = str(term if term is not None else '').replace('*', '')
    return quote(_double_quoted(f'*{text}*'), safe='*')
