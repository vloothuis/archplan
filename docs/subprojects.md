# Design: subprojects and scope

Status: version 1 built, 2026-12-12. The parts marked "later" are not built.

## Goal

Some repositories hold several projects. halyard is an example:

- `spec/` holds a protocol: schema, test vectors, conformance cases. It is
  not code.
- `elixir/`, `go/`, `swift/` and `ts/` each implement that protocol.
- Inside `go/` there is a client, a server and a shared domain.

archplan could already merge the models of several exporters (`export` as a
list, [core/merge.py](../src/archplan/core/merge.py)). It did not know that
the result consists of separate projects. So the overview mixed them, layer
rules applied across them, and you could not work on one of them without the
others in view.

This design adds two things:

1. **Subprojects.** A named part of the repository with its own components
   and layers. The model records which subproject each component belongs to.
2. **Scope.** A filter, in the editor and in some agent tools, that limits
   the view to one subproject.

## Terms

- **Subproject**: a set of components that is built, run or released as one
  unit. It has one language in most cases, but that is not required.
- **Scope**: the subproject the person or agent is looking at. "No scope"
  means the whole repository, as before.
- **Crossing**: a code dependency between components of two different
  subprojects.

## Configuration

A top-level key `subprojects` in `.archplan/config.json`:

```json
"subprojects": {
  "spec":      {"name": "Protocol spec", "match": ["spec/**"], "kind": "spec"},
  "go-server": {"name": "Go server", "match": ["go/server/**", "go/cmd/**"], "kind": "server",
                "implements": "spec", "uses": ["go-domain"]},
  "go-client": {"name": "Go client", "match": ["go/client/**"], "kind": "client",
                "implements": "spec", "uses": ["go-domain"]},
  "go-domain": {"name": "Go domain", "match": ["go/domain/**", "go/gen/**"], "kind": "library"},
  "ts":        {"name": "TypeScript client", "match": ["ts/src/**", "ts/lit/**"], "kind": "client",
                "implements": "spec"},
  "ts-devtools": {"match": ["ts/devtools/**"], "kind": "tool", "uses": ["ts"]}
}
```

| Key | Meaning |
|---|---|
| id (the map key) | 1 to 40 letters, digits, `_`, `.` or `-`, as for an export `prefix`. |
| `name` | Display name, at most 100 characters. Defaults to the id. |
| `match` | Up to 20 glob patterns relative to the project root (100 over all subprojects), with the rules of `exclude.py`. |
| `kind` | One of `server`, `client`, `library`, `tool`, `spec`, `other`. Default `other`. Shown in the editor. |
| `implements` | The id of a subproject of kind `spec`. Stored for later use; nothing checks it yet. |
| `uses` | Subproject ids this one may depend on in code. |
| `doc` | At most 2 000 characters of description. |

There are at most 32 subprojects, and one level only: a subproject does not
contain subprojects. halyard's `go/` becomes three subprojects.

`subprojects` holds no commands. The export list stays the only place
commands come from, so trust (`archplan trust`) is unchanged.

### Link with export entries

`merge()` gives each internal component of a part with a `prefix` the field
`"subproject": "<prefix>"`. When config does not name that id, it becomes a
subproject of kind `other`. So a repository with two prefixed exporters has
two subprojects without new configuration.

## Model

`core/subprojects.py` runs inside `grouping.apply`, after `regroup` (config
components) and before the layers are computed:

1. Each internal component goes to the configured subproject whose `match`
   covers most of its files; ties go to the first in config order. A
   component without files is matched by its `path`. If nothing matches, it
   keeps the subproject its exporter or prefix gave it. Otherwise it has
   none, and the editor shows it as "Shared".
2. The model gets a top-level `subprojects` map with the configured fields
   plus computed `languages` (from file extensions) and `components` (a
   count).
3. Each component gets `"subproject": "<id>"`.

```json
"subprojects": {"go-server": {"name": "Go server", "kind": "server", "implements": "spec",
                              "uses": ["go-domain"], "languages": ["go"], "components": 14}},
"components": {"go/server/hub": {"name": "hub", "subproject": "go-server", "...": "..."}}
```

A model without subprojects is unchanged. The `archmodel/1` format, its JSON
schema and `modelcheck` accept the new optional fields.

### Layers

Layers stay one ordered list. A layer may carry a `subproject`. In config, a
`layers` entry with `"subproject": "<id>"` takes only components of that
subproject. Layer ids are not renamed: two subprojects that both call a
layer "domain" share that layer entry, which is harmless because ranks are
only compared within one subproject (below).

The profile's layers carry `subproject` too. `layers.upward` compares ranks
only between components of the same subproject. Its "layer order in doubt"
finding keeps its old id when there are no subprojects, and adds the
subproject id to its key otherwise.

### Crossings

The detector `boundaries.subproject_crossing` reports, per pair of
subprojects, the code dependencies from A to B when B is not in A's `uses`.

- Components without a subproject are not checked.
- A dependency the target's policy already forbids is left to
  `layers.policy`, so one dependency gives one finding.
- Calls joined by `core/links.py` live in sequences, not dependencies, so
  they are never crossings.
- `uses` is a plain allow list. A broad `uses` silences the detector, as a
  broad allow rule silences the policy.

## Editor

### Scope selector

With two or more subprojects, a selector before the Focus box lists "All
subprojects" and each subproject with its kind and languages. The choice is
kept in the link hash as `scope=<id>`. An id that is not a subproject of the
loaded model is ignored.

With a scope set:

| View | In scope |
|---|---|
| Overview | The layers, or top folders, of the subproject. |
| Components | Its components, plus faded context boxes for components of other subprojects that it depends on or that depend on it. |
| Outline, Types | Types of its components. |
| Sequences | Sequences with at least one participant in scope. |
| Glossary | Concepts and usage of components in scope. |
| Findings | Findings that name a component in scope, and findings that name none. A line says how many findings are outside the scope, with a link that clears it. |

Focus keeps working inside the scope.

### Overview

With two or more subprojects and no scope, the Overview shows one box per
subproject (and one "Shared" box for components without one). Double-click
a box, or use "Show its components" on its page, to set the scope. The
breadcrumb reads, for example, `Overview › Go server › hub`. Clicking
`Overview` clears the scope.

## Agent tools

- `status` lists the subprojects with name, kind, languages and component
  count.
- `find`, `get_findings` and `get_hotspots` take an optional `scope`. An
  unknown scope is an error that lists the known ids. `get_findings` with a
  scope reports `outside_scope`, the number of findings it left out.

Scope is a view. CI (`archplan ci`), `archplan check` and the ratchet always
use the whole model.

## Threat model

### Assets and trust

- The person's machine. Export commands run code from the repository; only
  an approved command list runs (`archplan trust`).
- The editor page. It renders model data that a repository controls.
- Source files served by `/api/code`.

`config.json` and exporter output come from the repository, so they are
untrusted input. The editor and the agent are trusted.

### New inputs and their checks

| Input | Risk | Check |
|---|---|---|
| `subprojects` in config.json | Script in `name` or `doc`; a huge config | `specs_of()` checks the id pattern, `name` (100) and `doc` (2 000) lengths, at most 32 subprojects, unknown keys. The editor escapes every value it renders (`esc`). |
| `kind`, `implements`, `uses` | Unknown values reaching the UI or detectors | `kind` from a fixed list. `implements` and `uses` must name another known subproject; a configured `implements` target must have kind `spec`. A config error names the key. |
| `match` patterns | Reading outside the root; slow matching | Patterns are only compared with paths already in the model (`Exclude.model_path`, no file system access). `..` segments and absolute paths are rejected. At most 20 patterns of 500 characters per subproject and 100 in all, and each path is matched once. A test bounds the worst case (100 wildcard patterns, 5 000 deep paths) at a few seconds. |
| `subproject` on a component, from an exporter | Same as config | The id pattern is checked; an invalid one is dropped. Config wins. `modelcheck` reports it. |
| Layer `subproject` | A layer that silently takes nothing | It must match the id pattern and name a known subproject, else a config error. `modelcheck` checks it in exporter output. |
| `scope` in the link hash | Script injection through the URL | Compared with the model's subproject ids with `Object.hasOwn`; otherwise ignored. Never inserted unescaped. |
| `scope` in MCP arguments | Same | Absent or `""` means the whole repository. Any other value must be a string naming a subproject; otherwise an error. Only used to filter, never in a path. |

### Things that do not change

- No new commands run. Trust covers the export list exactly as before.
- `/api/code` keeps its rules. Subprojects add no readable paths.
- Scope never changes CI results, finding states or the ratchet. The
  findings list and `get_findings` say how many findings a scope hides.

## Later

These were in the first draft. The design review moved them out of
version 1.

- **Detection at `archplan init`.** `survey()` returns one folder per
  exporter. It should return every matching folder (depth 1 or 2) and
  propose a prefixed export list. When it does, `init` may approve that list
  without asking only if every entry passes today's check
  (`trusted_source` and not `runs_repo_code`).
- **Go exporter `-C <dir>`**, so it works with `go.mod` in a subfolder. The
  lite exporter already covers Swift Package Manager projects.
- **Scoped `refresh_model`.** Running only some export entries saves little
  when one entry feeds several subprojects, and the reused parts can be
  stale. If built: store parts outside the repository, keyed by prefix,
  record their hashes, and say which subprojects may be stale.
- **More scoped tools**: `get_architecture`, `get_plan`, `list_threads`,
  `get_refactor_brief`, `get_item("sub:<id>")`.
- **Threads and plan tasks** filtered by scope in the editor.
- **Crossings as policy rules** generated from `uses`, instead of a separate
  detector.
- **Per-subproject profiles** (roles and rules), since an Elixir and a Go
  profile have little in common.
- **Parallel implementations.** Subprojects with the same `implements` are
  versions of one spec. A Glossary mode could show a matrix of concepts (and
  spec schema types) against implementations, and a weak finding for a
  concept that one implementation lacks. This needs its own design.

## Tests

[tests/test_subprojects.py](../tests/test_subprojects.py) covers:

- Each rejected config value in the threat-model table.
- Assignment: match by files, by path, majority of files, prefix fallback,
  config over prefix, no subproject, external components.
- Layers per subproject; `layers.upward` ignores crossings.
- `boundaries.subproject_crossing`: reported, allowed by `uses`, left to the
  policy.
- An export of a small Python project with config subprojects, and the
  agent's `status`, `find` and `get_findings` with and without a scope.

The editor was checked by hand on that project: the subproject Overview, the
drill-down, the scoped Components, Types, Glossary and Sequences views, the
findings note, the link hash, and an unknown `scope` in the hash.
