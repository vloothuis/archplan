"""Scenarios for the editor: what each traced request of an entry point
shows, and the security concerns each component holds.

A sequence holds one or more requests (see security_unguarded_entry.runs).
Each request gets a verdict by the detectors' own rules, so the editor never
calls a request allowed where a detector calls it unguarded:

- `failed`: the test failed (its title ends in "(failed)").
- `off`: the sequence ran with its guards switched off.
- `exempt`: the entry point is declared `auth=none`.
- `refused`: the entry point or a guard it needs refused the caller, or the
  test's title says so (security_untested_denial.shows_refusal).
- `turned away`: a 4xx or a halt before any sink, such as a 405, which says
  nothing about the guard.
- `allowed`: the request passed the guard its entry point needs (an
  authorization guard for `auth=authz`).
- `unguarded`: the project declares guards, and the request passes none it
  needs.
- `plain`: the project declares no guards, so nothing can be judged.

Marks name what a call is: a guard, a sink, the entry point, or a refusal.
They are keyed by the message's position in the as-is sequence; the editor
checks the message is still the same before it shows them."""

from __future__ import annotations

import re

from .detectors.security_common import (call_file, called, component_of, decls, guards, guards_off, matches,
                                        participant, short, target)
from .detectors.security_unguarded_entry import guarded, hit, runs, turned_away
from .detectors.security_untested_denial import PARAMS, refused, shows_refusal

MAX_MESSAGES = 2000  # longer sequences are listed, but not judged
MAX_ITEMS = 50       # functions listed per component and concern
CONCERNS = ("entry", "guard", "sink", "validates", "interprets", "source")
FUNCTION_KEYS = ("guard", "sink", "validates", "interprets", "source")


def concerns(ctx) -> dict:
    """{component: [{"kind", "values", "items": [{"name", "file", "line", "value"}]}]}"""
    found = {}

    def add(comp, kind, item):
        if not comp or comp not in ctx.components:
            return
        item["line"] = item["line"] if isinstance(item.get("line"), int) and not isinstance(item["line"], bool) else None
        item["name"] = str(item.get("name") or "")[:200]
        item["file"] = str(item["file"])[:300] if isinstance(item.get("file"), str) else None
        c = found.setdefault(comp, {}).setdefault(kind, {"kind": kind, "values": [], "items": []})
        v = item.get("value")
        if v is not None and v is not True and str(v) not in c["values"]:
            c["values"].append(str(v))
        if len(c["items"]) < MAX_ITEMS and item not in c["items"]:
            c["items"].append(item)

    for key in FUNCTION_KEYS:
        for d in decls(ctx, "function", key):
            t = target(ctx, d)
            add(t["component"], key, {"name": t["name"], "file": t["file"], "line": t["line"], "value": d.get("value")})
    for d in decls(ctx, "entrypoint", "auth"):
        t = target(ctx, d)
        add(t["component"], "entry", {"name": t["name"], "file": t["file"], "line": t["line"], "value": d.get("value")})
    for r in ctx.model.get("routes") or []:
        if not isinstance(r, dict):
            continue
        comp = r.get("component") if r.get("component") in ctx.components else component_of(ctx, r.get("file"))
        name = f"{r.get('method') or '*'} {r.get('pattern') or ''}".strip()
        add(comp, "entry", {"name": name, "file": r.get("file"), "line": r.get("line"), "value": None})
    return {comp: [kinds[k] for k in CONCERNS if k in kinds] for comp, kinds in sorted(found.items())}


def verdict(ctx, d, title: str, seq, msgs: list, titles, every: list) -> str:
    if title.endswith("(failed)"):
        return "failed"
    if guards_off(seq):
        return "off"
    value = d.get("value") if d else None
    if value == "none":
        return "exempt"
    need = guards(ctx, "authz") if value == "authz" else every
    if shows_refusal(ctx, target(ctx, d) if d else {"name": None, "component": None}, need, msgs, title, titles):
        return "refused"
    if turned_away(ctx, msgs):
        return "turned away"
    if not every:
        return "plain"
    return "allowed" if guarded(ctx, d, msgs) else "unguarded"


def scenarios(ctx) -> dict:
    """{"sequences": {sid: {"title", "requests": [{"entry", "verdict", "first",
    "last"}], "marks": {index: [mark]}}}, "entries": {entry: {"name",
    "component", "auth", "sequences", "missing"}}, "concerns": {...}}"""
    seqs = ctx.model.get("sequences") or {}
    every = guards(ctx)
    levels = [(target(ctx, d), d["value"] if d.get("value") in ("authn", "authz") else "both")
              for d in decls(ctx, "function", "guard") if d.get("value") in (True, "authn", "authz")]
    sinks = [(target(ctx, d), d.get("value")) for d in decls(ctx, "function", "sink")]
    titles = re.compile(PARAMS["titles"], re.I)
    small = {sid: s for sid, s in seqs.items()
             if isinstance(s, dict) and len(s.get("messages") or []) <= MAX_MESSAGES}
    out, entries, keys = {}, {}, {}

    class Small:  # runs() over the sequences small enough to judge
        def __init__(self, base):
            self.base = base
            self.model = {**base.model, "sequences": small}

        def __getattr__(self, k):
            return getattr(self.base, k)

    for name, d, sid, msgs in runs(Small(ctx)):
        seq = seqs[sid]
        title = seq.get("title") or sid
        pos = {id(m): i for i, m in enumerate(seq.get("messages") or [])}
        idx = [pos[id(m)] for m in msgs if id(m) in pos]
        if not idx:
            continue
        t = target(ctx, d) if d else None
        key = d["target"]["id"] if d else name
        v = verdict(ctx, d, title, seq, msgs, titles, every)
        s = out.setdefault(sid, {"title": title, "requests": [], "marks": {}})
        s["requests"].append({"entry": key, "verdict": v, "first": min(idx), "last": max(idx)})
        e = entries.setdefault(key, {"name": t["name"] if t else short(name), "component": t["component"] if t else None,
                                     "auth": d.get("value") if d else None, "sequences": [], "verdicts": []})
        if sid not in e["sequences"]:
            e["sequences"].append(sid)
        e["verdicts"].append(v)
        need = guards(ctx, "authz") if e["auth"] == "authz" else every
        for m in msgs:
            i = pos.get(id(m))
            if i is None:
                continue
            k = keys.get(id(m))
            if k is None:  # what hit() computes per target, once per call
                k = keys[id(m)] = (called(m), participant(ctx, m.get("to")), call_file(ctx, m))
            on = lambda x: matches(x, *k)
            marks = []
            if t and on(t):
                marks.append("entry")
            for g, lvl in levels:
                if on(g):
                    marks.append("guard:" + lvl)
                    break
            for sk, kind in sinks:
                if on(sk):
                    marks.append("sink:" + (kind if kind in ("read", "write") else "read"))
                    break
            if refused(m) and ("entry" in marks or any(on(g) for g in need)):
                marks.append("refused")
            if marks:
                have = s["marks"].setdefault(str(i), [])
                have += [x for x in marks if x not in have]
    for e in entries.values():
        vs = e.pop("verdicts")
        e["missing"] = ["refusal"] if e["auth"] in ("required", "authz") and "allowed" in vs \
            and "refused" not in vs else []
    return {"sequences": out, "entries": dict(sorted(entries.items())), "concerns": concerns(ctx)}
