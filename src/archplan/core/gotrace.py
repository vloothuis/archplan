"""Go tracing: `archplan trace-go` runs a Go module's tests through
`archplan-go trace`, which writes one steps.json file per test to
<repo root>/.archplan/sequences-go. The Go exporter reads them with
`-steps '.archplan/sequences-go/*.json'`."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .exporters import go_version
from .pytrace import repo_root

OUT = Path(".archplan") / "sequences-go"
USAGE = """usage: archplan trace-go [-C DIR] [-tags TAGS] [PACKAGES] [-- GO TEST FLAGS]

Runs the Go module's tests with call tracing and writes one trace file per
test to <repo root>/.archplan/sequences-go, replacing what was there.
`archplan export` then turns them into sequences. PACKAGES default to ./...
Flags after -- go to go test, such as -run or -skip.

Tracing slows every call down, so tests with tight time limits may fail;
their trace files are still written, with "(failed)" in the title.

  -C DIR      the Go module directory (default: .)
  -tags TAGS  build tags for go list and go test
"""


def command() -> list:
    """archplan-go on PATH, else the release that matches this archplan."""
    exe = shutil.which("archplan-go")
    if exe:
        return [exe]
    return ["go", "run", f"github.com/vloothuis/archplan/exporters/archplan-go@{go_version()}"]


def main(argv: list) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        print(USAGE, end="")
        return 0
    d, rest = Path("."), []
    i = 0
    while i < len(argv):
        if argv[i] == "--":
            rest += argv[i:]
            break
        if argv[i] == "-C" and i + 1 < len(argv):
            d, i = Path(argv[i + 1]), i + 2
            continue
        rest.append(argv[i])
        i += 1
    d = d.resolve()
    out = repo_root(d) / OUT
    cmd = [*command(), "trace", "-C", str(d), "-o", str(out), *rest]
    if not shutil.which(cmd[0]):
        print("archplan: trace-go needs Go 1.24 or newer (https://go.dev/dl/)", file=sys.stderr)
        return 2
    try:
        return subprocess.run(cmd, env=os.environ).returncode
    except OSError as e:
        print(f"archplan: cannot run {cmd[0]}: {e}", file=sys.stderr)
        return 2
