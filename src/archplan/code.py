"""Source files for the editor's Code level and for code anchors.

A file is shown only when the as-is model names it, it stays inside the
folder the model's paths are relative to, no path segment starts with a
dot, it has no key or certificate extension, the project does not exclude
it and, in a git repository, git tracks it. See docs/zoom-levels.md."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from .core.safeio import GIT_SAFE, MAX_READ, Unsafe, inside, model_base, prefix_of, read_bytes
from .project import Project, etag, read_json

MAX_LINES = 20_000
MAX_PATH = 1000
BINARY_PROBE = 8192
TRACKED_TTL = 30.0  # seconds the list of tracked files is reused
KEY_EXT = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfstate", ".crt", ".cer", ".der")
LINE_TAIL = re.compile(r":(\d+)$")


class CodeError(Exception):
    """A file that cannot be shown; status is the HTTP status that says why."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def norm(path) -> str | None:
    """A model path in POSIX form without ./ and without a :line tail; None
    when it is not a usable relative path."""
    if not isinstance(path, str) or len(path) > MAX_PATH:
        return None
    p = LINE_TAIL.sub("", path.strip().replace("\\", "/"))
    while p.startswith("./"):
        p = p[2:]
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:/", p) or ".." in p.split("/") or "\0" in p:
        return None
    return p


def named_paths(model: dict) -> set:
    """Every file the model names: keys of files, strings under a "file" key
    and entries of "evidence" lists, anywhere in the model."""
    out = set()

    def add(x):
        n = norm(x)
        if n:
            out.add(n)

    for k in (model.get("files") or {}):
        add(k)
    stack = [model]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "file" and isinstance(v, str):
                    add(v)
                elif k == "evidence" and isinstance(v, list):
                    for e in v:
                        add(e)
                elif isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(x, list):
            stack.extend(y for y in x if isinstance(y, (dict, list)))
    return out


def refused_name(rel: str) -> str | None:
    """Why a path is never shown, whatever the model says; None when it may be."""
    if any(s.startswith(".") for s in rel.split("/")):
        return "a hidden file or folder"
    if rel.lower().endswith(KEY_EXT):
        return "a key or certificate file"
    return None


class Code:
    """Reads source files for one project, with the checks above."""

    def __init__(self, p: Project):
        self.p = p
        self._lock = threading.Lock()
        self._model_key = None
        self._named: set = set()
        self._base: Path = p.root
        self._tracked = (None, 0.0, None)  # (base, time, set or None)

    def _load(self):
        key = etag(self.p.model_path)
        if key != self._model_key:
            m = read_json(self.p.model_path, {}) or {}
            self._named = named_paths(m)
            self._base = model_base(self.p.root, m)
            self._model_key = key
        return self._named, self._base

    def _tracked_files(self, base: Path):
        """The files git tracks below base, relative to it; None outside git."""
        b, t, s = self._tracked
        if b == base and time.monotonic() - t < TRACKED_TTL:
            return s
        try:
            r = subprocess.run(["git", *GIT_SAFE, "ls-files", "-z"], cwd=base, capture_output=True, timeout=20)
            s = set(r.stdout.decode("utf-8", "replace").split("\0")) - {""} if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            s = None
        self._tracked = (base, time.monotonic(), s)
        return s

    def base(self) -> Path:
        with self._lock:
            return self._load()[1]

    def check(self, path) -> tuple:
        """(relative path, base folder) of a file that may be shown; raises CodeError."""
        rel = norm(path)
        if rel is None:
            raise CodeError(400, "not a relative file path")
        with self._lock:
            named, base = self._load()
            if rel not in named:
                raise CodeError(404, f"{rel}: the model names no such file")
            why = refused_name(rel)
            if why:
                raise CodeError(403, f"{rel}: not shown, {why}")
            try:
                prefix = prefix_of(self.p.root, base)
            except ValueError:
                prefix = ""
            if prefix and not rel.startswith(prefix):
                raise CodeError(403, f"{rel}: outside the project folder")
            if self.p.exclude.model_path(rel, prefix):
                raise CodeError(403, f"{rel}: excluded in config.json")
            if inside(base, rel) is None:
                raise CodeError(403, f"{rel}: outside the repository")
            tracked = self._tracked_files(base)
        if tracked is not None and rel not in tracked:
            if not os.path.lexists(base / rel):
                raise CodeError(404, f"{rel}: removed since the last export")
            raise CodeError(403, f"{rel}: not shown, git does not track it")
        return rel, base

    def lines(self, path) -> tuple:
        """(relative path, base, lines, stale) of a file; raises CodeError."""
        rel, base = self.check(path)
        fp = inside(base, rel)
        try:
            data = read_bytes(fp)
        except FileNotFoundError:
            raise CodeError(404, f"{rel}: removed since the last export")
        except Unsafe as e:
            big = "larger than" in str(e)
            raise CodeError(413 if big else 403, f"{rel}: " + (f"larger than {MAX_READ >> 20} MB" if big
                                                            else "not a regular file"))
        except OSError as e:
            raise CodeError(404, f"{rel}: {e.strerror or e}")
        if b"\0" in data[:BINARY_PROBE]:
            raise CodeError(415, f"{rel}: a binary file")
        text = data.decode("utf-8", "replace")
        # Split on \n only: exporters count lines that way, and splitlines()
        # would also split on \x0b, \x0c, \x85 and  .
        lines = [x[:-1] if x.endswith("\r") else x for x in text.split("\n")]
        if lines and lines[-1] == "" and text.endswith("\n"):
            lines.pop()
        try:
            stale = os.stat(fp).st_mtime > os.stat(self.p.model_path).st_mtime
        except OSError:
            stale = False
        return rel, base, lines, stale

    def read(self, path) -> dict:
        """The editor's view of a file."""
        rel, base, lines, stale = self.lines(path)
        return {"file": rel, "base": str(base), "lines": lines[:MAX_LINES], "count": len(lines),
                "truncated": len(lines) > MAX_LINES, "stale": stale}

    def snippet(self, path, line: int | None, around: int = 3) -> dict:
        """A few lines around line, for an agent; the error as text when the file cannot be shown."""
        try:
            rel, _, lines, stale = self.lines(path)
        except CodeError as e:
            return {"error": str(e)}
        if not line:
            return {"start": 1, "lines": lines[:2 * around + 1], "count": len(lines), "stale": stale}
        if line > len(lines):
            return {"error": f"{rel} has {len(lines)} lines, not {line}; the file changed since the export",
                    "count": len(lines), "stale": True}
        lo = max(1, line - around)
        return {"start": lo, "lines": lines[lo - 1:line + around], "count": len(lines), "stale": stale}


def parse_anchor(rest: str) -> tuple:
    """(path, line or None) of the part after "file:" in a file anchor."""
    path, sep, tail = rest.rpartition("#L")
    if sep and tail.isdigit() and int(tail) > 0:
        return path, int(tail)
    return rest, None


def item(p: Project, rest: str) -> dict:
    """get_item for a file:<path>[#L<n>] anchor."""
    path, line = parse_anchor(rest)
    rel = norm(path) or path
    m = read_json(p.model_path, {}) or {}
    f = (m.get("files") or {}).get(rel) or {}
    types = [tid for tid, t in (m.get("types") or {}).items()
             if isinstance(t, dict) and norm(t.get("file")) == rel]
    out = {"file": rel, "line": line, "component": f.get("component"), "types": types}
    out["code"] = Code(p).snippet(rel, line)
    return out
