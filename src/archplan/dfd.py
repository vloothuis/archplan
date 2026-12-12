"""The data flow diagram skeleton: processes, data stores, outside parties
and the flows between them, with the trust boundary each flow crosses.

- Processes are the deployable units (deploy.py). Each holds the components
  its code reaches.
- Data stores are the database the schema describes, stores and queues named
  by client libraries the code depends on (redis, boto3, celery, ...), and
  infrastructure services of a compose file. A queue is a data store here.
- Outside parties (external entities) are the callers of entry points (HTTP
  clients, operators at a terminal, senders of outside input) and third-party
  APIs the code calls through client libraries.
- Flows go from the party that starts them to the other: requests into
  entry points, reads and writes of tables, calls of APIs, traced HTTP or
  queue hops between processes.

build(model, root, ...) -> {"version", "nodes", "flows", "warnings",
"notes", "sources"}. See format/dfd.md for the fields and the
boundaries module for how each flow's boundary is set."""

from __future__ import annotations

import re

from . import boundaries as bnd
from . import deploy
from .core.hotspots import Mapper

VERSION = 1
MAX_FLOWS = 2000
MAX_CARRIES = 20
MAX_EVIDENCE = 10
MAX_ENTRIES = 200

# Client libraries by what they talk to: (pattern on a name segment, kind, tech).
LIBS = [
    (r"psycopg2?|psycopg_binary|asyncpg|pg8000|sqlalchemy|pymysql|mysqlclient|mysql-connector|mysqldb|"
     r"postgrex|myxql|ecto_sql|pgx|pq|go-sql-driver|gorm|pg|mysql2?|sequelize|typeorm|knex|prisma|"
     r"@prisma|drizzle-orm|sqlx|diesel|tortoise|peewee|pony", "store", "database"),
    (r"pymongo|motor|mongoose|mongodb|mongo-driver|mongodb_driver|mongoengine", "store", "mongodb"),
    (r"elasticsearch|opensearch|opensearch-py|meilisearch|typesense|elastix", "store", "search"),
    (r"redis|redis-py|aioredis|ioredis|go-redis|redix|pymemcache|memcache|memcachex|python-memcached", "store",
     "cache"),
    (r"boto3|botocore|aiobotocore|aws-sdk|@aws-sdk|aws-sdk-go|aws-sdk-go-v2|ex_aws|ex_aws_s3|minio|"
     r"google-cloud-storage|azure-storage-blob|s3fs", "store", "object storage"),
    (r"celery|kombu|pika|aio-pika|aiokafka|kafka|kafka-python|confluent_kafka|confluent-kafka|rq|dramatiq|"
     r"huey|bullmq|bull|amqplib|amqp|nats|nats-py|sarama|kafka-go|broadway|broadway_kafka|broadway_rabbitmq|"
     r"kafka_ex|brod|gnat|sqs|pubsub|google-cloud-pubsub", "queue", "queue"),
    (r"requests|httpx|aiohttp|urllib3|httplib2|grpcio|grpc|tesla|httpoison|finch|req|mint|axios|node-fetch|"
     r"got|undici|superagent|resty|stripe|stripity_stripe|twilio|sendgrid|mailgun|postmark|slack_sdk|slack-sdk|"
     r"openai|anthropic|swoosh|bamboo|googleapis|google-api-python-client|firebase-admin|sentry-sdk|"
     r"sentry|paypalrestsdk|braintree|plaid|github|pygithub|octokit|smtplib|ex_twilio|oauthlib|authlib|"
     r"python-jose|ueberauth", "api", None),
]
LIBS = [(re.compile(rf"^(?:{p})$"), k, t) for p, k, t in LIBS]
LOCAL_VIA = {"go", "goroutine", "thread", "task", "spawn", "async", "process", "genserver", "cast", "call",
             "send", "local", "inline"}
EXTERNALS = {
    "external:http-client": ("HTTP client", "Whoever sends requests to the HTTP routes"),
    "external:client": ("Caller", "Whoever calls the declared entry points"),
    "external:operator": ("Operator", "A person or job running a command-line program"),
    "external:source": ("Outside input", "Webhook bodies, queue messages, uploads and other input from outside"),
}


def seg_match(name: str):
    """(kind, tech, lib) for an external component named after a client library."""
    n = name.lower()
    segs = [s for s in re.split(r"[/:]", n) if s and not re.fullmatch(r"v\d+", s)]
    cands = [n] + segs[-2:] + [segs[-1].split(".")[0]] if segs else [n]
    for c in cands:
        for rx, kind, tech in LIBS:
            if rx.match(c):
                return kind, tech, c
    return None


def decls(model: dict, kind: str, key: str) -> list:
    return [d for d in model.get("declarations") or []
            if isinstance(d, dict) and (d.get("target") or {}).get("kind") == kind and d.get("key") == key]


def short(fid: str) -> str:
    s = fid.rsplit(":", 1)[-1] if ":" in fid else fid
    s = re.sub(r"/\d+$", "", s)
    return re.split(r"[.#]", s)[-1]


class Builder:
    def __init__(self, model: dict, root, exclude=None, entries=None, units=None):
        self.model = model
        self.comps = model.get("components") or {}
        self.internal = {c for c, v in self.comps.items() if (v or {}).get("kind") != "external"}
        self.mapper = Mapper(self.comps)
        self.units = units if units is not None else deploy.units(root, model, exclude)
        self.entries = entries or []
        self.nodes, self.flows = {}, {}
        self.warnings = list(self.units.get("warnings") or [])
        self.notes = []
        self.proc_of = {}  # component -> [process ids]

    # ---------- nodes ----------

    def node(self, nid: str, kind: str, name: str, **kw) -> dict:
        if nid not in self.nodes:
            self.nodes[nid] = {"id": nid, "kind": kind, "name": name, **kw}
        return self.nodes[nid]

    def comp(self, file: str | None) -> str | None:
        return self.mapper(file.strip("/")) if file else None

    def processes(self):
        zones = {d["target"].get("id"): d.get("value") for d in decls(self.model, "component", "zone")}
        units = self.units.get("units") or []
        for u in units:
            z = {zones.get(c) for c in u["roots"]}
            self.node(f"process:{u['name']}", "process", u["name"], via=u["via"], sources=u["sources"],
                      roots=u["roots"], components=u["components"], depends=u.get("depends") or [],
                      **({"zone": z.pop()} if len(z) == 1 and None not in z else {}), entries=[])
        if not units:
            name = deploy.slug((self.model.get("source") or {}).get("repo", "").split("/")[-1] or "app")
            comps = sorted(self.internal)
            self.node(f"process:{name}", "process", name, via="unknown", sources=[], roots=comps, components=comps,
                      depends=[], inferred=True, entries=[])
            self.notes.append("No deployable unit found (Procfile, Dockerfile, compose, mix.exs, manage.py, "
                              "pyproject scripts, package.json, Go main): all code is one process.")
        for n in self.nodes.values():
            for c in n["components"]:
                self.proc_of.setdefault(c, []).append(n["id"])
        left = sorted(self.internal - set(self.proc_of))
        if units and left:
            self.node("process:unassigned", "process", "unassigned code", via="unknown", sources=[], roots=left,
                      components=left, depends=[], unassigned=True, entries=[])
            for c in left:
                self.proc_of[c] = ["process:unassigned"]
            self.warnings.append(f"{len(left)} component(s) are in no deployable unit: "
                                 f"{', '.join(left[:8])}{', …' if len(left) > 8 else ''}")

    def procs(self, comp: str | None, via: str | None = None) -> list:
        ps = self.proc_of.get(comp) or []
        if via:
            pref = [p for p in ps if self.nodes[p].get("via") == via]
            return pref or ps
        return ps

    # ---------- flows ----------

    def flow(self, a: str, b: str, kind: str, carries=(), evidence=(), functions=(), entry=None) -> dict | None:
        fid = f"{a}>{b}"
        if fid not in self.flows:
            if len(self.flows) >= MAX_FLOWS:
                return None
            self.flows[fid] = {"id": fid, "from": a, "to": b, "kinds": [], "carries": [], "evidence": [],
                               "functions": []}
        f = self.flows[fid]
        if kind not in f["kinds"]:
            f["kinds"].append(kind)
        for k, vals, cap in (("carries", carries, MAX_CARRIES), ("evidence", evidence, MAX_EVIDENCE),
                             ("functions", functions, MAX_ENTRIES)):
            for v in vals:
                if v and v not in f[k] and len(f[k]) < cap:
                    f[k].append(v)
        if entry is not None:
            es = f.setdefault("entries", [])
            if len(es) < MAX_ENTRIES and not any(x["id"] == entry["id"] for x in es):
                es.append(entry)
        return f

    def params(self, fid: str) -> list:
        sig = self.sigs.get(fid)
        return [p["type"] for p in (sig or {}).get("params") or [] if isinstance(p, dict) and p.get("type")]

    def inbound(self):
        self.sigs = {s["id"]: s for s in self.model.get("signatures") or [] if isinstance(s, dict)
                     and isinstance(s.get("id"), str)}
        auth = {}
        for d in decls(self.model, "entrypoint", "auth"):
            at = d.get("at") or {}
            auth[d["target"].get("id")] = {"auth": d.get("value"), **({"reason": d["reason"]} if d.get("reason") else {}),
                                           "file": at.get("file"), "line": at.get("line"),
                                           "name": at.get("name") or short(d["target"].get("id") or "")}
        used = set()
        for r in self.model.get("routes") or []:
            if not isinstance(r, dict):
                continue
            comp = r.get("component") or self.comp(r.get("file"))
            hid = r.get("handler") or f"{r.get('file')}:{r.get('line')}"
            a = auth.get(hid) or next((v for k, v in auth.items() if v["file"] == r.get("file")
                                       and v["name"] == short(hid)), None)
            if a:
                used.add(id(a))
            route = f"{r.get('method') or '*'} {r.get('pattern') or '?'}"
            e = {"id": hid, "name": short(hid), "via": "http", "route": route, "file": r.get("file"),
                 "line": r.get("line"), "component": comp, **({k: a[k] for k in ("auth", "reason") if k in a}
                                                              if a else {})}
            for p in self.procs(comp, "http"):
                self.flow("external:http-client", p, "request", [route, *self.params(hid)],
                          [f"{r.get('file')}:{r.get('line')}" if r.get("line") else r.get("file")], [hid], e)
        http_handlers = {m.get("handler") for s in (self.model.get("sequences") or {}).values() if isinstance(s, dict)
                         for m in s.get("messages") or [] if isinstance(m, dict) and m.get("handler")}
        for tid, a in sorted(auth.items(), key=lambda x: str(x[0])):
            if id(a) in used or not tid:
                continue
            comp = self.comp(a["file"])
            via = "http" if tid in http_handlers else "call"
            e = {"id": tid, "name": a["name"], "via": via, "file": a["file"], "line": a["line"], "component": comp,
                 **{k: a[k] for k in ("auth", "reason") if k in a}}
            ext = "external:http-client" if via == "http" else "external:client"
            for p in self.procs(comp, "http"):
                self.flow(ext, p, "request", self.params(tid), [f"{a['file']}:{a['line']}" if a["file"] else None],
                          [tid], e)
        for d in decls(self.model, "function", "source"):
            at = d.get("at") or {}
            tid, comp = d["target"].get("id"), self.comp(at.get("file"))
            e = {"id": tid, "name": at.get("name") or short(tid or ""), "via": "source", "file": at.get("file"),
                 "line": at.get("line"), "component": comp}
            for p in self.procs(comp, "worker"):
                self.flow("external:source", p, "input", self.params(tid), [at.get("file")], [tid], e)
        # Command-line programs and Django management commands.
        for n in list(self.nodes.values()):
            if n["kind"] == "process" and n.get("via") == "cli":
                for s in n["sources"]:
                    e = {"id": f"{n['name']}", "name": n["name"], "via": "cli", "command": s.get("command"),
                         "file": s.get("file"), "line": s.get("line")}
                    self.flow("external:operator", n["id"], "command", [], [s.get("file")], [], e)
        for c in self.units.get("commands") or []:
            comp = self.comp(c["file"])
            e = {"id": f"manage.py {c['name']}", "name": c["name"], "via": "cli", "file": c["file"], "component": comp}
            for p in self.procs(comp):
                self.flow("external:operator", p, "command", [], [c["file"]], [e["id"]], e)

    def traced_hops(self):
        """Process to process: traced HTTP calls and queue hops between components of different units."""
        types = self.model.get("types") or {}

        def part(p):
            return p if p in self.comps else (types.get(p) or {}).get("component") if isinstance(types.get(p), dict) \
                else None
        for sid, s in sorted((self.model.get("sequences") or {}).items()):
            if not isinstance(s, dict):
                continue
            for m in s.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                via = str(m.get("via") or "").lower()
                http = via == "http" or isinstance(m.get("route"), dict)
                if not (http or (m.get("async") and via and via not in LOCAL_VIA)):
                    continue
                a, b = part(m.get("from")), part(m.get("to"))
                pa, pb = self.procs(a), self.procs(b, "http" if http else None)
                if not pa or not pb or set(pa) & set(pb):
                    continue
                r = m.get("route") or {}
                carry = f"{r.get('method') or '*'} {r.get('path')}" if r.get("path") else (m.get("label") or "")[:80]
                for x in pa:
                    for y in pb:
                        if http:
                            e = {"id": m.get("handler") or carry, "name": short(m.get("handler") or carry),
                                 "via": "http", "route": carry, "component": b, "sequence": sid}
                            self.flow(x, y, "request", [carry], [], [m.get("handler")], e)
                        else:
                            q = self.node(f"store:queue-{deploy.slug(via)}", "store", f"{via} queue", tech="queue",
                                          queue=True)
                            self.flow(x, q["id"], "publish", [carry], [], [])
                            self.flow(y, q["id"], "consume", [carry], [], [])

    def stores(self):
        infra = {}
        for i in self.units.get("infra") or []:
            kind = "store" if i["kind"] in ("store", "queue") else "external"
            nid = f"{kind}:{i['name']}"
            infra[i["name"]] = self.node(nid, kind, i["name"], tech=i["tech"], image=i.get("image"),
                                         sources=[{"kind": "compose", "file": i["file"], "line": i["line"]}],
                                         **({"queue": True} if i["kind"] == "queue" else {}))
        for n in list(self.nodes.values()):
            if n["kind"] == "process":
                for d in n.get("depends") or []:
                    if d in infra:
                        self.flow(n["id"], infra[d]["id"], "uses", [], [infra[d]["sources"][0]["file"]], [])

        def by_tech(tech):
            hits = [x for x in infra.values() if x.get("tech") == tech or (tech == "database" and x.get("tech") in
                                                                             ("postgres", "mysql", "database"))]
            return hits[0] if len(hits) == 1 else None
        sch = self.model.get("schema") or {}
        tables = sch.get("tables") or {}
        if tables:
            kinds = sorted({s.get("kind") for s in sch.get("sources") or [] if isinstance(s, dict) and s.get("kind")})
            db = by_tech("database")
            colocated = kinds == ["sqlite"]
            if db is None:
                db = self.node("store:database", "store", "database", tech="/".join(kinds) or "database",
                               **({"colocated": True} if colocated else {}))
            db["tables"] = sorted(tables)[:500]
            for a in sch.get("access") or []:
                if not isinstance(a, dict):
                    continue
                mode = a.get("mode")
                for p in self.procs(a.get("component")):
                    self.flow(p, db["id"], "write" if mode == "write" else "read" if mode == "read" else "read/write",
                              [a.get("table")], a.get("evidence") or [], [])
        # Client libraries the code depends on.
        ext = {c: v for c, v in self.comps.items() if (v or {}).get("kind") == "external"}
        for d in self.model.get("dependencies") or []:
            if not isinstance(d, dict) or d.get("to") not in ext or d.get("from") not in self.internal:
                continue
            hit = seg_match(d["to"]) or seg_match((ext[d["to"]] or {}).get("name") or "")
            if not hit:
                continue
            kind, tech, lib = hit
            if kind == "api":
                target = self.node(f"external:{deploy.slug(lib)}", "external", lib, tech="api", library=d["to"])
                fk = "call"
            else:
                target = by_tech(tech) if tech != "queue" else next(
                    (x for x in infra.values() if x.get("queue")), None)
                if target is None:
                    target = self.node(f"store:{deploy.slug(lib)}", "store", lib, tech=tech, library=d["to"],
                                       **({"queue": True} if kind == "queue" else {}))
                fk = "publish/consume" if kind == "queue" else "read/write"
            for p in self.procs(d["from"]):
                self.flow(p, target["id"], fk, [lib], d.get("evidence") or [], [])

    def build(self) -> dict:
        self.processes()
        self.inbound()
        self.traced_hops()
        self.stores()
        for nid in {f["from"] for f in self.flows.values()} | {f["to"] for f in self.flows.values()}:
            if nid in EXTERNALS:
                self.node(nid, "external", EXTERNALS[nid][0], doc=EXTERNALS[nid][1])
        for f in self.flows.values():
            if f.get("entries"):
                for e in f["entries"]:
                    n = self.nodes.get(f["to"])
                    if n is not None and n["kind"] == "process" and e["id"] not in {x["id"] for x in n["entries"]}:
                        n["entries"].append({k: e[k] for k in ("id", "name", "via", "route", "auth") if e.get(k)})
        markers = []
        for d in decls(self.model, "function", "boundary"):
            at = d.get("at") or {}
            markers.append({"id": d.get("value"), "function": d["target"].get("id"), "file": at.get("file"),
                            "line": d.get("line")})
        flows = sorted(self.flows.values(), key=lambda f: f["id"])
        bnd.resolve(flows, self.nodes, self.entries, markers)
        if not self.model.get("routes"):
            self.notes.append("The model has no routes (only the Go exporter writes them); HTTP entry points come "
                              "from declared entry points and traces.")
        if not self.model.get("sequences"):
            self.notes.append("The model has no sequences, so no traced hops between processes.")
        if len(self.flows) >= MAX_FLOWS:
            self.warnings.append(f"more than {MAX_FLOWS} flows; the rest are left out")
        order = {"process": 0, "store": 1, "external": 2}
        nodes = sorted(self.nodes.values(), key=lambda n: (order[n["kind"]], n["id"]))
        for n in nodes:
            n.pop("depends", None)
        counts = {}
        for f in flows:
            counts[f["boundary"]["state"]] = counts.get(f["boundary"]["state"], 0) + 1
        return {"version": VERSION, "nodes": nodes, "flows": flows, "counts": counts,
                "sources": self.units.get("files") or [], "notes": self.notes, "warnings": self.warnings[:100]}


def build(model: dict, root, exclude=None, entries=None, units=None) -> dict:
    return Builder(model, root, exclude, entries, units).build()


def for_project(p) -> dict:
    """The DFD of a project's as-is model, with its boundary entries applied."""
    from .core.project import ProjectError, read_json
    model = read_json(p.model_path)
    if not model:
        raise ProjectError("no model yet; run the export first")
    entries, warnings = bnd.Boundaries(p.dir).entries()
    out = build(model, p.root, p.exclude, entries)
    out["warnings"] = warnings + out["warnings"]
    out["entries"] = [{**e, "fingerprint": bnd.fingerprint(e)} for e in entries]
    return out


CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]")


def safe(s) -> str:
    """Text from the repository, made safe for a terminal: no escape sequences or line breaks."""
    return CONTROL.sub(" ", str(s))


def text(d: dict) -> str:
    """A short report for people. Every string can come from the repository,
    so each line goes through safe()."""
    return "\n".join(safe(x) for x in _text(d).split("\n"))


def _text(d: dict) -> str:
    names = {n["id"]: n["name"] for n in d["nodes"]}
    lines = []
    for kind, title in (("process", "Processes"), ("store", "Data stores"), ("external", "Outside parties")):
        ns = [n for n in d["nodes"] if n["kind"] == kind]
        if not ns:
            continue
        lines.append(f"{title}:")
        for n in ns:
            extra = ""
            if kind == "process":
                extra = f"  {len(n['components'])} components, {len(n['entries'])} entry points" + \
                    (f", zone {n['zone']}" if n.get("zone") else "") + (" (inferred)" if n.get("inferred") else "")
            elif n.get("tech"):
                extra = f"  {n['tech']}" + (f", {len(n['tables'])} tables" if n.get("tables") else "") + \
                    (" (in-process)" if n.get("colocated") else "")
            lines.append(f"  {n['id']:<32}{extra}")
        lines.append("")
    lines.append("Flows (boundary):")
    for f in d["flows"]:
        b = f["boundary"]
        label = {"declared": f"crosses {b.get('name')}", "trusted": f"trusted ({b.get('name')})",
                 "colocated": "in-process", "undeclared": "crosses an undeclared boundary"}[b["state"]]
        carry = ", ".join(f["carries"][:4]) + (", …" if len(f["carries"]) > 4 else "")
        lines.append(f"  {names.get(f['from'], f['from'])} → {names.get(f['to'], f['to'])}  [{'/'.join(f['kinds'])}]"
                     f"  {label}" + (f"  carries {carry}" if carry else ""))
        if b.get("unconfirmed"):
            lines.append(f"      unconfirmed: {', '.join(x['id'] + ' (' + x['status'] + ')' for x in b['unconfirmed'])}")
    if d.get("notes") or d.get("warnings"):
        lines.append("")
    lines += [f"Note: {x}" for x in d.get("notes") or []]
    lines += [f"Warning: {x}" for x in d.get("warnings") or []]
    return "\n".join(lines)


# ---------- the human's decisions ----------

def matched(d: dict, entry: dict) -> list:
    """The ids of the flows an entry's globs match in the DFD now."""
    return [f["id"] for f in d["flows"] if bnd.matches(entry, f)]


def confirm(p, eid: str, expect: str | None = None) -> dict:
    """Confirm an entry for the flows it matches now. Only a person does this
    (the editor or the CLI); the agent proposes. expect is the fingerprint of
    the entry the person saw: the confirm is refused when it changed since."""
    store = bnd.Boundaries(p.dir)
    entry = store.get(eid)
    if expect is not None and bnd.fingerprint(entry) != expect:
        raise bnd.Conflict(f"{eid} changed since you looked at it; review it again")
    flows = matched(for_project(p), entry)
    if not flows:
        raise bnd.BoundaryError(f"{eid} matches no flow of the data flow diagram; fix its flows first")
    return store.confirm(eid, flows, bnd.fingerprint(entry))


def save(p, entry: dict) -> dict:
    """Save a person's edit of an entry, confirmed for the flows it matches now."""
    e = bnd.check({**entry, "status": "proposed"})
    flows = matched(for_project(p), e)
    if not flows:
        raise bnd.BoundaryError(f"{e['id']} matches no flow of the data flow diagram")
    return bnd.Boundaries(p.dir).save(e, flows)


def entries_text(entries: list, warnings: list) -> str:
    return "\n".join(safe(x) for x in _entries_text(entries, warnings).split("\n"))


def _entries_text(entries: list, warnings: list) -> str:
    lines = []
    for e in entries:
        lines.append(f"{e['id']:<24} {e['kind']:<9} {e['status']:<10} {e['name']}")
        for f in e["flows"]:
            lines.append(f"    {f['from']} → {f['to']}")
        if e.get("description"):
            lines.append(f"    {e['description'][:200]}")
        for x in e.get("assumptions") or []:
            lines.append(f"    assumes: {x}")
        for c in e.get("controls") or []:
            lines.append(f"    control: {c['kind']}" + (f" ({c['text']})" if c.get("text") else ""))
        if e["status"] == "confirmed":
            lines.append(f"    confirmed for {len(e.get('confirmed_flows') or [])} flow(s)")
    if not entries:
        lines.append("No boundary entries. Every flow crosses an undeclared boundary (worst case).")
    lines += [f"Warning: {w}" for w in warnings]
    return "\n".join(lines)
