"""Diagrams of a model, a target, or the difference between two models.

build() turns one or two archmodel/1 dicts into a Graph of components and
dependencies between them. The renderers write it as Mermaid, LikeC4 or
SVG; png() rasterizes the SVG with a tool that is installed.

Model content is untrusted: in CI the PR author controls every name and
path. No renderer copies a model id into the output as syntax. Nodes get
generated ids, and every label is escaped for its format and capped in
length."""

from __future__ import annotations

import difflib
import fnmatch
import importlib.util
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .detectors.common import graph

STATUSES = ("same", "added", "removed", "changed")
LABEL_MAX = 60
MAX_NODES = 150
MAX_EDGES = 600
FORMATS = ("mermaid", "c4", "svg", "png")
MODEL_COMPONENTS, MODEL_DEPENDENCIES = 20000, 200000   # what build() reads at all


class DiagramError(ValueError):
    pass


@dataclass
class Graph:
    """nodes: {id: {label, path, status, finding, kind}};
    edges: {(from, to): {weight, status}}."""
    nodes: dict = field(default_factory=dict)
    edges: dict = field(default_factory=dict)
    title: str = "archplan"
    diff: bool = False
    note: str | None = None

    def counts(self) -> dict:
        out = {}
        for x in list(self.nodes.values()) + list(self.edges.values()):
            out[x["status"]] = out.get(x["status"], 0) + 1
        return out


# ---------- building ----------

def components(model: dict, external: bool = False) -> dict:
    comps = {}
    for cid, c in (model.get("components") or {}).items():
        c = c if isinstance(c, dict) else {}
        if c.get("kind") == "external" and not external:
            continue
        comps[str(cid)] = c
    return comps


def edges_of(model: dict, comps: dict, external: bool) -> dict:
    if not external:
        return {k: v["weight"] for k, v in graph(model).items() if k[0] in comps and k[1] in comps}
    out = {}
    for d in model.get("dependencies") or []:
        a, b = str(d.get("from")), str(d.get("to"))
        if a != b and a in comps and b in comps:
            out[(a, b)] = out.get((a, b), 0) + int(d.get("weight") or 1)
    return out


def dir_of(c: dict) -> str | None:
    p = c.get("path")
    if not isinstance(p, str):
        return None
    parts = [x for x in p.replace("\\", "/").split("/") if x not in ("", ".")]
    return "/".join(parts) or None


def parents(comps: dict) -> dict:
    """{id: parent id or None}: the component whose path is the longest
    proper directory prefix of this one's path."""
    by_path = {}
    for cid, c in comps.items():
        d = dir_of(c)
        if d is not None:
            by_path.setdefault(d, cid)
    out = {}
    for cid, c in comps.items():
        d, par = dir_of(c), None
        while d and "/" in d:
            d = d.rsplit("/", 1)[0]
            if d in by_path and by_path[d] != cid:
                par = by_path[d]
                break
        out[cid] = par
    return out


def top_of(cid: str, par: dict) -> str:
    seen = set()
    while par.get(cid) and cid not in seen:
        seen.add(cid)
        cid = par[cid]
    return cid


def collapsed(comps: dict, edges: dict) -> tuple:
    """Every component folded into its top-level ancestor; edges merged."""
    par = parents(comps)
    to = {c: top_of(c, par) for c in comps}
    cs = {c: comps[c] for c in comps if to[c] == c}
    es = {}
    for (a, b), w in edges.items():
        a, b = to[a], to[b]
        if a != b:
            es[(a, b)] = es.get((a, b), 0) + w
    return cs, es


def side(model: dict | None, collapse: bool, external: bool) -> tuple:
    if not model:
        return {}, {}
    comps = components(model, external)
    es = edges_of(model, comps, external)
    return collapsed(comps, es) if collapse else (comps, es)


def label_of(cid: str, c: dict) -> str:
    n = c.get("name")
    return str(n) if isinstance(n, str) and n.strip() else cid


def node_changed(a: dict, b: dict) -> bool:
    return a.get("_id") is not None or any(a.get(k) != b.get(k) for k in ("name", "path", "layer"))


def build(model: dict, other: dict | None = None, **kw) -> Graph:
    """A Graph of model, or of the change from model (old) to other (new).
    A malformed model (a list where a dict belongs, a weight that is not a
    number) raises DiagramError."""
    for m in (model, other):
        if isinstance(m, dict) and (len(m.get("components") or ()) > MODEL_COMPONENTS
                                    or len(m.get("dependencies") or ()) > MODEL_DEPENDENCIES):
            raise DiagramError(f"the model is too large to draw (more than {MODEL_COMPONENTS} components or "
                               f"{MODEL_DEPENDENCIES} dependencies)")
    try:
        return build_graph(model, other, **kw)
    except DiagramError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError, ArithmeticError, RecursionError) as e:
        raise DiagramError(f"the model is malformed: {type(e).__name__}: {clean(e, 200)}") from e


def build_graph(model: dict, other: dict | None = None, *, focus=(), depth: int = 1, collapse: bool = False,
                external: bool = False, title: str = "archplan") -> Graph:
    diff = other is not None
    oc, oe = side(model, collapse, external)
    nc, ne = side(other, collapse, external) if diff else (oc, oe)
    if diff:
        oc, oe = renamed(oc, oe, nc)
    g = Graph(title=title, diff=diff)
    for cid in sorted(set(oc) | set(nc)):
        a, b = oc.get(cid), nc.get(cid)
        st = "added" if a is None else "removed" if b is None else "changed" if node_changed(a, b) else "same"
        c = b if b is not None else a
        g.nodes[cid] = {"label": label_of(cid, c), "path": dir_of(c), "status": st, "finding": False,
                        "kind": "external" if c.get("kind") == "external" else "component"}
    for k in sorted(set(oe) | set(ne)):
        st = "added" if k not in oe else "removed" if k not in ne else "same"
        g.edges[k] = {"weight": ne.get(k, oe.get(k)), "status": st}
    if focus:
        keep = focused(g, focus, depth)
        g.nodes = {c: v for c, v in g.nodes.items() if c in keep}
        g.edges = {k: v for k, v in g.edges.items() if k[0] in keep and k[1] in keep}
    return g


def renamed(oc: dict, oe: dict, nc: dict) -> tuple:
    """The old side with a component whose id changed but whose path did
    not under its new id, so a rename shows as changed, not as a removal
    and an addition with every edge flipped."""
    gone = {dir_of(c): cid for cid, c in oc.items() if cid not in nc and dir_of(c)}
    new = {dir_of(c): cid for cid, c in nc.items() if cid not in oc and dir_of(c)}
    ren = {gone[p]: new[p] for p in gone.keys() & new.keys()}
    if not ren:
        return oc, oe
    oc = {ren.get(c, c): ({**v, "_id": c} if c in ren else v) for c, v in oc.items()}
    es = {}
    for (a, b), w in oe.items():
        k = (ren.get(a, a), ren.get(b, b))
        es[k] = es.get(k, 0) + w
    return oc, es


def focused(g: Graph, focus, depth: int) -> set:
    seeds = set()
    for pat in focus:
        hit = {c for c in g.nodes if c == pat or fnmatch.fnmatchcase(c, pat)
               or g.nodes[c]["label"] == pat}
        if not hit:
            near = difflib.get_close_matches(pat, list(g.nodes), n=5, cutoff=0.5)
            raise DiagramError(f"no component matches {pat!r}" + (f"; did you mean {', '.join(near)}?" if near else ""))
        seeds |= hit
    keep, edge = set(seeds), list(g.edges)
    frontier = set(seeds)
    for _ in range(max(0, depth)):
        nxt = {b for a, b in edge if a in frontier} | {a for a, b in edge if b in frontier}
        frontier = nxt - keep
        keep |= nxt
    return keep


def nest(g: Graph) -> dict:
    """{id: parent id or None} for LikeC4, from the components' paths. A child that has a dependency on
    or from one of its ancestors is lifted to be that ancestor's sibling:
    LikeC4 does not allow a relationship between an element and its own
    ancestor."""
    par = parents({c: {"path": n.get("path")} for c, n in g.nodes.items()})

    def ancestors(c):
        out, seen = [], set()
        while par.get(c) and c not in seen:
            seen.add(c)
            c = par[c]
            out.append(c)
        return out

    for _ in range(len(g.nodes) + 1):
        moved = False
        for a, b in g.edges:
            for x, y in ((a, b), (b, a)):
                anc = ancestors(x)
                if y in anc:
                    child = ([x] + anc)[anc.index(y)]   # x's ancestor (or x) just below y
                    par[child] = par.get(y)
                    moved = True
        if not moved:
            break
    return {c: par.get(c) for c in g.nodes}


def check_size(g: Graph, max_nodes: int = MAX_NODES, max_edges: int = MAX_EDGES) -> None:
    if len(g.nodes) > max_nodes or len(g.edges) > max_edges:
        raise DiagramError(f"{len(g.nodes)} components and {len(g.edges)} dependencies are too many to draw "
                           f"(limit {max_nodes} and {max_edges}); use --collapse, --focus ID or --max-nodes N")


# ---------- text in each format ----------

HIDDEN = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")


def clean(s, limit: int = LABEL_MAX) -> str:
    """s on one line, without control, format (bidi overrides, zero-width)
    or unassigned characters, and at most limit characters long."""
    s = "".join(" " if unicodedata.category(ch) in HIDDEN else ch for ch in str(s))
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


MERMAID_SAFE = set(" _./:-+@,=()")


def mermaid_text(s) -> str:
    """A label for a quoted Mermaid node. Letters, digits and a few
    punctuation marks stay; anything else becomes _. No entity is written:
    Mermaid decodes entities before it builds HTML labels, so #60; would
    become < again."""
    return "".join(ch if ch.isalnum() or ch in MERMAID_SAFE else "_" for ch in clean(s))


def xml_text(s, limit: int = LABEL_MAX) -> str:
    s = clean(s, limit)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def c4_text(s, limit: int = 200) -> str:
    """A single-quoted LikeC4 string: no quote, backslash or newline."""
    return "'" + clean(s, limit).replace("\\", "/").replace("'", "’").replace('"', "”") + "'"


C4_KEYWORDS = {"specification", "model", "views", "view", "element", "tag", "relationship", "extend", "include",
               "exclude", "style", "of", "this", "it", "title", "description", "technology", "link", "global",
               "deployment", "dynamic", "with", "where", "and", "or", "not", "is", "autoLayout", "true", "false",
               "color", "shape", "icon", "border", "opacity", "notation", "metadata", "group", "predicate"}


def c4_ids(g: Graph) -> dict:
    """{component id: LikeC4 identifier}, unique, [a-z_][a-z0-9_]*."""
    out, used = {}, set()
    for c, n in g.nodes.items():
        base = re.sub(r"[^a-z0-9_]+", "_", n["label"].lower()).strip("_")[:40] or "c"
        if base[0].isdigit() or base in C4_KEYWORDS:
            base = "c_" + base
        x, i = base, 2
        while x in used:
            x, i = f"{base}_{i}", i + 1
        used.add(x)
        out[c] = x
    return out


# ---------- Mermaid ----------

COLORS = {"same": "#57606a", "added": "#1a7f37", "removed": "#cf222e", "changed": "#9a6700", "finding": "#cf222e"}
FILLS = {"same": "#ffffff", "added": "#dafbe1", "removed": "#ffebe9", "changed": "#fff8c5"}


def mermaid(g: Graph) -> str:
    ids = {c: f"n{i}" for i, c in enumerate(g.nodes)}
    lines = ["flowchart TB"]
    for c, n in g.nodes.items():
        mark = "⚠ " if n.get("finding") else ""
        pre = {"added": "+ ", "removed": "− ", "changed": "~ "}.get(n["status"], "") if g.diff else ""
        lines.append(f'  {ids[c]}["{pre}{mark}{mermaid_text(n["label"])}"]')
    styles = []
    for i, ((a, b), e) in enumerate(g.edges.items()):
        arrow = {"added": "==>", "removed": "-.->"}.get(e["status"], "-->")
        lines.append(f"  {ids[a]} {arrow} {ids[b]}")
        if e["status"] != "same":
            styles.append(f"  linkStyle {i} stroke:{COLORS[e['status']]}"
                          + (",stroke-width:2px" if e["status"] != "same" else ""))
    lines += styles
    used = {n["status"] for n in g.nodes.values()} - {"same"}
    for st in STATUSES[1:]:
        if st in used:
            dash = ",stroke-dasharray:4 3" if st == "removed" else ""
            lines.append(f"  classDef {st} fill:{FILLS[st]},stroke:{COLORS[st]},color:#1f2328{dash}")
            lines.append(f"  class {','.join(ids[c] for c, n in g.nodes.items() if n['status'] == st)} {st}")
    if any(n.get("finding") for n in g.nodes.values()):
        lines.append(f"  classDef finding stroke:{COLORS['finding']},stroke-width:3px")
        lines.append(f"  class {','.join(ids[c] for c, n in g.nodes.items() if n.get('finding'))} finding")
    return "\n".join(lines) + "\n"


MERMAID_LEGEND = ("Thick green arrows are new dependencies, dashed red ones are gone; + marks a new component, "
                  "− a removed one, ~ a renamed or moved one, ⚠ a component with a new finding.")


# ---------- LikeC4 ----------

C4_STYLE = {"added": ("green", "solid"), "removed": ("red", "dashed"), "changed": ("amber", "solid")}


def likec4(g: Graph) -> str:
    ids = c4_ids(g)
    parent = nest(g)
    kids = {}
    for c in g.nodes:
        kids.setdefault(parent[c], []).append(c)
    fqn = {}

    def path(c, seen=()):
        p = parent[c]
        return (path(p, seen + (c,)) + "." if p and p not in seen else "") + ids[c]

    for c in g.nodes:
        fqn[c] = path(c)
    out = ["// Generated by archplan diagram. Edit the model in archplan, not this file.", "",
           "specification {", "  element component", "  element external {", "    style {", "      color muted",
           "    }", "  }"]
    out += [f"  tag {t}" for t in STATUSES[1:]] + ["  tag finding", "}", "", "model {"]

    def emit(c, ind):
        n = g.nodes[c]
        body = []
        if n.get("path"):
            body.append(f"{ind}  description {c4_text(n['path'])}")
        tags = ([f"#{n['status']}"] if n["status"] != "same" else []) + (["#finding"] if n.get("finding") else [])
        if tags:
            body.append(f"{ind}  {' '.join(tags)}")
        if n["status"] in C4_STYLE:
            color, border = C4_STYLE[n["status"]]
            body += [f"{ind}  style {{", f"{ind}    color {color}", f"{ind}    border {border}", f"{ind}  }}"]
        for k in kids.get(c, []):
            body += emit(k, ind + "  ")
        head = f"{ind}{ids[c]} = {n['kind']} {c4_text(n['label'], LABEL_MAX)}"
        if not body:
            return [head]
        return [head + " {"] + [b for b in body if b.startswith(ind + "  #")] \
            + [b for b in body if not b.startswith(ind + "  #")] + [f"{ind}}}"]

    for c in kids.get(None, []):
        out += emit(c, "  ")
    if g.edges:
        out.append("")
    for (a, b), e in g.edges.items():
        rel = f"  {fqn[a]} -> {fqn[b]}"
        if e["status"] in C4_STYLE:
            color, line = C4_STYLE[e["status"]]
            out += [rel + " {", "    style {", f"      color {color}",
                    f"      line {line}", "    }", "  }"]
        else:
            out.append(rel)
    out += ["}", "", "views {", "", "  view index {", f"    title {c4_text(g.title)}", "    include *", "  }"]
    for c in g.nodes:
        if kids.get(c):
            out += ["", f"  view {ids[c]}_view of {fqn[c]} {{", f"    title {c4_text(g.nodes[c]['label'])}",
                    "    include *", "  }"]
    out += ["", "}"]
    return "\n".join(out) + "\n"


# ---------- layout ----------

CHAR_W, NODE_H, PAD_X, GAP_X, GAP_Y, MARGIN = 7.2, 36, 14, 28, 64, 24
DUMMY_BUDGET = 4000
SWEEPS = 12


def node_width(label: str) -> float:
    return max(80.0, len(label) * CHAR_W + 2 * PAD_X)


def layout(g: Graph, labels: dict) -> tuple:
    """A layered layout, top to bottom. Returns ({id: (x, y, w)}, [(a, b,
    [(x, y), ...])], width, height). Dummy ids are tuples."""
    nodes = list(g.nodes)
    out_e = {c: [] for c in nodes}
    for a, b in g.edges:
        out_e[a].append(b)
    # 1. break cycles: edges that close a DFS cycle are reversed for ranking.
    order, state, back = [], {}, set()
    for root in nodes:
        if root in state:
            continue
        stack = [(root, iter(out_e[root]))]
        state[root] = 1
        while stack:
            v, it = stack[-1]
            w = next(it, None)
            if w is None:
                state[v] = 2
                order.append(v)
                stack.pop()
            elif state.get(w) == 1:
                back.add((v, w))
            elif w not in state:
                state[w] = 1
                stack.append((w, iter(out_e[w])))
    dag = [(b, a) if (a, b) in back else (a, b) for a, b in g.edges]
    # 2. longest-path layers.
    rank = {c: 0 for c in nodes}
    succ = {c: [] for c in nodes}
    for a, b in dag:
        succ[a].append(b)
    for v in reversed(order):     # reverse post-order is a topological order of the DAG
        for w in succ[v]:
            rank[w] = max(rank[w], rank[v] + 1)
    # 3. dummy nodes for edges that span layers, within a budget.
    vert = {c: rank[c] for c in nodes}
    chains, budget = [], DUMMY_BUDGET
    adj = []
    for i, (a, b) in enumerate(g.edges):
        lo, hi = (a, b) if rank[a] <= rank[b] else (b, a)
        span = rank[hi] - rank[lo]
        chain = [lo]
        if span > 1 and budget >= span - 1:
            budget -= span - 1
            for k in range(1, span):
                d = ("d", i, k)
                vert[d] = rank[lo] + k
                chain.append(d)
        chain.append(hi)
        for x, y in zip(chain, chain[1:]):
            if vert[x] != vert[y]:
                adj.append((x, y))
        chains.append((a, b, chain if lo == a else chain[::-1]))
    # 4. order within layers: barycentre sweeps.
    layers = {}
    for v in sorted(vert, key=lambda v: (vert[v], str(v))):
        layers.setdefault(vert[v], []).append(v)
    up = {v: [] for v in vert}
    down = {v: [] for v in vert}
    for x, y in adj:
        if vert[x] < vert[y]:
            down[x].append(y)
            up[y].append(x)
        else:
            down[y].append(x)
            up[x].append(y)
    pos = {v: i for L in layers.values() for i, v in enumerate(L)}
    nl = len(layers)
    for s in range(SWEEPS):
        rng = range(1, nl) if s % 2 == 0 else range(nl - 2, -1, -1)
        for r in rng:
            L = layers[r]
            nb = up if s % 2 == 0 else down

            def bary(v):
                ns = nb[v]
                return sum(pos[u] for u in ns) / len(ns) if ns else pos[v]
            L.sort(key=lambda v: (bary(v), pos[v]))
            for i, v in enumerate(L):
                pos[v] = i
    # 5. coordinates: each layer centred, nodes spaced by width.
    width = {v: (node_width(labels[v]) if v in g.nodes else 8.0) for v in vert}
    row_w = {r: sum(width[v] for v in L) + GAP_X * (len(L) - 1) for r, L in layers.items()}
    W = max(row_w.values(), default=0) + 2 * MARGIN
    xy = {}
    for r, L in layers.items():
        x = MARGIN + (W - 2 * MARGIN - row_w[r]) / 2
        for v in L:
            xy[v] = (x + width[v] / 2, MARGIN + r * (NODE_H + GAP_Y) + NODE_H / 2, width[v])
            x += width[v] + GAP_X
    H = 2 * MARGIN + nl * NODE_H + max(0, nl - 1) * GAP_Y
    boxes = {c: xy[c] for c in nodes}
    routes = []
    for a, b, chain in chains:
        pts = [(xy[v][0], xy[v][1]) for v in chain]
        routes.append((a, b, pts))
    return boxes, routes, W, H


# ---------- SVG ----------

def svg(g: Graph) -> str:
    labels = {c: clean(("⚠ " if n.get("finding") else "") + n["label"]) for c, n in g.nodes.items()}
    boxes, routes, W, H = layout(g, labels)
    legend_h = 28 if g.diff else 0
    W, H = max(W, 320 if g.diff else 0), H + legend_h
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.0f}" height="{H:.0f}" '
           f'viewBox="0 0 {W:.0f} {H:.0f}" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" '
           'font-size="12">',
           f"<title>{xml_text(g.title, 200)}</title>",
           '<rect width="100%" height="100%" fill="#ffffff"/>', "<defs>"]
    for st in STATUSES:
        out.append(f'<marker id="a-{st}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                   f'orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="{COLORS[st]}"/></marker>')
    out.append("</defs>")
    edges = list(g.edges.values())
    for (a, b, pts), e in sorted(zip(routes, edges), key=lambda t: t[1]["status"] != "same"):
        st = e["status"]
        if (b, a) in g.edges:
            pts = offset(pts, 4)
        pts = clip(pts, boxes[a], boxes[b])
        d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        sw = "2.2" if st == "added" else "1.6" if st == "removed" else "1.2"
        dash = ' stroke-dasharray="5 4"' if st == "removed" else ""
        out.append(f'<path d="{d}" fill="none" stroke="{COLORS[st]}" stroke-width="{sw}"{dash} '
                   f'marker-end="url(#a-{st})"><title>{xml_text(g.nodes[a]["label"])} → '
                   f'{xml_text(g.nodes[b]["label"])} ({e["weight"]})</title></path>')
    for c, (x, y, w) in boxes.items():
        n = g.nodes[c]
        st = n["status"]
        stroke = COLORS["finding"] if n.get("finding") else COLORS[st] if st != "same" else "#8c959f"
        sw = 2.5 if n.get("finding") else 1.5 if st != "same" else 1
        dash = ' stroke-dasharray="5 4"' if st == "removed" else ""
        fill = "#f6f8fa" if n["kind"] == "external" and st == "same" else FILLS[st]
        tip = n["label"] + (f" ({n['path']})" if n.get("path") else "")
        out.append(f'<g><title>{xml_text(tip, 200)}</title>'
                   f'<rect x="{x - w / 2:.1f}" y="{y - NODE_H / 2:.1f}" width="{w:.1f}" height="{NODE_H}" rx="6" '
                   f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{dash}/>'
                   f'<text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" fill="#1f2328">'
                   f'{xml_text(labels[c])}</text></g>')
    if g.diff:
        y, x = H - 12, MARGIN
        for st, text in (("added", "added"), ("removed", "removed"), ("changed", "changed")):
            out.append(f'<rect x="{x}" y="{y - 10}" width="12" height="12" rx="2" fill="{FILLS[st]}" '
                       f'stroke="{COLORS[st]}"/><text x="{x + 17}" y="{y}" fill="#57606a">{text}</text>')
            x += 80
    out.append("</svg>")
    return "\n".join(out) + "\n"


def offset(pts: list, d: float) -> list:
    """pts moved d pixels to the right of their direction, so the two edges
    of a pair a -> b, b -> a do not draw over each other."""
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    n = math.hypot(x1 - x0, y1 - y0) or 1.0
    sx, sy = (y1 - y0) / n * d, (x0 - x1) / n * d
    return [(x + sx, y + sy) for x, y in pts]


def clip(pts: list, a: tuple, b: tuple) -> list:
    """Start and end the polyline on the boxes' borders instead of their centres."""
    if len(pts) < 2:
        return pts
    return [edge_point(a, pts[1])] + pts[1:-1] + [edge_point(b, pts[-2])]


def edge_point(box: tuple, toward: tuple) -> tuple:
    x, y, w = box
    dx, dy = toward[0] - x, toward[1] - y
    if dx == 0 and dy == 0:
        return x, y
    sx = (w / 2) / abs(dx) if dx else math.inf
    sy = (NODE_H / 2) / abs(dy) if dy else math.inf
    s = min(sx, sy)
    return x + dx * s, y + dy * s


# ---------- PNG ----------

PNG_HINT = ("PNG needs a rasterizer: install librsvg (`brew install librsvg`, `apt install librsvg2-bin`), "
            "ImageMagick, or `pip install cairosvg`; or use --format svg")
TIMEOUT = 60


def rasterizer() -> str | None:
    if importlib.util.find_spec("cairosvg") is not None:
        return "cairosvg"
    for tool in ("rsvg-convert", "magick"):  # not `convert`: on Windows that is the disk tool
        if shutil.which(tool):
            return tool
    return None


def png(svg_text: str, out: Path, scale: float = 2.0) -> str:
    """Write out as PNG from svg_text; returns the tool used. Raises
    DiagramError when no rasterizer is installed or it fails."""
    tool = rasterizer()
    if tool is None:
        raise DiagramError(PNG_HINT)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if tool == "cairosvg":
        import cairosvg  # type: ignore
        data = cairosvg.svg2png(bytestring=svg_text.encode("utf-8"), scale=scale, unsafe=False)
        write_bytes(out, data)
        return tool
    with tempfile.TemporaryDirectory(prefix="archplan-diagram-") as tmp:
        src, dst = Path(tmp) / "in.svg", Path(tmp) / "out.png"
        src.write_text(svg_text, encoding="utf-8")
        if tool == "rsvg-convert":
            argv = [shutil.which(tool), "--zoom", str(scale), "--format", "png", "--output", str(dst), str(src)]
        else:
            argv = [shutil.which(tool), "-density", str(int(96 * scale)), str(src), "png:" + str(dst)]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise DiagramError(f"{tool} failed: {e}") from e
        if r.returncode != 0 or not dst.is_file():
            raise DiagramError(f"{tool} failed: {(r.stderr or r.stdout).strip()[:300]}")
        write_bytes(out, dst.read_bytes())
    return tool


# ---------- files ----------

def write_bytes(p: Path, data: bytes) -> None:
    """Write p through a new temporary file next to it, so a symlink at p is
    replaced, not followed."""
    p = Path(p)
    if p.is_dir():
        raise DiagramError(f"{p} is a directory")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def render(g: Graph, fmt: str) -> str:
    if fmt == "mermaid":
        return mermaid(g)
    if fmt == "c4":
        return likec4(g)
    if fmt == "svg":
        return svg(g)
    raise DiagramError(f"unknown format {fmt!r}")


def format_of(path: str | None, fmt: str | None) -> str:
    if fmt:
        return fmt
    ext = Path(path).suffix.lower() if path else ""
    return {".c4": "c4", ".likec4": "c4", ".svg": "svg", ".png": "png", ".mmd": "mermaid",
            ".mermaid": "mermaid", ".md": "mermaid"}.get(ext, "mermaid")


def subgraph(g: Graph, keep) -> Graph:
    keep = set(keep)
    return Graph(nodes={c: v for c, v in g.nodes.items() if c in keep},
                 edges={k: v for k, v in g.edges.items() if k[0] in keep and k[1] in keep},
                 title=g.title, diff=g.diff, note=g.note)


def write_text(path, text: str) -> None:
    write_bytes(Path(path), text.encode("utf-8"))


# ---------- what a change did ----------

PR_NODES, PR_EDGES = 30, 60


def changed(old: dict, new: dict, marked=(), collapse: bool = False, touched=(), fits=None) -> tuple:
    """(diff Graph of what the PR changed, the set of its nodes): components
    added, removed or renamed, the ends of dependencies added or removed,
    the components in touched (those whose files changed) and their direct
    dependencies, and the dependencies between all of these, for context.
    External components count. Components in marked (those of new findings)
    are marked. When fits(graph) is false, the neighbours of touched and then
    touched itself are left out. (None, set()) when there is nothing to draw."""
    g = build(old, new, external=True, collapse=collapse, title="Dependencies")
    top = (lambda c, par=parents({**components(old, True), **components(new, True)}): top_of(c, par)) \
        if collapse else (lambda c: c)
    core = {c for c, n in g.nodes.items() if n["status"] != "same"}
    for (a, b), e in g.edges.items():
        if e["status"] != "same":
            core |= {a, b}
    touched = {top(c) for c in touched} & set(g.nodes)
    near = core | touched
    wide = near | {x for (a, b) in g.edges for x in (a, b) if a in touched or b in touched}
    marked = {top(c) for c in marked}
    sub, keep = None, set()
    for keep in dict.fromkeys(map(frozenset, (wide, near, core))):
        if not keep:
            continue
        sub = subgraph(g, keep)
        if fits is None or fits(sub):
            break
    if sub is None:
        return None, set()
    for c in marked:
        if c in sub.nodes:
            sub.nodes[c]["finding"] = True
    return sub, set(keep)
