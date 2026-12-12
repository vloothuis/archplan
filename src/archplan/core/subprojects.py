"""Subprojects: named parts of a repository, such as a Go server, a
TypeScript client and the protocol spec they share (docs/subprojects.md).

  "subprojects": {"go-server": {"name": "Go server", "match": ["go/server/**"], "kind": "server",
                                "implements": "spec", "uses": ["go-domain"], "doc": "..."}}

assign() gives every internal component the subproject whose match covers
most of its files, in the order of the map. A component no pattern covers
keeps the subproject its exporter gave it: an export entry's "prefix" tags
its components with a subproject of the same id. The model then gets a
"subprojects" map, and each component a "subproject" field.

Repositories supply config.json, so every value is checked here: ids as for
an export prefix, bounded text, a fixed list of kinds, and references to
known ids only."""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from pathlib import Path

from .project import ProjectError

ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}")
KINDS = ("server", "client", "library", "tool", "spec", "other")
MAX = 32
NAME_MAX, DOC_MAX = 100, 2000
PATTERNS_MAX, PATTERN_MAX = 20, 500
PATTERNS_TOTAL = 100  # over all subprojects: each file is matched against all of them
LANGUAGES = {".go": "go", ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".js": "javascript",
             ".jsx": "javascript", ".mjs": "javascript", ".ex": "elixir", ".exs": "elixir", ".swift": "swift",
             ".py": "python", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".cs": "csharp"}


class SubprojectError(ProjectError):
    pass


def valid_id(x) -> bool:
    return isinstance(x, str) and bool(ID.fullmatch(x))


def _text(spec: dict, key: str, sid: str, limit: int) -> str | None:
    v = spec.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > limit:
        raise SubprojectError(f"config.json: subprojects.{sid}.{key} must be a string of at most {limit} characters")
    return v


def _patterns(x, sid: str) -> list:
    if x is None:
        return []
    if not isinstance(x, list) or len(x) > PATTERNS_MAX or \
            not all(isinstance(p, str) and 0 < len(p) <= PATTERN_MAX for p in x):
        raise SubprojectError(f"config.json: subprojects.{sid}.match must be a list of at most {PATTERNS_MAX} "
                              f"patterns of at most {PATTERN_MAX} characters")
    for p in x:
        if p.startswith("/") or re.match(r"^[A-Za-z]:", p) or ".." in p.replace("\\", "/").split("/"):
            raise SubprojectError(f"config.json: subprojects.{sid}.match: {p!r} must be relative to the project "
                                  "root, without '..'")
    return x


def specs_of(config: dict) -> dict:
    """{id: {"name", "match", "kind", "implements", "uses", "doc"}} from config
    "subprojects", in order. References are checked by check_refs, since an
    export prefix can define an id too. Raises SubprojectError."""
    sub = (config or {}).get("subprojects")
    if sub is None:
        return {}
    if not isinstance(sub, dict):
        raise SubprojectError('config.json: "subprojects" must be an object of subproject id to {"match": [...]}')
    if len(sub) > MAX:
        raise SubprojectError(f"config.json: at most {MAX} subprojects")
    out = {}
    for sid, spec in sub.items():
        if not valid_id(sid):
            raise SubprojectError(f"config.json: subproject id {sid!r} must be 1 to 40 letters, digits, '_', '.' "
                                  "or '-'")
        if not isinstance(spec, dict):
            raise SubprojectError(f"config.json: subprojects.{sid} must be an object")
        extra = set(spec) - {"name", "match", "kind", "implements", "uses", "doc"}
        if extra:
            raise SubprojectError(f"config.json: subprojects.{sid} has unknown keys: {', '.join(sorted(extra))}")
        kind = spec.get("kind", "other")
        if kind not in KINDS:
            raise SubprojectError(f"config.json: subprojects.{sid}.kind must be one of {', '.join(KINDS)}")
        uses = spec.get("uses", [])
        if not isinstance(uses, list) or not all(isinstance(u, str) for u in uses) or len(uses) > MAX:
            raise SubprojectError(f"config.json: subprojects.{sid}.uses must be a list of subproject ids")
        impl = spec.get("implements")
        if impl is not None and not isinstance(impl, str):
            raise SubprojectError(f"config.json: subprojects.{sid}.implements must be a subproject id")
        out[sid] = {"name": _text(spec, "name", sid, NAME_MAX) or sid, "match": _patterns(spec.get("match"), sid),
                    "kind": kind, "implements": impl, "uses": list(dict.fromkeys(uses)),
                    "doc": _text(spec, "doc", sid, DOC_MAX)}
    if sum(len(s["match"]) for s in out.values()) > PATTERNS_TOTAL:
        raise SubprojectError(f"config.json: at most {PATTERNS_TOTAL} match patterns over all subprojects")
    return out


def check_refs(specs: dict, known: set) -> None:
    for sid, s in specs.items():
        for u in s["uses"]:
            if u not in known or u == sid:
                raise SubprojectError(f"config.json: subprojects.{sid}.uses names {u!r}, which is not another "
                                      f"subproject (known: {', '.join(sorted(known))})")
        impl = s["implements"]
        if impl is not None:
            if impl not in known or impl == sid:
                raise SubprojectError(f"config.json: subprojects.{sid}.implements names {impl!r}, which is not "
                                      f"another subproject (known: {', '.join(sorted(known))})")
            if impl in specs and specs[impl]["kind"] != "spec":
                raise SubprojectError(f"config.json: subprojects.{sid}.implements names {impl!r}, whose kind is "
                                      "not spec")


def _files_by_component(model: dict) -> dict:
    out = defaultdict(set)
    for f, v in (model.get("files") or {}).items():
        if isinstance(v, dict) and isinstance(v.get("component"), str):
            out[v["component"]].add(f)
    for t in (model.get("types") or {}).values():
        if isinstance(t, dict) and isinstance(t.get("file"), str) and isinstance(t.get("component"), str):
            out[t["component"]].add(t["file"])
    return out


def assign(model: dict, config: dict, root: Path) -> bool:
    """Set model["subprojects"] and each component's "subproject", in place.
    Returns whether the model has subprojects. Raises SubprojectError for a
    malformed config."""
    from .exclude import Exclude
    from .safeio import model_base, prefix_of
    specs = specs_of(config)
    comps = model.get("components") if isinstance(model.get("components"), dict) else {}
    internal = {c: v for c, v in comps.items() if isinstance(v, dict) and v.get("kind") != "external"}
    for v in comps.values():
        if isinstance(v, dict) and (v.get("kind") == "external" or not valid_id(v.get("subproject"))):
            v.pop("subproject", None)
    tagged = {v["subproject"] for v in internal.values() if v.get("subproject")}
    known = set(specs) | tagged
    check_refs(specs, known)
    if not known:
        model.pop("subprojects", None)
        return False
    for sid in tagged - set(specs):
        specs[sid] = {"name": sid, "match": [], "kind": "other", "implements": None, "uses": [], "doc": None}
    pre = prefix_of(root, model_base(root, model))
    matchers = [(sid, Exclude(root, s["match"])) for sid, s in specs.items() if s["match"]]
    files = _files_by_component(model)

    seen = {}

    def which(path: str) -> str | None:
        if path not in seen:
            seen[path] = next((sid for sid, m in matchers if m.model_path(path, pre)), None)
        return seen[path]

    for c, v in internal.items():
        votes = Counter(s for s in map(which, sorted(files.get(c, ()))) if s)
        if votes:
            top = max(votes.values())
            v["subproject"] = next(sid for sid, _ in matchers if votes[sid] == top)
            continue
        path = v.get("path") if isinstance(v.get("path"), str) else ""
        hit = which(posixpath.join(path, "_")) if path and path != "." else None
        if hit:
            v["subproject"] = hit
    langs = defaultdict(Counter)
    count = Counter()
    for c, v in internal.items():
        sid = v.get("subproject")
        if not sid:
            continue
        count[sid] += 1
        for f in files.get(c, ()):
            lang = LANGUAGES.get(posixpath.splitext(f)[1].lower())
            if lang:
                langs[sid][lang] += 1
    out = {}
    for sid, s in specs.items():
        entry = {"name": s["name"], "kind": s["kind"]}
        for k in ("implements", "doc"):
            if s[k]:
                entry[k] = s[k]
        if s["uses"]:
            entry["uses"] = s["uses"]
        if s["match"]:
            entry["match"] = [pre + p for p in s["match"]]
        entry["languages"] = [x for x, _ in langs[sid].most_common()]
        entry["components"] = count[sid]
        out[sid] = entry
    model["subprojects"] = out
    return True


def of(model: dict) -> dict:
    """{component id: subproject id} for the components that have one."""
    return {c: v["subproject"] for c, v in (model.get("components") or {}).items()
            if isinstance(v, dict) and isinstance(v.get("subproject"), str)}


def in_scope(model: dict, scope: str | None) -> set | None:
    """The component ids of a subproject; None for no scope (everything).
    Raises ValueError for an unknown scope, naming the known ones."""
    if not scope:
        return None
    subs = model.get("subprojects") or {}
    if scope not in subs:
        known = ", ".join(sorted(subs)) or "none"
        raise ValueError(f"unknown scope {scope!r}; subprojects: {known}")
    return {c for c, s in of(model).items() if s == scope}
