"""The canonical form of an archmodel file, so that every writer (the editor,
the agent, an exporter, a person) writes the same bytes for the same model.

- Keys follow the order of "properties" in format/archmodel.schema.json.
  Keys the schema does not name follow, in alphabetical order. The keys of
  maps (components, types, sequences, files, notes and so on) are sorted.
- A list keeps its order, except the few in SORTED, where order has no
  meaning. Their sort is stable, so equal entries keep their order.
  Sequence messages, participants, layers, fields, policy rules, routes and
  every other list are never sorted.
- A float with a whole value is written as an integer, as a browser does.
- Two spaces of indentation, UTF-8 without escapes, one newline at the end.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

SCHEMA = Path(__file__).resolve().parent.parent / "format" / "archmodel.schema.json"


def _key(v):
    return (0, v) if isinstance(v, str) else (1, json.dumps(v, sort_keys=True, ensure_ascii=False))


def _by(*names):
    return lambda d: tuple(_key(d.get(n)) for n in names) if isinstance(d, dict) else ((2, ""),)


# Lists where order has no meaning, by path: "*" is a map entry, "[]" a list item.
SORTED = {
    ("dependencies",): _by("from", "to"),
    ("source", "capabilities"): _key,
    ("source", "languages"): _key,
    ("types", "*", "implements"): _key,
    ("types", "*", "uses"): _key,
}


@lru_cache(maxsize=1)
def schema() -> dict:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


def canonical(x, sch: dict | None = None, path: tuple = ()):
    """x with its keys and the lists in SORTED in canonical order."""
    if sch is None and not path:
        sch = schema()
    sch = sch if isinstance(sch, dict) else {}
    if isinstance(x, dict):
        props = sch.get("properties") or {}
        extra = sch.get("additionalProperties")
        out = {}
        for k in [k for k in props if k in x] + sorted(k for k in x if k not in props):
            if k in props:
                out[k] = canonical(x[k], props[k], path + (k,))
            elif isinstance(extra, dict):
                out[k] = canonical(x[k], extra, path + ("*",))
            else:
                out[k] = canonical(x[k], None, path + (k,))
        return out
    if isinstance(x, list):
        out = [canonical(v, sch.get("items"), path + ("[]",)) for v in x]
        if path in SORTED:
            out.sort(key=SORTED[path])
        return out
    if isinstance(x, float) and math.isfinite(x) and x.is_integer() and abs(x) < 2 ** 53:
        return int(x)
    return x


def dumps(m) -> str:
    """The canonical text of model m. ValueError when it is nested too deeply."""
    try:
        return json.dumps(canonical(m), indent=2, ensure_ascii=False) + "\n"
    except RecursionError:
        raise ValueError("nested too deeply") from None


def loads(text: str):
    """Parse a model strictly: a duplicate key or NaN raises ValueError, since
    the canonical form could not keep it."""
    def pairs(items):
        d = {}
        for k, v in items:
            if k in d:
                raise ValueError(f"duplicate key {k!r}")
            d[k] = v
        return d

    def constant(c):
        raise ValueError(f"{c} is not a JSON number")

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except RecursionError:
        raise ValueError("nested too deeply") from None
