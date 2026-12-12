# dfd v1

`archplan dfd --json`, the MCP tool `get_dfd` and the editor's `GET /api/dfd`
return the data flow diagram skeleton in this form. archplan derives it from
the as-is model and the repository's deploy config; nothing in it is stored.
Renderers, such as a LikeC4 or Mermaid export, read it as it is.

```json
{
  "version": 1,
  "nodes": [ ... ],
  "flows": [ ... ],
  "counts": { "undeclared": 8, "trusted": 2 },
  "entries": [ ... ],
  "sources": ["Procfile", "docker-compose.yml"],
  "notes": ["..."],
  "warnings": ["..."]
}
```

## nodes

```json
{ "id": "process:web", "kind": "process", "name": "web", "via": "http",
  "sources": [{ "kind": "procfile", "file": "Procfile", "line": 1, "command": "gunicorn shop.wsgi" }],
  "roots": ["shop"], "components": ["shop", "orders"], "zone": "internet",
  "entries": [{ "id": "shop.views.order", "name": "order", "via": "http", "route": "GET /orders/{id}",
                "auth": "required" }] }
{ "id": "store:db", "kind": "store", "name": "db", "tech": "postgres", "image": "postgres:16",
  "tables": ["orders"] }
{ "id": "external:http-client", "kind": "external", "name": "HTTP client", "doc": "..." }
```

- `id` is `process:<name>`, `store:<name>` or `external:<name>`. Ids are
  stable across runs while the config and the model stay the same.
- `kind` is `process`, `store` or `external` (an outside party).
- A process has `via`: `http`, `worker`, `cli` or `unknown`, from where it
  was found (a Procfile `web` entry is `http`, a script is `cli`). `roots`
  are the components its command names; `components` adds every internal
  component they depend on. `zone` is the declared zone of its roots when
  they agree. `inferred` is true for the one process archplan assumes when
  it finds no deployable unit; `unassigned` marks the process that holds the
  components no unit reaches.
- A store has `tech` (`postgres`, `cache`, `queue`, `object storage`, ...),
  and `tables` for the database of the schema. `colocated` is true when the
  product runs it inside the process, such as SQLite. `queue` is true for a
  message broker.
- The outside parties that call in are `external:http-client`,
  `external:client` (declared entry points without a route),
  `external:operator` (command-line programs) and `external:source` (input
  declared `source`). Others are third-party APIs, named after the client
  library.

## flows

```json
{ "id": "external:http-client>process:web", "from": "external:http-client", "to": "process:web",
  "kinds": ["request"], "carries": ["GET /orders/{id}", "OrderId"],
  "evidence": ["shop/views.py:1"], "functions": ["shop.views.order"],
  "entries": [{ "id": "shop.views.order", "via": "http", "route": "GET /orders/{id}", "auth": "required",
                "file": "shop/views.py", "line": 1, "component": "shop" }],
  "boundary": {
    "state": "declared", "id": "public-edge", "name": "Internet edge", "source": "config",
    "status": "confirmed", "description": "...", "context": "...",
    "assumptions": ["TLS ends at the load balancer"],
    "controls": [{ "kind": "encryption", "text": "TLS 1.2+", "source": "public-edge" }],
    "unconfirmed": [{ "id": "edge-v2", "kind": "boundary", "status": "proposed" }] } }
```

- `id` is `<from>><to>`. A flow goes from the side that starts it.
- `kinds`: `request`, `command`, `input`, `read`, `write`, `read/write`,
  `call`, `publish`, `consume`, `publish/consume` or `uses` (a compose
  `depends_on`).
- `carries` names the data: routes, parameter types, tables, libraries.
- `evidence` is where the code or config shows the flow, as `file:line` or
  `file`.
- `entries` lists the entry points of a flow into a process.

### boundary

- `state`:
  - `declared`: a confirmed `boundary` entry covers the flow (`source:
    config`), or a `boundary=<id>` marker on one of its functions or files
    names one (`source: marker`, `at` is where).
  - `trusted`: a confirmed `trusted` entry covers it.
  - `colocated`: the product runs the store inside the process.
  - `undeclared`: none of these. Worst case: an untrusted network.
- `controls` and `assumptions` come only from confirmed entries that were
  confirmed for this flow. A marker adds neither.
- `unconfirmed` lists entries whose globs match the flow but that do not
  apply to it: proposed ones, and confirmed ones that were confirmed before
  this flow existed.
- `note` explains a state, such as a boundary named in code but not
  described in `.archplan/boundaries.json`.

## entries

The entries of `.archplan/boundaries.json`, checked. See the README,
"Data flow and trust boundaries".

## Rendering

A renderer can draw processes as rounded boxes, stores as open-ended boxes
and outside parties as plain boxes, and colour each flow by
`boundary.state`. Declared boundaries can be drawn as groups: the flows
with the same `boundary.id` cross the same line.
