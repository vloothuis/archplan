"""security.boundary_flow: a data flow that crosses a trust boundary without
authentication, encryption or input validation.

The flows come from the data flow diagram (`archplan dfd`). archplan does not
know how the system is deployed, so a flow between two of its nodes crosses
a boundary unless a confirmed entry in .archplan/boundaries.json says the
hop is trusted, or the product runs both ends in one process. Undeclared
means worst case, not trusted.

For a flow into a process, each entry point it reaches is judged:
authentication is `verified` when a traced request passes a guard, `declared`
when it is declared auth=required or auth=authz, `accepted` when it is
declared auth=none with a reason, else missing. Input validation is
`verified` when a traced request passes a function declared `validates`,
`in code` when the entry point's code names one, else missing. A control of
that kind on a confirmed boundary entry covers the whole flow. Encryption is
not visible in code: only a declared control shows it. For a flow out of a
process, to a store or an outside party, authentication and encryption are
deployment settings too, so only controls show them.

On a declared boundary, what no control or code shows is missing. On an
undeclared boundary, encryption and the outbound controls are unknown; the
finding asks to declare the boundary, and weighs less. One finding per flow;
it names the boundary with its description and assumptions."""

from __future__ import annotations

from .common import Weight, finding, focus, plural
from .security_common import component_of, decls, guards_off, target
from .security_unchecked_entry import reached, word
from .security_unguarded_entry import guarded, hit, runs

ID = "security.boundary_flow"
NAME = "Flow across a trust boundary without authentication, encryption or validation"
GROUP = "security"
NEEDS = {"components"}
PARAMS = {"report_undeclared": True, "max_functions": 30}
RESOLVED = ("The flow's boundary is confirmed as trusted, or each missing control is shown: by a traced guard or "
            "validator, a declaration, or a control on a confirmed entry in .archplan/boundaries.json.")


def dfd_of(ctx) -> dict:
    d = getattr(ctx, "dfd", None)
    if d is not None:
        return d
    from .. import dfd
    from ..boundaries import Boundaries
    entries = Boundaries(ctx.p.dir).entries()[0] if getattr(ctx, "p", None) else []
    return dfd.build(ctx.model, ctx.root, getattr(ctx.p, "exclude", None), entries)


class Evidence:
    """What the traces and the code show about each entry point."""

    def __init__(self, ctx, params):
        self.ctx, self.cap = ctx, params["max_functions"]
        self.validators = [target(ctx, d) for d in decls(ctx, "function", "validates")]
        self.sinks = [target(ctx, d) for d in decls(ctx, "function", "sink")]
        seqs = ctx.model.get("sequences") or {}
        self.authn, self.valid, self.sink = set(), set(), set()
        if seqs:
            for entry, d, sid, msgs in runs(ctx):
                keys = {entry, *(([d["target"].get("id")]) if d else [])}
                if not guards_off(seqs.get(sid)) and guarded(ctx, d, msgs):
                    self.authn |= keys
                if any(hit(ctx, v, m) for m in msgs for v in self.validators):
                    self.valid |= keys
                if any(hit(ctx, s, m) for m in msgs for s in self.sinks):
                    self.sink |= keys

    def auth(self, e: dict) -> str:
        if e["id"] in self.authn:
            return "verified"
        if e.get("auth") in ("required", "authz"):
            return "declared"
        if e.get("auth") == "none" and e.get("reason"):
            return "accepted"
        return "missing"

    def validation(self, e: dict) -> str:
        if e["id"] in self.valid:
            return "verified"
        if self.validators and e.get("file") and e.get("via") != "cli":
            src = self.ctx.read(e["file"])
            if src is not None:
                text = reached(src.split("\n"), e.get("name") or "", e.get("line"), self.cap)[0]
                if text and any(word(v["name"]).search(text) for v in self.validators):
                    return "in code"
        return "missing"


def describe(b: dict) -> str:
    if b["state"] == "undeclared":
        return "an undeclared boundary"
    return f"the {b.get('name') or b.get('id')} boundary"


def run(ctx, params) -> list:
    d = dfd_of(ctx)
    nodes = {n["id"]: n for n in d.get("nodes") or []}
    ev = None
    out = []
    for f in d.get("flows") or []:
        b = f.get("boundary") or {"state": "undeclared"}
        if b["state"] in ("trusted", "colocated"):
            continue
        undeclared = b["state"] == "undeclared"
        if undeclared and not params["report_undeclared"]:
            continue
        a, z = nodes.get(f["from"], {}), nodes.get(f["to"], {})
        controls = {c["kind"] for c in b.get("controls") or []}
        inbound = z.get("kind") == "process"
        missing, unknown, rows, sink = {}, [], [], False
        if inbound:
            ev = ev or Evidence(ctx, params)
            for e in f.get("entries") or []:
                au, va = ev.auth(e), ev.validation(e)
                sink = sink or e["id"] in ev.sink
                rows.append({"entry": e["id"], "via": e.get("via"), **({"route": e["route"]} if e.get("route") else {}),
                             "authentication": au, "validation": va,
                             **({"file": e["file"], "line": e.get("line")} if e.get("file") else {})})
            if "authentication" not in controls:
                lack = [r["entry"] for r in rows if r["authentication"] == "missing"]
                if lack or not rows:
                    missing["authentication"] = lack
            if "validation" not in controls:
                lack = [r["entry"] for r in rows if r["validation"] == "missing"]
                if lack or not rows:
                    missing["validation"] = lack
            if "encryption" not in controls:
                (unknown.append("encryption") if undeclared else missing.setdefault("encryption", []))
        else:
            for k in ("authentication", "encryption"):
                if k not in controls:
                    (unknown.append(k) if undeclared else missing.setdefault(k, []))
        if not missing and not undeclared:
            continue
        an, zn = a.get("name") or f["from"], z.get("name") or f["to"]
        lacks = " and ".join(missing) if missing else ""
        title = (f"{an} → {zn} crosses {describe(b)}" + (f" without {lacks}" if lacks else "")
                 + (f"; {' and '.join(unknown)} unknown" if unknown else "") + ".")
        parts = []
        if undeclared:
            parts.append("No confirmed entry in .archplan/boundaries.json covers this flow, so archplan assumes the "
                         "worst: the two ends are on different networks and the hop is untrusted.")
        else:
            src = f" (declared in code at {b['at']})" if b.get("source") == "marker" and b.get("at") else ""
            parts.append(f"Boundary {b.get('name') or b.get('id')}{src}"
                         + (f": {b['description']}" if b.get("description") else "."))
            if b.get("note"):
                parts.append(f"Note: {b['note']}.")
        if b.get("assumptions"):
            parts.append("Assumptions: " + "; ".join(b["assumptions"]) + ".")
        if b.get("controls"):
            parts.append("Declared controls: " + "; ".join(c["kind"] + (f" ({c['text']})" if c.get("text") else "")
                                                           for c in b["controls"]) + ".")
        for k, lst in missing.items():
            if lst:
                parts.append(f"{k.capitalize()} not shown for {plural(len(lst), 'entry point')}: "
                             f"{', '.join(lst[:5])}{', …' if len(lst) > 5 else ''}.")
        if b.get("unconfirmed"):
            parts.append("Unconfirmed entries that match: " + ", ".join(x["id"] for x in b["unconfirmed"]) + ".")
        comps = [r_c for r_c in (component_of(ctx, r.get("file")) for r in rows) if r_c]
        comps += [c for c in (component_of(ctx, str(x).rsplit(":", 1)[0]) for x in f.get("evidence") or []) if c]
        if not comps:
            comps = list((a if a.get("kind") == "process" else z).get("roots") or [])[:5]
        files = [str(x).rsplit(":", 1)[0] if str(x).rsplit(":", 1)[-1].isdigit() else str(x)
                 for x in f.get("evidence") or []]
        w = Weight(25 if undeclared else 45, "undeclared boundary (worst case)" if undeclared else "declared boundary")
        k = 0.5 if undeclared else 1  # a gap on an undeclared boundary is a question first
        if "authentication" in missing:
            w.add("missing", "authentication", k * (15 if inbound else 8))
        if "validation" in missing:
            w.add("missing", "validation", k * 10)
        if "encryption" in missing:
            w.add("missing", "encryption", 6)
        if sink:
            w.add("reaches", "a declared sink", 8)
        moves = []
        if undeclared:
            moves.append("Declare the boundary in the editor's Data flow tab (or ask the agent to propose one with "
                         "propose_boundaries): its description, assumptions and controls; or confirm the hop as "
                         "trusted with the reason.")
        if "authentication" in missing:
            moves.append("Check the caller before the entry point acts: a guard on the path, auth=required or "
                         "auth=authz, or auth=none with a reason for a deliberate open entry point.")
        if "validation" in missing:
            moves.append("Parse or check outside input where it enters, in a function declared `validates`.")
        if "encryption" in missing:
            moves.append("Record how the hop is encrypted (TLS, mTLS, an encrypted tunnel) as a control on the "
                         "boundary entry.")
        out.append(finding(
            ID, (f["id"],), title, " ".join(parts),
            "weak", f"{b['state']} boundary; missing: {', '.join(missing) or 'none'}"
                    + (f"; unknown: {', '.join(unknown)}" if unknown else ""),
            comps, files,
            {"flow": f["id"], "from": f["from"], "to": f["to"], "kinds": f.get("kinds"),
             "carries": (f.get("carries") or [])[:10],
             "boundary": {k: b[k] for k in ("state", "id", "name", "source", "at", "description", "context",
                                            "assumptions", "controls", "status", "note") if b.get(k)},
             "missing": {k: v[:20] for k, v in missing.items()}, "unknown": unknown, "entries": rows[:30],
             "moves": moves},
            focus=[focus("components", list(dict.fromkeys(comps)))],
            weight=w))
    return out
