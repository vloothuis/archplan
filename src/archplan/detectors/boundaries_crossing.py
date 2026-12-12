"""boundaries.subproject_crossing: code in one subproject depends on code in
another subproject that its "uses" does not list (docs/subprojects.md).

Subprojects that only talk over the wire, such as a client and a server,
should not import each other. A crossing the policy already forbids is left
to layers.policy, so one dependency gives one finding. Components without a
subproject (shown as Shared) are not checked."""

from __future__ import annotations

from collections import defaultdict

from ..core.policy import allowed
from .common import EXAMPLES, Weight, comp_name, evidence_file, finding, focus, plural

ID = "boundaries.subproject_crossing"
NAME = "Dependencies between subprojects"
GROUP = "boundaries"
NEEDS = {"deps"}
PARAMS = {}


def run(ctx, params) -> list:
    return crossing_findings(ctx.model, ctx.target)


def crossing_findings(model: dict, target: dict | None) -> list:
    from .common import graph
    subs = model.get("subprojects") or {}
    if len(subs) < 2:
        return []
    comps = model.get("components") or {}
    sub = {c: v.get("subproject") for c, v in comps.items() if isinstance(v, dict) and v.get("subproject") in subs}
    pairs = defaultdict(list)  # (from subproject, to subproject) -> [(a, b, edge)]
    for (a, b), e in sorted(graph(model).items()):
        sa, sb = sub.get(a), sub.get(b)
        if not sa or not sb or sa == sb or sb in (subs[sa].get("uses") or []):
            continue
        if target and not allowed(target, a, b):
            continue
        pairs[(sa, sb)].append((a, b, e))
    out = []
    for (sa, sb), edges in sorted(pairs.items()):
        refs = sum(e["weight"] for _, _, e in edges)
        ev = [x for _, _, e in edges for x in e["evidence"][:2]]
        na, nb = subs[sa].get("name") or sa, subs[sb].get("name") or sb
        comps_ = sorted({x for a, b, _ in edges for x in (a, b)})
        out.append(finding(
            ID, (sa, sb),
            f"{na} depends on {nb}, which its subproject does not list in \"uses\".",
            f"{plural(len(edges), 'dependency', 'dependencies')} ({plural(refs, 'reference')}), such as "
            + ", ".join(f"{comp_name(model, a)} → {comp_name(model, b)}" for a, b, _ in edges[:3]) + ".",
            "medium", f"subprojects.{sa}.uses in config.json",
            comps_[:EXAMPLES], [evidence_file(x) for x in ev],
            {"from_subproject": sa, "to_subproject": sb, "weight": refs,
             "edges": [{"from": a, "to": b, "weight": e["weight"], "evidence": e["evidence"][:3]}
                       for a, b, e in edges[:EXAMPLES]]},
            focus=[focus("components", comps_, [(a, b) for a, b, _ in edges])],
            weight=Weight(45, "dependency between subprojects")
            .repetition(refs, "references", per=3, cap=12, single=-6)
            .spread(len(edges), "component pairs", per=4, cap=10)))
    return out
