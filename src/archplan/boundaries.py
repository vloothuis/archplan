"""Trust boundaries: what people declare about the hops of the data flow diagram.

archplan cannot know how a system is deployed, so it assumes the worst: every
flow between two nodes of the DFD (two processes, a process and a store, a
process and an outside party) crosses a trust boundary, unless the product
itself puts both ends in one process (an SQLite file, for example).

People change that in `.archplan/boundaries.json`, one entry per boundary or
trusted hop:

  {"entries": [
    {"id": "public-edge", "kind": "boundary" | "trusted", "name": "Internet edge",
     "flows": [{"from": "external:*", "to": "process:web"}],
     "description": "...", "context": "...", "assumptions": ["..."],
     "controls": [{"kind": "authentication" | "encryption" | "validation", "text": "..."}],
     "status": "proposed" | "confirmed", "by": "agent" | "human", "updated": "...",
     "confirmed": "...", "confirmed_flows": ["external:http-client>process:web"]}]}

`flows` match DFD node ids with fnmatch globs. When the human confirms an
entry in the editor, archplan stores the flow ids it matches then in
`confirmed_flows`. Trust and controls apply only to those flows: a flow that
a glob matches later shows the entry as unconfirmed. Proposed entries never
change what a flow is; the agent only proposes.

A marker comment `# archplan: boundary=<id>` above a function names the
boundary the function's flows cross. It can name a boundary, never trust a
hop or add a control, so a marker cannot lower scrutiny.

The file is repository data. It is checked on every read: entries that do
not fit are left out with a warning."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re

from .core.store import Conflict, JsonStore, NotFound, stamp

KINDS = ("boundary", "trusted")
CONTROLS = ("authentication", "encryption", "validation")
STATUSES = ("proposed", "confirmed")
ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,59}")
PATTERN = re.compile(r"[A-Za-z0-9_.:*?/@\[\]!+-]{1,200}")
FLOW_ID = re.compile(r"[^\x00-\x1f\x7f]{1,400}")
CTRL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f\\u2028\\u2029]")  # C0, DEL, C1 (incl. CSI), line separators
MAX_ENTRIES, MAX_FLOWS, MAX_LIST, MAX_CONFIRMED = 500, 50, 20, 2000
TEXT = {"name": 120, "description": 2000, "context": 2000}
ITEM = 300


class BoundaryError(ValueError):
    pass


def clean_text(v, n: int) -> str:
    if not isinstance(v, str):
        return ""
    return CTRL.sub(" ", v).strip()[:n]


def check(e, strict: bool = True) -> dict:
    """A clean copy of one entry. Raises BoundaryError when it does not fit."""
    if not isinstance(e, dict):
        raise BoundaryError("an entry must be an object")
    eid = e.get("id")
    if not isinstance(eid, str) or not ID.fullmatch(eid):
        raise BoundaryError(f"entry id {eid!r}: use lower case letters, digits, _ . and -, at most 60")
    kind = e.get("kind", "boundary")
    if kind not in KINDS:
        raise BoundaryError(f"{eid}: kind must be boundary or trusted")
    flows = e.get("flows") or []
    if not isinstance(flows, list) or len(flows) > MAX_FLOWS:
        raise BoundaryError(f"{eid}: flows must be a list of at most {MAX_FLOWS}")
    fl = []
    for f in flows:
        if not (isinstance(f, dict) and all(isinstance(f.get(k), str) and PATTERN.fullmatch(f[k])
                                            for k in ("from", "to"))):
            raise BoundaryError(f"{eid}: each flow needs from and to: node ids or globs, such as process:web")
        fl.append({"from": f["from"], "to": f["to"]})
    out = {"id": eid, "kind": kind, "name": clean_text(e.get("name"), TEXT["name"]) or eid, "flows": fl}
    for k in ("description", "context"):
        t = clean_text(e.get(k), TEXT[k])
        if t:
            out[k] = t
    a = e.get("assumptions") or []
    if not isinstance(a, list) or len(a) > MAX_LIST:
        raise BoundaryError(f"{eid}: assumptions must be a list of at most {MAX_LIST} sentences")
    a = [clean_text(x, ITEM) for x in a if clean_text(x, ITEM)]
    if a:
        out["assumptions"] = a
    if kind == "trusted" and not (a or out.get("description")):
        raise BoundaryError(f"{eid}: a trusted hop needs a description or assumptions that say why")
    cs = e.get("controls") or []
    if not isinstance(cs, list) or len(cs) > MAX_LIST:
        raise BoundaryError(f"{eid}: controls must be a list of at most {MAX_LIST}")
    ctl = []
    for c in cs:
        c = {"kind": c} if isinstance(c, str) else c
        if not isinstance(c, dict) or c.get("kind") not in CONTROLS:
            raise BoundaryError(f"{eid}: a control's kind is one of {', '.join(CONTROLS)}")
        ctl.append({"kind": c["kind"], **({"text": clean_text(c.get("text"), ITEM)} if clean_text(c.get("text"), ITEM)
                                          else {})})
    if ctl:
        out["controls"] = ctl
    status = e.get("status", "proposed")
    if status not in STATUSES:
        raise BoundaryError(f"{eid}: status must be proposed or confirmed")
    out["status"] = status
    for k in ("by", "updated", "confirmed", "note"):
        t = clean_text(e.get(k), ITEM)
        if t:
            out[k] = t
    cf = e.get("confirmed_flows") or []
    if status == "confirmed":
        if not isinstance(cf, list) or len(cf) > MAX_CONFIRMED or not all(
                isinstance(x, str) and FLOW_ID.fullmatch(x) for x in cf):
            raise BoundaryError(f"{eid}: confirmed_flows must be a list of flow ids")
        out["confirmed_flows"] = sorted(set(cf))
    return out


def clean(data) -> tuple:
    """(entries, warnings) of the stored data; entries that do not fit are left out."""
    entries, warnings, seen = [], [], set()
    raw = data.get("entries") if isinstance(data, dict) else None
    if raw is not None and not isinstance(raw, list):
        return [], [".archplan/boundaries.json: entries must be a list"]
    if len(raw or []) > MAX_ENTRIES:
        warnings.append(f".archplan/boundaries.json: more than {MAX_ENTRIES} entries; the rest are left out")
    for e in (raw or [])[:MAX_ENTRIES]:
        try:
            x = check(e)
        except BoundaryError as err:
            warnings.append(f".archplan/boundaries.json: {err}")
            continue
        if x["id"] in seen:
            warnings.append(f".archplan/boundaries.json: entry {x['id']} is there twice; the first counts")
            continue
        seen.add(x["id"])
        entries.append(x)
    return entries, warnings


def fingerprint(entry: dict) -> str:
    """A short hash of an entry as stored. The editor sends the one it shows
    with a confirm, so a change made in between (by the agent) is refused."""
    return hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def matches(entry: dict, flow: dict) -> bool:
    return any(fnmatch.fnmatchcase(flow["from"], f["from"]) and fnmatch.fnmatchcase(flow["to"], f["to"])
               for f in entry.get("flows") or [])


class Boundaries(JsonStore):
    """.archplan/boundaries.json, read and written under a lock."""
    name = "boundaries"
    empty = {"entries": []}

    def entries(self) -> tuple:
        try:
            return clean(self.read())
        except (OSError, ValueError) as e:
            return [], [f".archplan/boundaries.json: {e}"[:300]]

    def get(self, eid: str) -> dict:
        for e in self.entries()[0]:
            if e["id"] == eid:
                return e
        raise NotFound(f"no boundary entry {eid}")

    def _put(self, fn):
        def up(data):
            entries, _ = clean(data)
            out = fn(entries)
            data["entries"] = entries
            return out
        return self.update(up)

    def propose(self, entries: list, note: str = "", by: str = "agent") -> list:
        """Add or replace proposed entries. A confirmed entry stays as it is:
        the human changes it in the editor."""
        if not isinstance(entries, list) or not entries or len(entries) > MAX_ENTRIES:
            raise BoundaryError(f"entries must be a list of 1 to {MAX_ENTRIES}")
        if not all(isinstance(e, dict) for e in entries):
            raise BoundaryError("each entry must be an object")
        new = [check({**e, "status": "proposed", "by": by, "updated": stamp(),
                      **({"note": note} if note else {})}) for e in entries]
        ids = [e["id"] for e in new]
        if len(set(ids)) != len(ids):
            raise BoundaryError("entry ids must be unique")

        def fn(cur):
            have = {e["id"]: i for i, e in enumerate(cur)}
            locked = [e["id"] for e in new if e["id"] in have and cur[have[e["id"]]]["status"] == "confirmed"]
            if locked:
                raise BoundaryError(f"confirmed by the human: {', '.join(locked)}; propose a change under a new "
                                    "id, or in a thread")
            for e in new:
                if e["id"] in have:
                    cur[have[e["id"]]] = e
                else:
                    cur.append(e)
            if len(cur) > MAX_ENTRIES:
                raise BoundaryError(f"at most {MAX_ENTRIES} entries")
            return new
        return self._put(fn)

    def save(self, entry: dict, flow_ids: list) -> dict:
        """The human's version of an entry, confirmed for the flows it matches now."""
        e = check({**entry, "status": "confirmed", "by": "human", "updated": stamp(), "confirmed": stamp(),
                   "confirmed_flows": flow_ids})

        def fn(cur):
            for i, x in enumerate(cur):
                if x["id"] == e["id"]:
                    cur[i] = e
                    return e
            cur.append(e)
            return e
        return self._put(fn)

    def confirm(self, eid: str, flow_ids: list, expect: str | None = None) -> dict:
        """Confirm an entry for flow_ids. With expect, only when the stored
        entry still has that fingerprint."""
        def fn(cur):
            for i, x in enumerate(cur):
                if x["id"] == eid:
                    if expect is not None and fingerprint(x) != expect:
                        raise Conflict(f"{eid} changed since you looked at it; review it again")
                    cur[i] = check({**x, "status": "confirmed", "by": "human", "confirmed": stamp(),
                                    "confirmed_flows": flow_ids})
                    return cur[i]
            raise NotFound(f"no boundary entry {eid}")
        return self._put(fn)

    def remove(self, eid: str) -> None:
        def fn(cur):
            n = len(cur)
            cur[:] = [x for x in cur if x["id"] != eid]
            if len(cur) == n:
                raise NotFound(f"no boundary entry {eid}")
        self._put(fn)


# ---------- applying the entries to the flows ----------

def resolve(flows: list, nodes: dict, entries: list, markers: list) -> None:
    """Set each flow's `boundary`: {state, id?, name?, source, description?,
    context?, assumptions, controls, unconfirmed}. state is declared,
    trusted, colocated or undeclared. markers: [{"id", "file", "line",
    "function", "files"}] from `boundary=` declarations."""
    by_id = {e["id"]: e for e in entries}
    cf = {e["id"]: set(e.get("confirmed_flows") or ()) if e["status"] == "confirmed" else set() for e in entries}
    pinned = [(e, cf[e["id"]]) for e in entries]
    for f in flows:
        fid = f["id"]
        hits, unconfirmed = [], []
        for e, ids in pinned:
            if fid in ids:
                hits.append(e)
            elif matches(e, f):
                unconfirmed.append({"id": e["id"], "kind": e["kind"], "status": e["status"]})
        bnd = [e for e in hits if e["kind"] == "boundary"]
        trusted = [e for e in hits if e["kind"] == "trusted"]
        marks = [m for m in markers if flow_has(f, m)]
        b = {"assumptions": [], "controls": [], "unconfirmed": unconfirmed}
        if bnd:
            e = bnd[0]
            b.update(state="declared", id=e["id"], name=e["name"], source="config")
            for x in bnd:
                b["assumptions"] += x.get("assumptions") or []
                b["controls"] += [{**c, "source": x["id"]} for c in x.get("controls") or []]
            b["also"] = [x["id"] for x in bnd[1:]]
        elif marks:
            m = marks[0]
            e = by_id.get(m["id"])
            b.update(state="declared", id=m["id"], name=e["name"] if e else m["id"], source="marker",
                     at=f"{m['file']}:{m['line']}")
            if e and f["id"] in cf[e["id"]]:
                b["assumptions"] = list(e.get("assumptions") or [])
            elif e:
                # Only what a person confirmed for this flow describes it; a proposal's text stays out.
                b["note"] = ("the entry's description counts only for the flows it was confirmed for"
                             if e["status"] == "confirmed" else "the entry is proposed, not confirmed")
                if e["status"] != "confirmed":
                    b["name"] = m["id"]
            else:
                b["note"] = "named in code, not described in .archplan/boundaries.json"
        elif trusted:
            e = trusted[0]
            b.update(state="trusted", id=e["id"], name=e["name"], source="config")
            for x in trusted:
                b["assumptions"] += x.get("assumptions") or []
        elif any(nodes.get(n, {}).get("colocated") for n in (f["from"], f["to"])):
            b.update(state="colocated", source="product",
                     note="the store runs inside the process (such as an SQLite file)")
        else:
            b.update(state="undeclared", source="default",
                     note="no confirmed declaration: assumed to cross an untrusted network")
        e = by_id.get(b.get("id")) if b.get("id") else None
        if e:
            if f["id"] in cf[e["id"]]:
                for k in ("description", "context"):
                    if e.get(k):
                        b[k] = e[k]
            b["status"] = e["status"]
        f["boundary"] = b


def flow_has(f: dict, m: dict) -> bool:
    """Whether a marker on a function is about flow f: the flow names the
    function as an entry point, or its evidence lies in the function's file."""
    if m.get("function") and m["function"] in (f.get("functions") or []):
        return True
    return bool(m.get("file")) and any(str(x).split(":")[0] == m["file"] for x in f.get("evidence") or [])
