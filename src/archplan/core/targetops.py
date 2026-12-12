"""Item operations on a target model: put or remove one item, named by a key.

The editor sends each edit as a list of these ops instead of the whole model.
The server applies them to the target as it is on disk, under a lock, so an
edit by the agent to another item survives. An op may carry "expect": the
item as the sender last saw it (null for "not there"). When the stored item
differs, the op conflicts and nothing in its batch is written.

Keys follow the thread anchors where one exists:

  comp:<id>        components[id]
  type:<id>        types[id]
  seq:<id>         sequences[id]
  cedge:<a>-><b>   the dependencies entry from a to b
  concept:<id>     vocabulary.concepts[id]
  gloss:<id>       vocabulary.components[id] (a component's glossary)
  vocabulary:<k>   vocabulary[k], for the other vocabulary sections
  policy, layers   the whole section
"""

from __future__ import annotations

from .modelformat import canonical, schema

MAPS = {"comp": ("components",), "type": ("types",), "seq": ("sequences",),
        "concept": ("vocabulary", "concepts"), "gloss": ("vocabulary", "components")}
WHOLE = ("policy", "layers")
KEY_MAX = 1024
MISSING = object()


class ItemConflict(ValueError):
    """Ops whose expected item differs from the stored one."""

    def __init__(self, items: list):
        super().__init__("changed meanwhile: " + ", ".join(items[:10]))
        self.items = items


def _sub(path: tuple) -> dict:
    """The schema for the item at path (map entries use additionalProperties)."""
    s = schema()
    for i, k in enumerate(path):
        s = (s.get("properties") or {}).get(k) or {}
    return s


def parse_key(key) -> tuple:
    """(kind, rest) for a valid key; ValueError otherwise."""
    if not isinstance(key, str) or not key or len(key) > KEY_MAX:
        raise ValueError("item must be a non-empty string of at most 1024 characters")
    if any(ord(c) < 32 or 127 <= ord(c) < 160 or c in "\u2028\u2029" for c in key):
        raise ValueError("item must not contain control characters or line separators")
    if key in WHOLE:
        return key, ""
    kind, sep, rest = key.partition(":")
    if not sep or not rest:
        raise ValueError(f"bad item {key!r}")
    if kind in MAPS:
        return kind, rest
    if kind == "cedge":
        a, sep, b = rest.partition("->")
        if not sep or not a or not b:
            raise ValueError(f"bad item {key!r}: expected cedge:<from>-><to>")
        return kind, rest
    if kind == "vocabulary":
        if rest in ("concepts", "components") or rest not in (_sub(("vocabulary",)).get("properties") or {}):
            raise ValueError(f"bad item {key!r}")
        return kind, rest
    raise ValueError(f"bad item {key!r}")


def item_schema(key: str) -> dict:
    kind, rest = parse_key(key)
    if kind in MAPS:
        return _sub(MAPS[kind]).get("additionalProperties") or {}
    if kind == "cedge":
        return _sub(("dependencies",)).get("items") or {}
    if kind == "vocabulary":
        return _sub(("vocabulary", rest))
    return _sub((kind,))


def get(m: dict, key: str):
    """The item at key, or MISSING."""
    kind, rest = parse_key(key)
    if kind in MAPS:
        d = m
        for k in MAPS[kind]:
            d = d.get(k) if isinstance(d, dict) else None
        return d.get(rest, MISSING) if isinstance(d, dict) else MISSING
    if kind == "cedge":
        a, _, b = rest.partition("->")
        return next((d for d in m.get("dependencies") or [] if d.get("from") == a and d.get("to") == b), MISSING)
    if kind == "vocabulary":
        return (m.get("vocabulary") or {}).get(rest, MISSING)
    return m.get(kind, MISSING)


def put(m: dict, key: str, value=MISSING) -> None:
    """Set the item at key to value; remove it when value is MISSING."""
    kind, rest = parse_key(key)
    if kind in MAPS:
        *outer, last = MAPS[kind]
        d = m
        for k in outer + [last]:
            if value is MISSING and not isinstance(d.get(k), dict):
                return
            d = d.setdefault(k, {})
        if value is MISSING:
            d.pop(rest, None)
        else:
            d[rest] = value
        return
    if kind == "cedge":
        a, _, b = rest.partition("->")
        deps = m.setdefault("dependencies", [])
        i = next((i for i, d in enumerate(deps) if d.get("from") == a and d.get("to") == b), None)
        if value is MISSING:
            if i is not None:
                del deps[i]
        elif i is None:
            deps.append(value)
        else:
            deps[i] = value
        return
    d = m.setdefault("vocabulary", {}) if kind == "vocabulary" else m
    k = rest if kind == "vocabulary" else kind
    if value is MISSING:
        d.pop(k, None)
    else:
        d[k] = value


def check(value, sch: dict, where: str) -> None:
    """Check value against the subset of JSON Schema that archmodel.schema.json
    uses: type, enum, const, required, properties, additionalProperties (as a
    schema), items, minimum and minLength. Unknown keys are allowed, as the
    format allows them."""
    t = sch.get("type")
    names = t if isinstance(t, list) else [t] if t else []
    ok = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
          "string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
          "integer": lambda v: isinstance(v, int) and not isinstance(v, bool) or isinstance(v, float) and v.is_integer(),
          "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
          "null": lambda v: v is None}
    if names and not any(ok.get(n, lambda v: True)(value) for n in names):
        raise ValueError(f"{where}: must be {' or '.join(names)}")
    if "enum" in sch and value not in sch["enum"]:
        raise ValueError(f"{where}: must be one of {', '.join(map(str, sch['enum']))}")
    if "const" in sch and value != sch["const"]:
        raise ValueError(f"{where}: must be {sch['const']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in sch and value < sch["minimum"]:
        raise ValueError(f"{where}: must be at least {sch['minimum']}")
    if isinstance(value, str) and len(value) < sch.get("minLength", 0):
        raise ValueError(f"{where}: too short")
    if isinstance(value, dict):
        for k in sch.get("required") or []:
            if k not in value:
                raise ValueError(f"{where}: needs {k}")
        props, extra = sch.get("properties") or {}, sch.get("additionalProperties")
        for k, v in value.items():
            if k in props:
                check(v, props[k], f"{where}.{k}")
            elif isinstance(extra, dict):
                check(v, extra, f"{where}.{k}")
    if isinstance(value, list) and isinstance(sch.get("items"), dict):
        for i, v in enumerate(value):
            check(v, sch["items"], f"{where}[{i}]")


def apply(m: dict, ops: list) -> list:
    """Apply put and remove ops to m in place, in order; return one line per op.
    Raises ItemConflict (listing every conflicting item) or ValueError, after
    which m may be partly changed: apply to a copy."""
    try:
        return _apply(m, ops)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def _apply(m: dict, ops: list) -> list:
    out, conflicts = [], []
    # Dependencies by (from, to) while the ops apply, so a batch of n edge ops
    # costs O(n), not O(n * dependencies). The canonical form sorts them again.
    deps = m.get("dependencies") if isinstance(m.get("dependencies"), list) else []
    edges, dups = {}, []
    for d in deps:
        k = (d.get("from"), d.get("to")) if isinstance(d, dict) else None
        (dups.append(d) if k is None or k in edges else edges.__setitem__(k, d))
    touched, seen = False, {}  # seen: the canonical form of the current item, by key
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in ("put", "remove"):
            raise ValueError("an item op is {op: put or remove, item, value?, expect?}")
        key = op.get("item")
        kind, rest = parse_key(key)
        ek = tuple(rest.split("->", 1)) if kind == "cedge" else None
        cur = edges.get(ek, MISSING) if ek else get(m, key)
        if "expect" in op:
            want = MISSING if op["expect"] is None else op["expect"]
            if cur is not MISSING and key not in seen:
                seen[key] = canonical(cur)  # once per item: repeating an op must not repeat the work
            if (cur is MISSING) != (want is MISSING) or (cur is not MISSING and seen[key] != canonical(want)):
                conflicts.append(key)
                continue
        seen.pop(key, None)
        if op["op"] == "remove":
            if cur is MISSING and "expect" not in op:
                raise ValueError(f"no item {key}")
            if ek:
                edges.pop(ek, None)
                touched = True
            else:
                put(m, key, MISSING)
            out.append(f"removed {key}")
            continue
        if "value" not in op:
            raise ValueError(f"put {key} needs a value")
        v = op["value"]
        check(v, item_schema(key), key)
        if ek:
            if (v.get("from"), v.get("to")) != ek:
                raise ValueError(f"{key}: from and to must match the item")
            edges[ek] = v
            touched = True
        else:
            put(m, key, v)
        out.append(f"{'set' if cur is not MISSING else 'added'} {key}")
    if conflicts:
        raise ItemConflict(conflicts)
    if touched:
        m["dependencies"] = list(edges.values()) + dups
    return out
