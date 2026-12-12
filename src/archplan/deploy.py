"""Deployable units: the processes a repository runs, read from its config.

A unit is a program that runs on its own: a web server, a worker, a CLI. The
code it runs is the components its command names (the roots) and every
internal component they reach over dependencies, because code a process
imports runs in that process.

Sources, read as text and never run:

  Procfile                         `name: command`
  Dockerfile, Dockerfile.<name>,   the last CMD and ENTRYPOINT
  <name>.Dockerfile
  docker-compose.yml, compose.yml  services with `build` are processes; services
                                   with only `image` are infrastructure: a
                                   database, a cache, a queue or another service
  mix.exs                          `releases:`, else the project as one process
  manage.py                        a Django process; management commands are
                                   its CLI entry points
  pyproject.toml                   [project.scripts], [tool.poetry.scripts]
  package.json                     `bin` and `scripts.start`
  cmd/<name>/main.go, main.go      Go programs

units(root, model) -> {"units": [...], "infra": [...], "commands": [...],
"warnings": [...]}. See format/dfd.md."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
from pathlib import Path

from .core.hotspots import Mapper
from .core.safeio import inside, model_base, prefix_of, read_file, walk

MAX_FILE = 256 * 1024
MAX_UNITS = 50
MAX_SERVICES = 100
MAX_FILES = 20_000  # files looked at while searching for config
DEPTH = 3  # folders below the root searched for config
SKIP = {".git", "node_modules", "deps", "_build", "build", "dist", "vendor", "__pycache__", ".venv", "venv",
        ".archplan", ".ignored", "target", "tests", "test", "testdata", "fixtures", "examples", "docs"}
NAME = re.compile(r"[^a-z0-9_.-]+")

# Infrastructure images by the name of the image: (kind, tech).
IMAGES = [
    (re.compile(r"postgres|postgis|timescale"), "store", "postgres"),
    (re.compile(r"mysql|mariadb|percona"), "store", "mysql"),
    (re.compile(r"mongo"), "store", "mongodb"),
    (re.compile(r"elasticsearch|opensearch|meilisearch|typesense|solr"), "store", "search"),
    (re.compile(r"cassandra|scylla|couchdb|clickhouse|influxdb|neo4j|cockroach"), "store", "database"),
    (re.compile(r"minio|localstack|azurite|fake-gcs"), "store", "object storage"),
    (re.compile(r"redis|valkey|keydb|memcached|dragonfly"), "store", "cache"),
    (re.compile(r"rabbitmq|kafka|redpanda|nats|activemq|pulsar|zookeeper|mosquitto|emqx"), "queue", "queue"),
    (re.compile(r"mailhog|mailpit|smtp|maildev"), "external", "mail"),
]


def slug(s: str) -> str:
    return NAME.sub("-", str(s).lower()).strip("-.")[:60] or "app"


def read(base: Path, rel: str) -> str | None:
    fp = inside(base, rel)
    if fp is None:
        return None
    try:
        return read_file(fp, MAX_FILE, truncate=True)
    except OSError:
        return None


def config_files(root: Path, exclude=None) -> list:
    """Repository-relative paths of the config files units come from, at most DEPTH folders down."""
    out, n = [], 0
    for d, dirs, names in walk(root, SKIP, exclude=exclude):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        level = 0 if rel == "." else rel.count("/") + 1
        if level >= DEPTH:
            dirs[:] = []
        for name in names:
            n += 1
            if n > MAX_FILES:
                return out + [None]  # None: the search stopped early
            low = name.lower()
            if (name in ("Procfile", "mix.exs", "manage.py", "pyproject.toml", "package.json", "main.go")
                    or low == "dockerfile" or low.startswith("dockerfile.") or low.endswith(".dockerfile")
                    or low in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")):
                out.append(name if rel == "." else f"{rel}/{name}")
    return sorted(out)


# ---------- a small YAML reader for compose files ----------
#
# Block mappings, block lists and flow lists of scalars: enough for
# `services`. No anchors, aliases, tags or merge keys, so a hostile file
# cannot make it expand anything.

KEY = re.compile(r'^("(?:[^"\\]|\\.)*"|\'[^\']*\'|[^\s#:"\'][^:#]*):(?:\s+(.*))?$')
MAX_LINE = 4096  # longer lines are cut before any regex sees them
MAX_DEPTH = 12


def _strip_comment(s: str) -> str:
    q = None
    for i, ch in enumerate(s):
        if q:
            q = None if ch == q else q
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def scalar(s: str):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        try:
            return [str(x) for x in shlex.split(s[1:-1].replace(",", " "))]
        except ValueError:
            return [x.strip().strip("\"'") for x in s[1:-1].split(",") if x.strip()]
    return s


def yaml_lines(text: str) -> list:
    out = []
    for raw in text.split("\n")[:20_000]:
        line = _strip_comment(raw.rstrip("\r")[:MAX_LINE])
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        out.append((len(line) - len(line.lstrip(" ")), line.strip()))
    return out


def _block(lines, i, indent, depth):
    if depth > MAX_DEPTH:
        j = i
        while j < len(lines) and lines[j][0] >= indent:
            j += 1
        return None, j
    if lines[i][1].startswith("- ") or lines[i][1] == "-":
        return _list(lines, i, indent, depth)
    return _map(lines, i, indent, depth)


def _value(lines, i, indent, rest, depth):
    """The value after `key:` at line i-1: rest, a block scalar, or a nested block."""
    if rest in ("|", ">", "|-", ">-", "|+", ">+"):
        parts = []
        while i < len(lines) and lines[i][0] > indent:
            parts.append(lines[i][1])
            i += 1
        return (" " if rest.startswith(">") else "\n").join(parts), i
    if rest:
        return scalar(rest), i
    if i < len(lines) and (lines[i][0] > indent or (lines[i][0] == indent and lines[i][1].startswith("-"))):
        return _block(lines, i, lines[i][0], depth + 1)
    return None, i


def _map(lines, i, indent, depth):
    out = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("-"):
        m = KEY.match(lines[i][1])
        i += 1
        if not m:
            continue
        key = scalar(m.group(1).rstrip())
        out[key], i = _value(lines, i, indent, (m.group(2) or "").strip(), depth)
    while i < len(lines) and lines[i][0] > indent:  # lines this reader does not understand
        i += 1
    return out, i


def _list(lines, i, indent, depth):
    out = []
    while i < len(lines) and lines[i][0] == indent and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
        item = lines[i][1][1:].strip()
        if KEY.match(item) and not item.startswith(("'", '"')):
            sub = [(indent + 2, item)]
            j = i + 1
            while j < len(lines) and lines[j][0] > indent:
                sub.append(lines[j])
                j += 1
            out.append(_map(sub, 0, indent + 2, depth + 1)[0])
            i = j
        elif item:
            out.append(scalar(item))
            i += 1
        else:
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                v, i = _block(lines, i, lines[i][0], depth + 1)
                out.append(v)
    return out, i


def yaml(text: str):
    lines = yaml_lines(text)
    if not lines:
        return {}
    return _block(lines, 0, lines[0][0], 0)[0]


# ---------- the config readers ----------

def words(cmd) -> list:
    """A command as a list of words."""
    if isinstance(cmd, list):
        return [str(x) for x in cmd]
    if not isinstance(cmd, str):
        return []
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.split()


def dockerfile_command(text: str) -> tuple:
    """(command words, line) of the last stage's ENTRYPOINT and CMD."""
    joined, start, entry, cmd = [], None, None, None
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        parts, n = [lines[i].rstrip("\r")[:MAX_LINE]], i + 1
        while parts[-1].endswith("\\") and i + 1 < len(lines) and len(parts) < 200:
            i += 1
            parts[-1] = parts[-1][:-1]
            parts.append(lines[i].strip()[:MAX_LINE])
        line = " ".join(parts)
        i += 1
        m = re.match(r"^\s*(FROM|CMD|ENTRYPOINT)\s+(.*)$", line, re.I)
        if not m:
            continue
        kw, rest = m.group(1).upper(), m.group(2).strip()
        if kw == "FROM":
            entry = cmd = None
            continue
        try:
            val = json.loads(rest) if rest.startswith("[") else None
        except ValueError:
            val = None
        val = [str(x) for x in val] if isinstance(val, list) else words(rest)
        if kw == "CMD":
            cmd, start = (val, n)
        else:
            entry, start = (val, n)
    joined = (entry or []) + (cmd or [])
    return joined, start


def procfile(text: str) -> list:
    out = []
    for n, line in enumerate(text.split("\n"), 1):
        m = re.match(r"^([A-Za-z0-9_-]{1,100}):(.*)$", line[:MAX_LINE])
        if m and m.group(2).strip():
            out.append((m.group(1), m.group(2).strip(), n))
    return out


def toml_section(text: str, names: tuple) -> list:
    """[(key, value, line)] of string assignments in the given [sections]."""
    out, on = [], False
    for n, line in enumerate(text.split("\n"), 1):
        s = line[:MAX_LINE].strip()
        if s.startswith("["):
            on = s.strip("[] ") in names
            continue
        m = re.match(r'^["\']?([A-Za-z0-9_.-]+)["\']?\s*=\s*["\']([^"\']+)["\']', s) if on else None
        if m:
            out.append((m.group(1), m.group(2), n))
    return out


def bracket(text: str, i: int) -> int:
    """The index after the bracket that closes the one at i."""
    d, q = 0, None
    for j in range(i, len(text)):
        ch = text[j]
        if q:
            q = None if ch == q else q
        elif ch == '"':
            q = ch
        elif ch in "[({":
            d += 1
        elif ch in "])}":
            d -= 1
            if d == 0:
                return j + 1
    return len(text)


def mix_releases(text: str) -> tuple:
    """(app name, [(release, [applications], line)])."""
    m = re.search(r"\bapp:\s*:(\w+)", text)
    app = m.group(1) if m else None
    out = []
    r = re.search(r"\breleases:\s*\[", text)
    if r:
        body = text[r.end() - 1:bracket(text, r.end() - 1)]
        k, line, at = 1, text.count("\n", 0, r.end()) + 1, 0
        while k < len(body) and len(out) < MAX_UNITS:
            m = re.compile(r"\s*,?\s*(\w+):\s*\[").match(body, k)
            if not m:
                break
            end = bracket(body, m.end() - 1)
            inner = body[m.end():end]
            apps = re.findall(r"(\w+):\s*:(?:permanent|temporary|transient|load|none)", inner)
            line += body.count("\n", at, m.start(1))  # each newline counted once
            at = m.start(1)
            out.append((m.group(1), apps, line))
            k = end
    return app, out


# ---------- from a command to code ----------

MODULE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_][\w.]*(?:\(\))?)?$")
CODE_EXT = (".py", ".js", ".mjs", ".cjs", ".ts", ".go", ".rb", ".ex", ".exs", ".php", ".jar")


class Resolver:
    """Maps the words of a command to files of the repository, and files to components."""

    def __init__(self, base: Path, pre: str, model: dict, scripts: dict):
        self.base, self.pre = base, pre
        self.comp = Mapper(model.get("components") or {})
        self.scripts = scripts  # script or bin name -> target (module ref or file)

    def exists(self, rel: str) -> bool:
        fp = inside(self.base, rel)
        return bool(fp and fp.is_file())

    def module(self, ref: str, main: bool = False) -> str | None:
        mod = ref.split(":")[0].replace("()", "")
        parts = mod.split(".")
        for root in (self.pre, self.pre + "src/", self.pre + "app/", self.pre + "lib/"):
            for k in range(len(parts), 0, -1):
                p = root + "/".join(parts[:k])
                for c in ([p + "/__main__.py"] if main else []) + [p + ".py", p + "/__init__.py"]:
                    if self.exists(c):
                        return c
        return None

    def file(self, word: str, cwd: str) -> str | None:
        w = word.lstrip("./") if word.startswith("./") else word
        for c in (cwd + w, self.pre + w, w):
            if c and ".." not in c.split("/") and self.exists(c):
                return c
        return None

    def files(self, cmd, cwd: str = "", depth: int = 0) -> list:
        """The repository files a command names. A script name expands to its
        target, at most 3 levels deep, so scripts that name each other end."""
        ws = words(cmd)
        out = []
        for i, w in enumerate(ws[:40]):
            if "=" in w and not w.startswith("-"):
                w = w.split("=", 1)[1]  # --app=x.y:app, KEY=value
            elif w.startswith("-"):
                continue
            if i and ws[i - 1] == "-m":
                f = self.module(w, main=True)
            elif w in self.scripts and self.scripts[w] != w:
                f = self.files(self.scripts[w], cwd, depth + 1) if depth < 3 else []
                out += f
                continue
            elif w.endswith(CODE_EXT) or "/" in w:
                f = self.file(w, cwd)
                if f is None and "/" in w and not w.endswith(CODE_EXT):
                    f = self.folder(w, cwd)
            elif MODULE.match(w):
                f = self.module(w)
            else:
                f = None
            if f:
                out.append(f)
        return list(dict.fromkeys(out))

    def folder(self, w: str, cwd: str) -> str | None:
        """A Go-style package folder, such as ./cmd/api: its main.go."""
        w = w.lstrip("./").rstrip("/") if w.startswith("./") else w.rstrip("/")
        for c in (cwd + w, self.pre + w):
            if c and ".." not in c.split("/") and self.exists(c + "/main.go"):
                return c + "/main.go"
        return None

    def components(self, files: list) -> list:
        out = []
        for f in files:
            rel = f[len(self.pre):] if self.pre and f.startswith(self.pre) else f
            c = self.comp(f) or self.comp(rel)
            if c:
                out.append(c)
        return list(dict.fromkeys(out))


def reach(model: dict, roots: list) -> list:
    """The internal components the roots reach over dependencies, roots first."""
    comps = model.get("components") or {}
    internal = {c for c, v in comps.items() if (v or {}).get("kind") != "external"}
    adj = {}
    for d in model.get("dependencies") or []:
        if isinstance(d, dict) and d.get("from") in internal and d.get("to") in internal:
            adj.setdefault(d["from"], set()).add(d["to"])
    seen, todo = list(dict.fromkeys(r for r in roots if r in internal)), list(roots)
    have = set(seen)
    while todo:
        for b in sorted(adj.get(todo.pop(), ())):
            if b not in have:
                have.add(b)
                seen.append(b)
                todo.append(b)
    return seen


def infra_kind(image: str) -> tuple:
    name = image.rsplit("/", 1)[-1].split(":")[0].lower()
    for rx, kind, tech in IMAGES:
        if rx.search(name):
            return kind, tech
    return "external", name or "service"


def units(root: Path, model: dict, exclude=None) -> dict:
    """The deployable units of the repository at root, mapped onto the model's components."""
    root = Path(root)
    base = model_base(root, model)
    pre = prefix_of(root, base)
    found = config_files(root, exclude)
    warnings, raw, infra, commands = [], [], [], []
    if found and found[-1] is None:
        found = found[:-1]
        warnings.append(f"stopped looking for deploy config after {MAX_FILES} files")

    def add(name, kind, file, line, cmd, cwd, roots=None, via="unknown", depends=()):
        if len(raw) >= MAX_UNITS * 2:
            if not any("deploy config names more" in w for w in warnings):
                warnings.append(f"the deploy config names more than {MAX_UNITS * 2} programs; the rest are left out")
        else:
            raw.append({"name": slug(name), "source": {"kind": kind, "file": pre + file, "line": line,
                                                       "command": " ".join(words(cmd))[:300]},
                        "cmd": cmd, "cwd": cwd, "roots": roots, "via": via,
                        "depends": [slug(d) for d in depends][:50]})

    scripts = {}
    for f in found:
        name, folder = f.rsplit("/", 1)[-1], (f.rsplit("/", 1)[0] + "/" if "/" in f else "")
        if name == "pyproject.toml":
            for k, v, _ in toml_section(read(root, f) or "", ("project.scripts", "tool.poetry.scripts")):
                scripts[k] = v
        elif name == "package.json":
            try:
                pj = json.loads(read(root, f) or "{}")
            except ValueError:
                pj = {}
            b = pj.get("bin") if isinstance(pj, dict) else None
            if isinstance(b, str) and isinstance(pj.get("name"), str):
                scripts[pj["name"].split("/")[-1]] = folder + b
            elif isinstance(b, dict):
                scripts.update({str(k): folder + str(v) for k, v in b.items() if isinstance(v, str)})
    res = Resolver(base, pre, model, scripts)

    for f in found:
        name, folder = f.rsplit("/", 1)[-1], (f.rsplit("/", 1)[0] + "/" if "/" in f else "")
        text = read(root, f)
        if text is None:
            continue
        low = name.lower()
        dirname = folder.rstrip("/").rsplit("/", 1)[-1] if folder else root.name
        if name == "Procfile":
            for pname, cmd, n in procfile(text):
                add(pname, "procfile", f, n, cmd, folder, via="cli" if pname in ("release", "migrate") else
                    "http" if pname == "web" else "worker")
        elif low == "dockerfile" or low.startswith("dockerfile.") or low.endswith(".dockerfile"):
            cmd, n = dockerfile_command(text)
            if cmd:
                nm = low.split(".", 1)[1] if low.startswith("dockerfile.") else \
                    name[:-len(".dockerfile")] if low.endswith(".dockerfile") else dirname
                add(nm, "dockerfile", f, n, cmd, folder)
        elif low in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
            doc = yaml(text)
            svcs = doc.get("services") if isinstance(doc, dict) else None
            if not isinstance(svcs, dict):
                continue
            if len(svcs) > MAX_SERVICES:
                warnings.append(f"{pre + f}: more than {MAX_SERVICES} services; the rest are left out")
            for sname, s in list(svcs.items())[:MAX_SERVICES]:
                if not isinstance(s, dict):
                    continue
                n = next((k for k, x in enumerate(text.split("\n"), 1) if re.match(rf"^\s+{re.escape(str(sname))}\s*:", x)),
                         None)
                b = s.get("build")
                if b:
                    ctx = str(b.get("context", ".") if isinstance(b, dict) else b)
                    if ctx.startswith("/") or ".." in ctx.split("/") or "://" in ctx:
                        warnings.append(f"{pre + f}:{n or 1}: service {sname!r} builds outside the repository; "
                                        "left out")
                        continue
                    ctx = posixpath.normpath(folder + ctx).strip("/")
                    ctx = "" if ctx == "." else ctx
                    cmd = s.get("command") or s.get("entrypoint")
                    if not cmd:
                        df = (b.get("dockerfile") if isinstance(b, dict) else None) or "Dockerfile"
                        dfp = (ctx + "/" if ctx else "") + str(df)
                        dtext = read(root, dfp) if inside(root, dfp) else None
                        cmd = dockerfile_command(dtext)[0] if dtext else None
                    if s.get("entrypoint") and s.get("command"):
                        cmd = words(s["entrypoint"]) + words(s["command"])
                    dep = s.get("depends_on")
                    dep = list(dep) if isinstance(dep, (list, dict)) else []
                    add(str(sname), "compose", f, n, cmd or "", (ctx + "/") if ctx else "",
                        depends=[str(d) for d in dep if isinstance(d, str)])
                    if not cmd:
                        warnings.append(f"{pre + f}:{n or 1}: service {sname!r} has no command archplan could read")
                elif isinstance(s.get("image"), str):
                    kind, tech = infra_kind(s["image"])
                    infra.append({"name": slug(sname), "kind": kind, "tech": tech, "image": s["image"][:120],
                                  "file": pre + f, "line": n})
        elif name == "mix.exs":
            app, rels = mix_releases(text)
            if rels:
                for rname, apps, n in rels:
                    roots = [c for a in apps for c in comps_of_app(model, a, folder)] or None
                    add(rname, "mix release", f, n, f"bin/{rname} start", folder, roots=roots or [])
            elif not folder.startswith("apps/") and "/apps/" not in folder:
                add(app or dirname, "mix", f, None, "mix run", folder, roots=None)
        elif name == "manage.py":
            add(dirname if folder else (root.name), "django", f, None, f"python {f} runserver", "",
                roots=res.components([f]) or None)
        elif name == "main.go":
            if folder.startswith("cmd/") or "/cmd/" in folder or not folder or (folder + "go.mod") in found \
                    or (inside(root, folder + "go.mod") or Path("/nonexistent")).is_file():
                add(dirname, "go main", f, None, "./" + (folder or "."), "", roots=res.components([pre + f]) or None)
        elif name == "pyproject.toml":
            for k, v, n in toml_section(text, ("project.scripts", "tool.poetry.scripts")):
                add(k, "pyproject script", f, n, v, folder, via="cli")
        elif name == "package.json":
            try:
                pj = json.loads(text)
            except ValueError:
                continue
            if not isinstance(pj, dict):
                continue
            start = (pj.get("scripts") or {}).get("start") if isinstance(pj.get("scripts"), dict) else None
            if isinstance(start, str):
                add(pj.get("name") or dirname, "package.json start", f, None, start, folder)
            b = pj.get("bin")
            bins = {pj.get("name") or dirname: b} if isinstance(b, str) else b if isinstance(b, dict) else {}
            for k, v in list(bins.items())[:20]:
                if isinstance(v, str):
                    add(str(k).split("/")[-1], "package.json bin", f, None, v, folder, via="cli")

    # Django management commands: CLI entry points of the process that runs their code.
    for d, dirs, names in walk(root, SKIP, exclude=exclude):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        if rel.endswith("management/commands"):
            for n in names:
                if n.endswith(".py") and not n.startswith("_"):
                    commands.append({"name": n[:-3], "file": pre + f"{rel}/{n}", "via": "cli"})
        if rel.count("/") >= 6:
            dirs[:] = []

    # manage.py and a mix project only stand for the program when nothing else describes it.
    if any(u["source"]["kind"] not in ("django", "mix") for u in raw):
        raw = [u for u in raw if u["source"]["kind"] not in ("django", "mix")]
    out = []
    for u in raw:
        if u["roots"] is None:
            files = res.files(u["cmd"], u["cwd"])
            roots = res.components(files)
            if not roots and u["source"]["kind"] in ("mix", "django"):
                roots = sorted(c for c, v in (model.get("components") or {}).items()
                               if (v or {}).get("kind") != "external")
        else:
            roots = u["roots"]
        comps = reach(model, roots)
        # The same program named in several files (a Procfile and a
        # Dockerfile) is one unit. Two programs that run the same code, such
        # as a web server and a worker of one monolith, stay two processes.
        same = next((x for x in out if x["name"] == u["name"]), None)
        if same:
            same["sources"].append(u["source"])
            for c in comps:
                if c not in same["components"]:
                    same["components"].append(c)
            same["roots"] = list(dict.fromkeys(same["roots"] + roots))
            same["depends"] = list(dict.fromkeys(same["depends"] + u["depends"]))
            if same["via"] == "unknown" or u["via"] == "http":
                same["via"] = u["via"]
            continue
        name = u["name"]
        if not roots:
            warnings.append(f"{u['source']['file']}{':' + str(u['source']['line']) if u['source']['line'] else ''}: "
                            f"the command of {u['name']!r} names no code archplan could map to a component")
        out.append({"name": name, "via": u["via"], "sources": [u["source"]], "roots": roots, "components": comps,
                    "depends": u["depends"]})
    for what, lst, cap in (("deployable units", out, MAX_UNITS), ("infrastructure services", infra, MAX_SERVICES),
                           ("management commands", commands, 500)):
        if len(lst) > cap:
            warnings.append(f"more than {cap} {what}; the rest are left out")
    return {"units": out[:MAX_UNITS], "infra": infra[:MAX_SERVICES], "commands": commands[:500],
            "files": [pre + f for f in found], "warnings": warnings}


def comps_of_app(model: dict, app: str, folder: str) -> list:
    """The components of an OTP application: its id, or the components under apps/<app>."""
    comps = model.get("components") or {}
    out = [c for c in comps if c == app or c.split(".")[0] == app]
    if not out:
        p = f"{folder}apps/{app}/"
        out = [c for c, v in comps.items() if ((v or {}).get("path") or "").startswith(p)]
    return out
