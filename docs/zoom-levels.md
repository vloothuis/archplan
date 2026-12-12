# Zoom levels: overview, components, inside, code

The editor shows the architecture at four levels. You move down by
double-clicking and up with a breadcrumb.

| Level | Shows | Built from |
|---|---|---|
| Overview | One box per layer (or per top folder), edges added up | `components[].layer`, `layers`, component paths |
| Components | The current component diagram | Exists |
| Inside | Types, files in role lanes, sequence calls | Exists: Types, Roles, Sequences |
| Code | The source lines behind a type, edge, call or finding | `file`/`line` fields and `evidence` (`file:line`) |

## Code level

### Server

`GET /api/code?file=<path>` returns the text of one source file:

```json
{"file": "internal/order/service.go", "lines": ["package order", "..."],
 "truncated": false, "stale": false, "base": "/abs/repo"}
```

A path is served only when all of these hold. `code.py` holds the check, and
the server and the MCP `get_item` both use it.

- The as-is model (never the target) names it. The names are every string
  under a `file` key and every entry of an `evidence` list, anywhere in the
  model, plus the keys of `files`. A trailing `:<digits>` is a line number
  and is cut off. Paths are compared in POSIX form without `./`.
- It resolves inside `model_base` (`safeio.inside`).
- No path segment starts with a dot, and the name does not end in a key or
  certificate extension (`.pem`, `.key`, `.p12`, `.pfx`, `.jks`,
  `.keystore`, `.tfstate`), compared without case.
- It is not matched by the project's `exclude` patterns, after the
  `model_base` prefix is converted to the project root.
- In a git repository, git tracks it (`git ls-files`, cached per HEAD).
  Ignored and untracked files, such as `.env` files, are never shown.
- `safeio.read_text` reads it: a regular file, not a symlink, at most 2 MB.
  A larger file gets 413. A file with a NUL byte in its first 8 KB is binary
  and gets 415. A named file that is gone from disk gets 404 with "removed
  since the last export".

Lines are split on `\n` only, with a trailing `\r` removed, so numbers match
the exporters. At most 20 000 lines are sent; `truncated` says when there
were more. `stale` is true when the file changed after the model was
written. The response carries `X-Content-Type-Options: nosniff` and
`Cross-Origin-Resource-Policy: same-origin`.

The editor works out the highlighted lines itself from the model it already
has.

### Editor

- New view **Code**, drawn where the diagram is. It shows the file with line
  numbers. Marked lines are highlighted; the line you came for is scrolled
  into view.
- You reach it from: the type page (the 📍 file line), the dependency page
  (each evidence site), the file list on a component page, and findings.
  A finding card links up to 4 files its evidence names (as `path`,
  `path:line`, or an object with `file` and `line`), its thread up to 20.
  Only files the as-is model knows get a link.
- Each line has a comment button in the gutter. A thread on a line has the
  anchor `file:<path>#L<line>`; the existing `file:<path>` anchor stays for
  a whole file. A thread on a renamed or deleted file keeps its anchor and
  shows the path as plain text.
- Code is set with `textContent`; paths travel in `data-` attributes.
- An **Open in editor** link opens the file at the line in VS Code
  (`vscode://file/<base>/<path>:<line>`), Cursor, Zed or a JetBrains IDE
  (`idea://open?file=...&line=...`), or is left out. `<base>` is
  `model_base`; each path segment is URI-encoded. The choice is kept in
  `localStorage` as `archplan.editor`.
- The breadcrumb shows where you came from, for example
  `Overview › order › OrderService › service.go:61`.

### Agent

`get_item("file:<path>#L<n>")` returns the file, line, component, the types
in that file and a snippet of 7 lines around the line, read with the same
checks as the server. `open_thread` accepts the anchor.

## Overview level

- New view **Overview**. Each group is one box. The groups come from the
  target model in To-be and Diff mode, and from the as-is model in As-is
  mode.
  - When any component has a layer, the groups are the layers in `layers`
    order, plus **No layer** for the rest.
  - Otherwise the group is the first folder of the component path below the
    common prefix of all paths. A component without a path, or whose path is
    the prefix, is its own group.
  - External components form one group, **External**, shown only when
    external components are shown.
- An edge between two groups carries the summed weight of the component
  edges between them. Edges inside a group appear as a count on the box. In
  Diff mode a group or edge counts as changed when any member changed, and
  shows in amber. An edge that holds dependencies the policy forbids is red
  and says how many.
- **+ open** on a group (or *Open in place* on its page) shows its
  components inside a frame, while the other groups stay boxes. Edges then
  run to the components of open groups. Double-clicking a component there
  opens its types.
- Double-clicking a group opens the Components view focused on its members.
  The breadcrumb then reads `Overview › <group>`.
- Groups take no comments; comment on a component instead.
- With more than 40 components and no focus, the legend of the Components
  view links to the Overview.

## Threat model

Assets: the source code and any secrets in the repository; the user's
editor; the integrity of threads and the target model.

Attackers: a web page open in the user's browser; a hostile repository
(cloned code, its exporter output and its model files); a local user
without access to the repository.

| Threat | Mitigation |
|---|---|
| A web page reads code through `/api/code` | Same-origin policy; the server sends no CORS headers. `refuse()` rejects a non-local `Host`, which stops DNS rebinding. |
| Path traversal (`../`, absolute paths, drive letters, NUL) | `norm` refuses them with 400; then the allowlist of model paths, then `safeio.inside`. The query is decoded once. Paths over 1 000 characters get 400. |
| Symlink in the repository points to `~/.ssh/id_rsa` or `/dev/zero` | `safeio.read_text` reads regular files only, never through symlinks, 2 MB cap. |
| A hostile model names `.env` or a key file so the editor shows it | Only git-tracked files; no dot segments; key extensions refused; `exclude` patterns. |
| The target model (edited by the agent) names arbitrary files | Only the as-is model feeds the allowlist. |
| Code or file names carry HTML or script | The editor escapes all text with `esc()`; code is set as text, never as HTML. |
| `vscode://` link opens a crafted path | The path comes from the allowlist and is URI-encoded. The link only opens a file; VS Code does not run it. |
| A page embeds `/api/code` as a no-cors resource | `nosniff` and `Cross-Origin-Resource-Policy: same-origin`. |
| Huge files or many requests slow the server | Size and line caps; the server is single-user and local. |
| A thread anchor with a hostile path | Anchors are labels; `get_item` applies the same allowlist and checks before reading. |

Out of scope: a local user who can already read the repository. A hostile
repository can already run code through its export command, before the
editor shows any file; the allowlist does not defend against that.
