# archplan

Plan architecture changes together with an agent.

archplan exports a model of your code: components, dependencies, types, call
sequences and a glossary. You open the model in a browser editor and change it
into the architecture you want. The editor turns the difference into a change
plan. You comment on any component, type, dependency, call or plan task, and
Claude answers in the same thread. Claude can propose changes to the target
model, and after it changes the code the plan shrinks by what it did.

## Install

### As a Claude Code plugin (recommended)

The plugin includes the `archplan` command, the MCP server, a skill, a monitor
and hooks. It needs Python 3.10 or later and nothing else.

```bash
claude plugin marketplace add vloothuis/archplan
```

```bash
claude plugin install archplan@archplan
```

From a local checkout, use the path instead: `claude plugin marketplace add
/path/to/archplan`. Add `--scope project` to both commands to share the plugin
with everyone who works in a repository.

The plugin's MCP server and monitor look for the project from the folder
Claude Code was opened in. A session in a git worktree works in another
folder. The session hook notices this and tells the agent to call the
`use_project` tool with its working directory, and to watch the editor with
`archplan watch --dir <worktree>`.

### As a command only

```bash
pipx install git+https://github.com/vloothuis/archplan
```

Or use `uv tool install`, or put `bin/archplan` from a checkout on your PATH.
To give a Claude Code session the MCP tools without the plugin:

```bash
claude mcp add archplan -- archplan mcp
```

### With OpenAI Codex

From the project you want to open, launch Codex with the checkout's
`scripts/codex-archplan` (use its absolute path from another project).
It sets PATH and the MCP command and timeout for this session only.
Run `scripts/codex-archplan mcp get archplan` to verify the command.
For a permanent setup including the desktop app, follow the steps below.

Try asking **Open archplan and keep watching while I edit the diagram.**
Save a target edit without posting a comment. Codex should report the
change, even when the plan has the same tasks. Saved boundaries and
architecture profiles also trigger notifications. Browser-only selection,
zoom and unsaved edits stay local. While watching, Codex calls
`wait_for_changes` repeatedly. If you install the hooks below, the next prompt
in that session also reports saved changes. Restart existing editor
and MCP processes after upgrading.

1. Install the `archplan` command as described above, and clone this
   repository for the skill:

   ```bash
   git clone https://github.com/vloothuis/archplan ~/.local/share/archplan
   ```

2. Add the MCP server. Both wait tools can block for up to 10 minutes,
   so raise the tool timeout from the default of 60 seconds:

   ```bash
   codex mcp add archplan -- "$HOME/.local/share/archplan/bin/archplan" mcp
   ```

   Then add this to `~/.codex/config.toml`, under the new
   `[mcp_servers.archplan]` table:

   ```toml
   tool_timeout_sec = 660
   ```

3. Link the skill into your Codex skills folder:

   ```bash
   mkdir -p ~/.agents/skills && ln -s ~/.local/share/archplan/skills/archplan ~/.agents/skills/archplan
   ```

4. Merge the following entries into `~/.codex/hooks.json`. It is silent outside archplan
   projects:

   ```json
   {
     "hooks": {
       "SessionStart": [{"hooks": [{"type": "command", "command": "$HOME/.local/share/archplan/bin/archplan hook", "timeout": 10}]}],
       "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "$HOME/.local/share/archplan/bin/archplan hook", "timeout": 10}]}],
       "Stop": [{"hooks": [{"type": "command", "command": "$HOME/.local/share/archplan/bin/archplan hook", "timeout": 10}]}]
     }
   }
   ```

   Codex runs a new hook only after you trust it. Run `/hooks` in Codex to
   review and trust it.

In Codex, start with `$archplan` instead of `/archplan`. Run `git pull` in
`~/.local/share/archplan` to update the skill.

### Updates

Every push to `develop` is a release, so archplan changes often. Each running
process knows its build id: the version plus a hash of the package's code
files. The editor server reports it at `/api/status`.

- **The editor server** restarts itself when its own code changes on disk, for
  example after a `git pull` in a checkout. It waits until the files have been
  unchanged for about 2 seconds and the new code imports without errors. A
  broken or half-written checkout does not stop the running server. It keeps
  its port, and it lets running requests finish first.
- **`archplan up`** replaces a running server for the same project when that
  server runs other code, for example after a plugin update. It keeps the
  port.
- **The editor tab** reloads itself when the server runs new code. When you
  are typing, it shows a bar with a Reload button instead.
- **The MCP server** does not restart itself. Claude Code owns its connection,
  and a new process cannot take over that session safely. When newer code is
  on disk, the next tool result says so once. Restart Claude Code to load it.

Set `ARCHPLAN_NO_RELOAD=1` to turn off the restart and the MCP notice.

## Start

In Claude Code, run `/archplan` in a repository. The skill sets up the project,
exports the model and opens the editor. By hand:

```bash
archplan init      # creates .archplan/config.json; picks an exporter
archplan export    # code -> .archplan/model.archmodel.json
archplan up        # starts the editor in the background and prints its URL
```

## How you and Claude work together

| You, in the editor | Claude |
|---|---|
| Edit the target: move types, add components, forbid dependencies, rename terms | Sees the plan with `get_plan`, and each item with `get_item` |
| Comment on an item, or shift-click several items and comment on the group | Is told at once: the plugin's monitor sends each comment, and a hook lists waiting threads at every prompt |
| See what happens to your message: no agent connected, not seen yet, received, or working | Reports this without extra work: its MCP server and monitor mark the session as connected and record which messages they passed on; hooks mark when a turn starts and stops |
| Read replies: orange **decision** threads need your choice (click an option); **feedback** threads only need reading | Replies with `reply`, marks a reply as a decision only when it is blocked on you |
| Preview a suggestion and accept all, some or none of its changes | Proposes a refactor of the target with `edit_target`; learns the outcome from the monitor |
| Review the architecture profile: units, file roles and the rules between them | Proposes a profile with `update_profile`; checks code against it with `get_architecture` |
| Work through the findings: discuss one, dismiss it with a reason, or accept it as is | Lists them with `get_findings`; labels the ones a heuristic cannot settle with `label_finding` |
| Ask Claude to draft the per-component glossaries | Reads ranked candidate terms with `get_vocabulary_candidates`; proposes concepts, definitions, `uses` and `avoid` with `propose_glossary` |
| Ask for refactor proposals, or switch on auto mode; then plan, discuss or reject each one | Reads ranked opportunities with `get_refactor_brief`; proposes small refactors with `propose_refactor`, which archplan verifies |
| Write a threat model: review the data flow diagram and confirm or reject proposed trust boundaries in the Data flow tab | Reads the diagram with `get_dfd`; proposes boundaries and trusted hops, with their assumptions and controls, with `propose_boundaries` |
| Look at hotspots and components that change together | Finds hidden coupling in the git history with `get_hotspots` and opens a thread on it |
| Play a traced sequence step by step on the component map, switch between the allowed and refused runs of one entry point, and see each component's declared entry points, guards, sinks and validators as stickers | Declares guards, sinks and entry points with `archplan:` comments so the verdicts and stickers have data |
| Lock in a settled thread as a planned refactor, then go on with the open discussions | Leaves planned refactors alone; they do not wait on it |
| Order the planned refactors and send them all as one handover: all in one go, or ask for a split first | Reads them with `get_handover`; for a split, proposes batches with `propose_batches` |
| Approve or edit the proposed batches | Works refactor by refactor: `set_refactor_state`, code, `refresh_model`, a reply in the thread |
| Watch the plan shrink | Implements a task, then calls `refresh_model`; the editor reloads the code model and rebases your target onto it |

Everything is stored in `.archplan/` in the repository:

| File | What it holds |
|---|---|
| `config.json` | export command, model path, paths to exclude, components and layers, table owners, port, auto suggestion mode |
| `model.archmodel.json` | the as-is model, written by the exporter |
| `target.archmodel.json` | the target model |
| `base.archmodel.json` | the as-is model the target was last edited against, for rebasing |
| `state.json` | target revision and the plan's intent |
| `plan.md`, `plan.json` | the change plan, written by the editor |
| `threads.json` | the comment threads |
| `suggestions.json` | target changes the agent proposed, and what you decided, with your reason for a rejected refactor |
| `handovers.json` | planned refactors you sent to the agent, its batches and progress |
| `architecture.json` | the architecture profile: units, roles, rules and layers |
| `boundaries.json` | trust boundaries and trusted hops of the data flow diagram: proposed by the agent, confirmed by you |
| `baseline.json` | findings you accepted or dismissed, Claude's labels on findings, and the ratchet |
| `vocabulary.json` | terms you told archplan to ignore as glossary candidates |
| `vocab-cache.json` | the cached word counts per file |
| `activity.json` | what the agent did last, shown in the editor |
| `agents/` | which agent sessions are connected, which messages they received, and whether they are working |
| `hotspots.json` | the cached git history analysis |
| `suggest-state.json` | when archplan last asked Claude for refactor proposals |

Commit `.archplan/` to share the target, plan and threads with your team.
`server.json`, `activity.json`, `agents/`, `hotspots.json`, `vocab-cache.json`,
`suggest-state.json` and the logs are ignored.

In a message, `@[Label](anchor)` mentions a model item, for example
`@[Orders](comp:shop.orders)`. The editor and the agent both use this form.

## Commands

| Command | What it does |
|---|---|
| `archplan init [--export CMD]` | set up `.archplan/` in this repository |
| `archplan export` | run the export command |
| `archplan trust` | approve a cloned repository's export command |
| `archplan up [--open]`, `archplan down` | start or stop the editor in the background |
| `archplan serve` | run the editor in the foreground |
| `archplan status` | editor URL, model size, plan size, threads waiting |
| `archplan threads [--waiting agent]` | print threads |
| `archplan mcp` | the MCP server, on stdio |
| `archplan watch` | one line per saved diagram change, human comment, plan change or decision |
| `archplan hotspots [--since DAYS] [--json]` | components that change most, and pairs that change together without a dependency |
| `archplan provenance [--limit N] [--json]` | which edges between components the code shows, which the traces show and which both show, and the components no trace reaches |
| `archplan blast [--diff REF] [FILE ...] [--json]` | what traced entry points reach, the entry points a change touches, and the security tests to add |
| `archplan dfd [--json]` | the data flow diagram: processes, data stores, outside parties, flows and the trust boundary each flow crosses. See [Data flow and trust boundaries](#data-flow-and-trust-boundaries) |
| `archplan boundaries [list\|confirm ID\|reject ID\|remove ID] [--json]` | the entries of `.archplan/boundaries.json`; confirm or reject a proposed one |
| `archplan profile [infer\|show] [--json]` | propose an architecture profile, or show how the code conforms to it |
| `archplan profile list`, `archplan profile use NAME` | the framework profiles that match, with their fit; propose one of them |
| `archplan check [--format github] [--all] [--update-baseline] [--tighten] [--loosen REASON] [--export] [--min-weight N] [--json]` | new findings and the ratchet; exit 1 when there are new findings or a ratchet metric got worse, 2 on errors |
| `archplan ci [--base REF] [--base-model PATH] [--trust-config] [--no-export] [--summary PATH] [--sarif PATH] [--diagram-dir DIR] [--no-diagram] [--format github] [--all] [--min-weight N] [--json]` | check for a pull request: export, fail only on findings that are new against the base and the baseline, write a markdown summary and SARIF; exit codes as check. See [docs/ci.md](docs/ci.md) |
| `archplan diagram [--format c4\|mermaid\|svg\|png] [--target\|--diff] [--base-model PATH] [--focus ID] [--depth N] [--collapse] [--external] [--max-nodes N] [-o PATH]` | draw the model, the target, or what changes between them, as LikeC4, Mermaid, SVG or PNG. See [Diagrams](#diagrams) |
| `archplan detectors [--json]` | each detector: group, needs, whether it is on, missing data and its finding count |
| `archplan detectors enable\|disable\|trust\|run ID [--json]` | switch a detector on or off, approve an external one, or run one |
| `archplan annotators [--json]` | which annotator reads and writes each declaration key, and whether it is approved |
| `archplan annotators trust ID`, `archplan annotators read [--json]` | approve a project annotator; list the declarations in the code |
| `archplan annotators write FILE\|- [--apply] [--json]` | write changes to declarations as a patch, checked by reading it back; `--apply` applies it |
| `archplan schema [show\|tables] [--json] [--refresh]` | the database tables, their owner components, and foreign keys across components |
| `archplan schema --sqlite FILE`, `archplan schema --postgres --url-env VAR` | read the tables from a live database, only when you ask |
| `archplan glossary candidates [--component ID] [--top N] [--json]` | the words that characterise each component, ranked by tf-idf |
| `archplan hook` | hook: report threads that wait on the agent |
| `archplan export-python` | the built-in Python exporter |
| `archplan export-elixir`, `archplan trace-elixir` | the Elixir exporter and test tracer |
| `archplan trace-python [-C DIR] [--python PY] [--canary] [pytest\|unittest\|django] [ARGS...]` | run Python tests and record call sequences |
| `archplan trace-go [-C DIR] [-tags TAGS] [PACKAGES] [-- GO TEST FLAGS]` | run Go tests and record call sequences |
| `archplan export-ts [-C DIR]` | the TypeScript and JavaScript exporter (needs `node`) |
| `archplan export-lite [DIR] [--language L]` | the regex-based exporter for Java, Kotlin, C#, Ruby, PHP, Rust, Swift and Scala |
| `archplan exporters [--json]` | the exporters that match this repository, whether they are installed, and install hints |
| `archplan export-check FILE [--root DIR]` | check a model file against the exporter contract |
| `archplan model check FILE... [--root DIR]` | `export-check`, and also fail when a file is not in [canonical form](src/archplan/format/archmodel.md#canonical-form) |
| `archplan model format [--write] FILE...` | print a model file in canonical form, or write it back |

## Diagrams

`archplan diagram` draws components and the dependencies between them:

- the as-is model (default), the target (`--target`), or what the target
  changes (`--diff`);
- `--base-model PATH` draws what changed from an older model file to the
  as-is model, or to the target with `--diff`.

In a diff, added components and dependencies are green, removed ones red
and dashed, and renamed or moved components amber. A component whose id
changed but whose path did not counts as renamed.

| Format | Output |
|---|---|
| `mermaid` (default, `.mmd`, `.md`) | a `flowchart` that GitHub renders inline in Markdown |
| `c4` (`.c4`) | a LikeC4 model: components as elements, nested by path, dependencies as relationships, and an `index` view. Run `likec4 start` in its folder |
| `svg` (`.svg`) | a layered layout, top to bottom as in the editor, drawn in pure Python |
| `png` (`.png`) | the SVG, rasterized with cairosvg, `rsvg-convert` or ImageMagick's `magick`; archplan tells you how to install one when none is there |

The format comes from the extension of `-o`, or from `--format`.

For a large model, `--focus ID` keeps a component (an id, name or glob such
as `api.*`) and its neighbours up to `--depth N` steps away, and
`--collapse` folds nested components into their top-level component.
archplan refuses to draw more than `--max-nodes` components (150 by
default). `--external` adds third-party components.

LikeC4 does not allow a relationship between an element and its own
ancestor. When a component depends on a component nested under it, or the
other way round, the nested one moves up to be its sibling.

`archplan ci` puts a diagram of the dependencies a pull request changes in
its summary. See [docs/ci.md](docs/ci.md#diagrams).

## Hotspots

`archplan hotspots` reads the year of git history up to the HEAD commit
(`--since DAYS` to change it). A hotspot is a component that changes in many commits. Two
components are coupled when they change in the same commits. The degree is
the number of shared commits divided by the commits of the less active of the
two. A coupled pair with no dependency in the model is hidden coupling: the
code's imports do not explain why they change together.

The analysis maps each changed file to a component with the model's `match`
patterns and `path`. Commits that touch more than 50 files are skipped as bulk
changes. Cleanup commits do not count towards coupled pairs: commits whose
conventional-commit type is `chore`, `ci`, `style` or `build`, or whose scope
is `lint`, `ci`, `fmt` or `format` (such as `feat(ci): ...`). They still count
as changes for hotspots. Only git runs, with hooks, fsmonitor and signature checks switched
off. The result is cached per HEAD in `.archplan/hotspots.json`.

The same pass also counts co-change per file, for the files in the model's
`files` section. Lockfiles, vendored and generated code, migrations and
translations are left out. A commit with more than 25 files, not counting those, is skipped.
A file pair is kept when it shares 3 or more commits and a degree of 0.3 or
more; the 600 strongest pairs are cached with their commits and the commit
subjects. The `history.modularity_violation` detector reads them.

## Architecture profile

The profile in `.archplan/architecture.json` describes the shape every unit
of the code should have. A unit is a folder that matches a glob, such as
`core/systems/*` or a Django app. A role is a kind of file inside a unit,
found by file name patterns such as `*_view.ex` or `models/**`. Rules say
which roles may call which (`calls`), or that one file needs a partner
(`pair`, for example `<stem>_view.ex -> <stem>_view_builder.ex`). Layers
order the components from top to bottom.

`archplan profile infer` proposes a profile. It first tries the framework
profiles in [`src/archplan/contrib/profiles`](src/archplan/contrib/profiles):
Django, FastAPI, Flask, Phoenix, Rails, Laravel, Spring, ASP.NET Core, Go
(standard and hexagonal layouts), React, Next.js, Angular, Vue, NestJS and
Express. Each one says which files and manifest dependencies identify the
framework. When none fits, or the inferred profile fits much better, it looks
for file name shapes that recur in at least 30% of the units, and keeps the
call rules that hold for at least 90% of the file references.
`archplan profile list` shows the matches and their fit, and
`archplan profile use NAME` proposes one. A project can add or replace
profiles in `.archplan/profiles/`; see
[`src/archplan/contrib/README.md`](src/archplan/contrib/README.md). A proposal never overwrites a locked
profile. `archplan profile` shows the role coverage and the rule breaks.

Rules need the file references in the model's `files` section. The Python,
Elixir, TypeScript and lite exporters write it.

## Findings and `archplan check`

A finding is something archplan notices in the model. Each one has a
strength (strong, medium or weak) and a basis, such as "19 of 20 units
follow it".

| Kind | What it reports |
|---|---|
| `profile.rule` | a unit breaks a calls rule of the architecture profile |
| `profile.pair` | a unit has files without their partner, such as a view without a view builder |
| `structure.cycle` | two or three components that depend on each other in a cycle, with the cheapest cut: the dependency with the fewest references |
| `structure.tangle` | four or more components that all reach each other, as one finding named after the hub. The evidence lists a small set of cuts that breaks every cycle. When the tangle grows past its baselined size, it is new again |
| `structure.repeated_orchestration` | 3 or more entry points that make the same run of 3 or more calls to at least two participants, such as load, check access, save and publish (needs `sequences`). The calls are the ones made directly inside each entry point. The move is an application service, pipeline step or middleware. Entry-point files that change together in git (cached `archplan hotspots`) weigh more |
| `layers.upward` | a component depends on a higher layer of the profile |
| `layers.policy` | a dependency the target's policy forbids |
| `vocabulary.leak` | a component uses a term of a concept it should not (needs glossaries) |
| `types.fields` | a type with 25 or more fields, 3 or more groups of related fields, or 6 or more boolean flags |
| `types.synonyms` | types in different components that share 70% or more of their field names. With glossaries, types named after separate concepts, each owned by its own component, weigh less; types all named after one concept weigh more, and the move keeps the owner's type |
| `history.coupling` | components that change together without a dependency (from the cached `archplan hotspots`). Two components that implement the same interface are expected to change together, so their pair needs degree `sibling_degree` (default 0.8) instead of `degree` (default 0.5) |
| `history.modularity_violation` | files in different components that change together while neither refers to the other: no import, call or type reference, also not through a package's `__init__.py` or `index.ts` (needs `files` and the cached `archplan hotspots`). After Xiao, Cai and Kazman (DRSpaces, DV8). One finding per component pair, or per file name repeated across components (such as `api/schema.py`). It weighs shared commits, degree and bug-fix commits on the files; `fix_words` lists the words that mark a commit subject as a bug fix. Unlike `history.coupling`, it works per file and also reports files whose components do depend on each other. When the files share string literals or field names that few other files use (at most `rare_files` of them, default 10%), the finding names them as the likely shared knowledge |
| `history.large_active_file` | a file of `min_lines` (400) or more lines with `min_commits` (10) or more commits that changes for 2 or more reasons: groups of partner files that change with it in different commits (a partner shares `min_together` commits and `min_degree` of them) (needs `files` and the cached `archplan hotspots`). Each group is a responsibility to extract next to its partners; the part that changes alone can stay. After Lefever, Cai, Kazman and Fang (arXiv 2302.09153) |
| `concepts.state_flags` | types that keep their state in 3 or more boolean flags (`is_*`, `has_*`, a flag next to a `*_at` timestamp); one finding per component |
| `concepts.data_clump` | the same 3 or more field names in types of 2 or more components, such as street, city and zip |
| `concepts.raw_ids` | fields such as `invoice_id` that hold another component's concept as a plain string or number |
| `concepts.untyped_bag` | map, dict, `Any`, `interface{}` or JSON fields on types that other components use |
| `concepts.units_in_names` | one quantity named with different units across components, such as `amount` and `amount_cents` |
| `concepts.string_enum` | a field compared with several string values across components (needs `literals`). Also the same test, on the same field with the same set of values, written in 2 or more components (`decision_components`): one rule decided in several places. Only identical value sets count |
| `concepts.bool_params` | components whose public functions take boolean flags (needs `signatures`) |
| `concepts.missing_operation` | functions in 2 or more components that do the same thing to another component's type: their parameters refer to the same types of one owner, their names match once the type's words and generic verbs are left out (`order_total`, `calc_total`), and they return the same type (needs `signatures`). Conversions such as `to_json` or `render` do not count. The move is an operation on the owner, or a call to the one it already has |
| `boundaries.stability` | components in the zone of pain (stable and concrete) or of uselessness (abstract and unused), from Martin's metrics |
| `boundaries.balance` | dependencies out of balance, after Khononov's balanced coupling: strong coupling (`min_strength`, default `functional`: the two change together; `intrusive`: the downstream writes the upstream's tables or reads them with SQL; `model`: it uses the upstream's concrete types or queries its tables through their ORM types) over a long distance (`far` folder steps, plus `owner_distance` for different owners) on a volatile upstream (among the `volatile_share` most changed components, with `min_commits` or more). Needs the cached `archplan hotspots`. The strength, distance and volatility of every dependency are in the result's extras |
| `boundaries.unused_public` | files with public types in a component others depend on, which only that component uses (needs `files`) |
| `boundaries.misplaced_file` | files whose links point to another component more than to their own (needs `files`). The links are the files a file refers to, the files that refer to it (`incoming`, default 0.5), and the files it changes together with (degree `min_degree` or more, cached hotspots). A reference to a file many files use, or from a file that uses many, counts less (`hub`); so does one to an enclosing component's files. The other component needs `min_links` votes, `ratio` times those of the file's own component and `min_share` of all. When the words of the file's identifiers are much closer to its own component, it is left out. One finding per component pair; the move is `move_type` for the file's types, and the finding says when that removes the dependency. After Jabeen et al. (arXiv 2610.19769) and PairSmell (Zhong et al., arXiv 2411.01012) |
| `boundaries.unrelated_parts` | a component whose files fall into 2 or more groups of `min_group` files that neither refer to each other nor change together: a split candidate. Groups whose words are alike weigh less. After PairSmell's inapt collocated pairs |
| `evolution.ownership` | components with many active authors and no clear owner, and authors spread over many components (cached hotspots) |

Each finding has a weight from 0 to 100: how much it matters. A detector
starts from a base for its kind and adds factors: how many components,
files and sites are involved, one occurrence or a series, where a term
occurs, how many components depend on the ones involved, how often they
change (from the cached `archplan hotspots`) and whether a dependency points
up the layers. `weight_basis` lists each factor with its effect.
Findings about duplicated knowledge (a scattered decision of
`concepts.string_enum`, `concepts.missing_operation` and
`structure.repeated_orchestration`) also weigh the history of the copies'
files: commits that changed several copies, and, weighing more, bug fixes
that changed some copies and missed others. Such a fix suggests the copies
have drifted apart (after Yokomori and Inoue, arXiv 2409.08555). The finding names
the fix and the files it missed in `evidence.history`. The
strength follows from the weight: strong from 65, medium from 40, else weak.
For a vocabulary leak, a term that only shows up in comments weighs least,
then strings, local names, field names, function names, type names, and the
public API (exported declarations and routes) most. Findings are listed by
weight. The weight is not part of the finding's id, so a dismissed or
accepted finding stays so when its weight changes.

Each finding also says where the editor shows it, in `focus`: a list of
views, the first one the default.

```json
"focus": [{"view": "types", "nodes": ["shop.Order", "billing.Invoice"],
           "fields": {"shop.Order": ["street", "city"]}},
          {"view": "components", "nodes": ["shop", "billing"], "edges": [["shop", "billing"]]}]
```

`view` is `types`, `components`, `roles`, `sequences` or `glossary`.
`nodes` are the model's ids of that view's elements: type, component,
unit, sequence or concept ids. `edges` are pairs of node ids, `fields`
marks fields per type, `files` marks files in the Roles view, and `label`
names the link. A data clump opens the Types view with its types selected
and the shared fields marked; a cycle opens the Components view with its
edges. When a finding has more than one entry, its card has "Show in"
links.

In the editor you discuss a finding, dismiss it with a reason, or accept it
as is. Accepted and dismissed findings go into `.archplan/baseline.json`.
Commit that file. From then on only new findings show.

`archplan check` lists the new findings. It exits with 1 when there are any,
0 when there are none, and 2 on errors. `--update-baseline` accepts all
current findings, for a first run on an existing codebase. `--min-weight N`
leaves out new findings that weigh less than N; set a default with
`"check": {"min_weight": 40}` in `.archplan/config.json`.

`--export` runs the configured export command first. It runs only once a
person approved that command with `archplan trust`.

For pull requests, use `archplan ci`. It runs the export command, compares
with the base branch, and writes a summary and SARIF. A GitHub Actions step:

```yaml
- run: pip install git+https://github.com/vloothuis/archplan
- run: archplan ci --base origin/${{ github.base_ref }} --format github
  env:
    ARCHPLAN_CI_TRUST: "1"
```

[docs/ci.md](docs/ci.md) has the full workflow and explains when
`ARCHPLAN_CI_TRUST` is safe.

### The ratchet

The baseline also keeps a few project-level numbers that may only get
better: the weight of the open findings per group, the size of the largest
tangle, the dependencies inside cycles, the upward layer dependencies and
the propagation cost. `archplan check` fails when one of them got worse,
and names the findings behind it. `--tighten` writes the numbers that got
better; `--update-baseline` does that too. Only `--loosen REASON` writes
worse numbers, and the baseline keeps the reason. See
[docs/ci.md](docs/ci.md) for the metrics, the tolerances and a GitHub
Actions workflow.

### Detectors

Each kind comes from a detector. A detector needs some data in the model,
such as `fields`, `files`, `signatures` or `literals`, or the cached git
history. When the data is not there, the detector does not run, and
`archplan check` says why under "Not checked". `archplan detectors` lists
every detector with its needs and its finding count.

Switch a detector off, or change its settings, in `.archplan/config.json`:

```json
"detectors": {
  "boundaries.unused_public": {"enabled": false},
  "types.fields": {"params": {"large_type": 40}}
}
```

`archplan detectors enable ID` and `archplan detectors disable ID` edit that
file. The editor uses `GET /api/detectors` and `PUT /api/detectors/ID`. The
metrics behind `boundaries.stability` (Ca, Ce, I, A, D per component) are at
`GET /api/metrics`.

An external detector is a command. Put a JSON file in
`.archplan/detectors/`:

```json
{"id": "concepts.money", "name": "Money as float", "group": "concepts",
 "needs": ["fields"], "command": "python3 tools/money.py {ctx}",
 "params": {"limit": 3}, "timeout": 60}
```

archplan writes the model, the settings and the files per component to a
temporary JSON file and puts its path in place of `{ctx}`. The command
prints `{"findings": [{"key", "title", "detail", "strength", "basis",
"components", "files", "evidence", "focus", "weight", "weight_basis"}]}`.
Only `key` and `title` are required. archplan keeps at most 200 findings,
shortens long text, drops paths outside the repository and focus entries
with an unknown view, keeps at most 5 focus entries and 12 weight factors,
limits the weight to 0 to 100, and makes each id from the detector id and
the key. Without a weight, the strength sets it. The command comes from the repository, so
it runs only after a person approves it: `archplan detectors trust ID` in a
terminal. `archplan check` and `archplan detectors run ID` run it; the
editor shows the last result.

## Database schema

After an export, archplan adds a `schema` section to the model when it
finds a database schema in the repository. It needs no database. It reads
Django models, Ecto schemas and `priv/repo/migrations`, `db/schema.rb`,
`schema.prisma`, and `schema.sql` or `structure.sql` (also
`pg_dump --schema-only` output).

Each table gets an owner component: the component of its ORM type, or else
the component whose code writes it most. A table that still has no owner
goes to the component whose files hold its `CREATE TABLE` statement. That
statement can be a string literal in the code or a line in a `.sql` file,
such as a migration. A file belongs to the component that owns its path. When
two components create the table in as many files, neither gets it. Test
files and the `schema.sql` or `structure.sql` dump do not count. archplan
also records which components use each table through the ORM, which ones
write it, and raw SQL reads and writes. Raw SQL is found in Elixir, Python,
Ruby, TypeScript, JavaScript and Go files. In Go, SQL in comments does not
count.

SQLite keeps a full-text search table `x` in shadow tables such as `x_data`,
`x_idx` and `x_config`. Each shadow table gets the owner of `x`, and counts
as used when `x` is used.

To name owners yourself, add `schema.owners` to `.archplan/config.json`. A
key is a table name or a glob on table names. The config wins over every
other way to find an owner:

```json
"schema": {"owners": {"entities": "store", "comment*": "sqlitecomments"}}
```

An exact name wins over a glob. Among globs, the first one in the file wins.
`archplan schema` warns about a component that is not in the model and a
key that matches no table. The config applies when archplan builds the
section, so run `archplan schema --refresh` or a new export after a change.

`archplan schema` shows the tables per owner and the foreign keys across
components. `archplan schema tables` lists the columns. The editor reads the
same data from `GET /api/schema`.

To read a live database instead, ask for it:

- `archplan schema --sqlite app.db` opens the file read-only.
- `archplan schema --postgres --url-env DATABASE_URL` runs `psql` with the
  URL from that environment variable. archplan never stores or prints the
  URL.

The result is kept in `.archplan/schema-live.json`, so later exports keep
it. `archplan schema --drop-live` forgets it.

The data detectors read the schema:

| Kind | Finds |
|---|---|
| `data.shared_table` | a table that two or more components write |
| `data.cross_fk` | a foreign key from one component's table to another's, with the layer direction when the profile has layers |
| `data.polymorphic` | type and id column pairs, such as `subject_type` and `subject_id` |
| `data.json_bag` | JSON columns, weighted by how many components use the table |
| `data.flag_columns` | three or more boolean or nullable timestamp columns that hold a state |
| `data.repeated_columns` | the same group of columns in three or more tables |
| `data.enum_mismatch` | allowed values in the database that differ from the code's enum or literals |
| `data.orphan_table` | a table without an owner, or without use in the code |

## Refactor proposals

archplan ranks refactor opportunities from what it already knows: new
findings, churn, dependency fan-in and misplaced glossary terms. Findings
about the same component pair or cycle form one opportunity. The value of an
opportunity is its severity times the churn and the fan-in of its
components. Each comes with one to three hints, such as "invert this
dependency" or "split this type by its field groups".

Ask Claude for proposals in the editor. Claude reads the opportunities, reads
the code, and proposes small refactors as target edits with a rationale.
archplan applies each proposal to a copy of the target and recomputes the
cycles, upward layer dependencies and policy breaks. It shows which findings
the proposal fixes and which it introduces. Other fixes are claims.

For each proposal you can:

- **plan** it: the edits go into the target, and a planned refactor holds the
  title and rationale;
- **discuss** it in a thread first;
- **reject** it with a reason. Claude sees the reason and does not propose the
  same idea again.

In auto mode, archplan asks Claude for proposals by itself: after an export
that makes new findings, and when no proposal is pending any more. It asks
at most once an hour, and never while a request is still open.

## Glossaries

Each component can have a `GLOSSARY.md` next to its code. It names the
concepts the component owns, the concepts of other components it may use,
and those it must avoid. archplan reads these files after every export and
adds a `vocabulary` section to the model, unless the exporter already wrote
one. It also counts where a component names a concept it does not own. The
editor shows these uses as leaks.

```markdown
---
owns:
  Cart item: [cart item, basket]
  Payment webhook: [webhook]
uses: [product]
avoid: [stripe]
technical: [Payment webhook]
---
**Cart item**: one product line in a cart.
```

Owned concepts are domain concepts unless `vendor` or `technical` lists them.

archplan helps you write the first glossaries. It counts the words in the
identifiers, strings and comments of each component's files. Words that are
frequent in one component and rare in the others rank highest (tf-idf).
Words in type names get a boost. Claude reads these candidates with their
sample identifiers and the other components that use them. It then proposes
concepts with one-line definitions as a suggestion you can review. Words you
mark as noise go into `.archplan/vocabulary.json`.

## Declarations in the code

Some facts are decisions, not something an exporter can find: the trust zone
a component is in, the components through which others must reach it (its
gateways), the components that wrap it at wiring (`gated_by`), which
functions are guards (they authenticate or authorize), which functions are
sinks (they write or read data that needs a permission check first), how
outside input is checked (see [Input checks](#input-checks)), the trust
boundary a function's data flows cross (`boundary=<id>`, see
[Data flow and trust boundaries](#data-flow-and-trust-boundaries)), and which
entry points need an authenticated
caller (`auth=required`) or also a check of what that caller may do, such as
read the record the request names (`auth=authz`). These
declarations live in the repository, next to the code. After every export,
archplan reads them into the model's `declarations` section.

By default they are marker comments above a declaration, and `zone:`,
`gateway:` and `gated_by:` lines in the front matter of a component's
`GLOSSARY.md`:

```python
# archplan: auth=none reason="load balancer health check"
def health(request): ...
```

`gated_by: [visibility]` says that consumers get the component through
`visibility` at wiring. Use it for a base reader that has no checks of its
own, when the program's wiring wraps it in a decorator that checks access.
The decorator depends on the reader, not the other way round, so no static
path passes a check. `security.unguarded_path` then treats a path through
the reader as checked for an entry component that depends on `visibility`,
directly or through other components. Unlike `gateway`, it does not ask
other components to stay away, so `security.gateway_bypass` ignores it.

### Input checks

Four keys say how outside input travels through the code:

- `validates` marks a function that checks or parses input, such as a form
  schema or a changeset. `validates=html` marks one that makes input safe for
  one kind only, such as an escaper.
- `interprets=<kind>` marks a function that runs or resolves its input as
  `sql`, `shell`, `path`, `html`, `url`, `code` or `deserialize`. Unchecked
  input can change what such a function does.
- `source` marks a function that brings in outside input other than a
  request, such as a webhook body or a queue message.
- `trusts` marks a function that assumes its caller checked the input.

```go
//archplan:interprets=sql
func (s *Store) RawQuery(q string) (Rows, error) { ... }
```

`security.unchecked_input` follows each trace from its entry point, or from
a source, and reports a function declared `interprets` or `trusts` that the
input reaches before any validator. A trace shows calls, not values, so
the finding says where to look. It is not proof that the input is unsafe.
Its evidence lists the calls the function runs under, which pass the
unchecked input on to it. Read those first. `archplan blast` shows the same
list per entry point.

A canary turns that into proof either way. Write tests that send the canary
marker, `apcanary'"<i>;$(id)/../`, as input, such as a search term or a
form field. Then trace them with `--canary`:

```sh
archplan trace-python --canary pytest tests/api
archplan trace-elixir -C core --canary test
```

The tracer notes which calls receive the marker, and whether it reaches a
library call that runs it, such as a SQL query or a shell command, unchanged.
A marker that arrives unchanged is a strong finding, also for a function
nobody declared. A bound parameter or escaping changes or removes the
marker, and then a declared function's finding goes away. See "Canary" in
[format/archmodel.md](src/archplan/format/archmodel.md#canary).

A project can read and write them in its own form instead, such as its
language's annotations or database column comments, with an annotator
plugin in `.archplan/annotators/`. Each key has one owner.
`archplan annotators write` and the agent's `annotate` tool write changes in
a scratch git worktree, read them back to check them, and return a patch;
`--apply` applies it. The contract is in
[`annotator-plugins.md`](src/archplan/format/annotator-plugins.md).

The security detectors read the declarations:

| Kind | Finds |
|---|---|
| `security.unguarded_entry` | a traced entry point whose request passes no guard: strong when it is declared `auth=required`, or `auth=authz` and the request passes no authorization guard; weak when it has no auth declaration. A test that makes several requests has each judged on its own. A request refused (`status:4xx` or `halt`) before it reaches a sink, and a sequence marked `"guards": "off"`, are left out. Needs sequences. |
| `security.unchecked_entry` | an entry point declared `auth=authz` whose code, with the functions of its file that it calls and the file's plugs and filters, names no authorization guard. With signatures, it also reads the functions it calls in other files of its package (its component, same folder). A call on a value, such as `ops.run()`, resolves by the receiver type, so a common name does not pull in an unrelated function. It reads at most `max_functions` functions (30). Static, so it covers entry points no test runs; a traced request that passes the guard clears it. Medium. |
| `security.unguarded_sink` | a trace that calls a write sink before any authorization guard (`guard` or `guard=authz`), strong; or a read sink with no such guard anywhere in the trace, medium. Calls inside a guard are its own. A `guard=authn` guard does not count. Needs sequences. |
| `security.untested_denial` | an entry point declared `auth=required` or `auth=authz` whose traced requests pass the guard it needs, but none shows the guard or the entry point refusing a caller (a call `outcome` such as `raise`, `error`, `halt` or `status:403`, or a test title such as "rejects another user"). Names the guard to make fail and the sinks the request reaches. Medium; weak when the traces record no outcomes. Needs sequences. |
| `security.risk_hotspot` | a component in the top quarter by commits that lies on the traced path of entry points that reach sinks. Its weight follows the riskiest of those entry points (see Blast radius). Needs sequences and the cached `archplan hotspots`. |
| `security.unchecked_input` | a trace that passes outside input to a function declared `interprets=<kind>` before any function declared `validates` (or `validates=<kind>`), or to a function declared `trusts` before any validator. Input starts unchecked at the entry point of each step of a test, and at a call of a function declared `source`. Its weight follows the kind: `shell` and `code` most. Evidence lists the calls that pass the input on to that function. Medium or strong. With a canary in the traces, a marker that reaches a library call unchanged is a strong finding, also without declarations. Needs sequences. |
| `security.untraced` | a declared guard or entry point that no trace calls, in a component the traces do visit: a guard wired nowhere, or a route nothing reaches. Weak. Needs sequences. |
| `security.open_entry` | an entry point declared `auth=none` without a reason |
| `security.boundary_flow` | a flow of the data flow diagram that crosses a trust boundary without authentication, encryption or input validation. It names the boundary, its description and assumptions. An undeclared boundary is the worst case: weak, with encryption and outbound controls "unknown". On a declared boundary, a control that neither the code nor a confirmed entry shows is missing. A trusted or in-process hop gives none. See [Data flow and trust boundaries](#data-flow-and-trust-boundaries). |
| `security.zone_dependency` | a dependency from a more trusted zone to a less trusted one, or one that skips a declared zone |
| `security.gateway_bypass` | a dependency on a component that declares gateways (`gateway: [a, b]`) from a component that is none of them and does not implement its interfaces. Weak; strong when a trace shows the call. |
| `security.unguarded_path` | a dependency path from an entry point's component, through other components, to a `restricted` zone component, on which no component is a guard's, depends on one or is a declared gateway of the target. A component declared `gated_by: [X]` also counts when the entry component depends on X, directly or through other components. Static, so it covers code no trace runs. Weak. |
| `security.guard_outlier` | a traced entry point that does not call a check which most of its siblings call. Siblings are the entry points of one file, or else of one component. A check is a declared guard, or a function whose name contains one of the fragments in `names` (switch off with `use_names`). It reports when at least `min_siblings` (4) entry points share the group and at least `share` (0.75) of them call the check. It needs no auth declarations: the siblings show the rule. Entry points declared `auth=none` are skipped. Weak. Needs sequences. |

Security findings carry the weakness they stand for: `cwe`, a list of CWE
(Common Weakness Enumeration) identifiers such as `CWE-862`, and `owasp`,
the category in the OWASP Top 10 of 2021 and of 2025. Kinds without one
matching weakness, such as `security.untraced`, have neither.
`security.unguarded_entry`, `security.unguarded_sink`,
`security.unguarded_path` and `security.guard_outlier` also record the
path that shows the finding, step by step, as `hops` in their evidence: the
traced calls, or the dependencies with the file and line that show each.

Zones are ordered by the `order` setting of `security.zone_dependency`,
from the least trusted: `internet`, `dmz`, `internal`, `restricted` by
default.

### Static and traced edges

The dependencies come from reading the code, the sequences from running it.
Each misses what the other sees. `archplan provenance` puts every edge
between two components in one of three groups:

- `both`: a dependency that a traced call confirms.
- `static`: a dependency no trace shows. It is not observed, which is not
  proof that the call never happens: no test may run that path.
- `dynamic`: a traced call without a dependency. The static model misses
  it, for example a call through dynamic dispatch.

A traced edge lists the sequences that show it. The command also lists the
components no trace reaches. The agent sees the same per dependency, as
`observed` in `get_item("cedge:<from>-><to>")`.

### Blast radius

`archplan blast` lists what each traced entry point reaches: the components
its requests pass, its guards, the sinks it reads or writes and the zones it
crosses. Each entry point gets a risk score. A write sink adds the most,
then a read sink, then `auth=authz`. Gaps add more: no guard on its traced
requests, no test that shows a refusal, or input that reaches a function
declared `interprets` or `trusts` unchecked. The output ends with the
security tests to add, by risk. For an entry point with unchecked input, it
also lists the calls that pass that input on, to review first.

`archplan blast --diff develop` (or `archplan blast FILE ...`) lists the
entry points that the change touches, so you can review those paths and run
their tests first. A file touches an entry point when it declares the entry
point, a guard or a sink on its path, or when it is in a component that the
entry point's requests pass. A changed file that passes an entry point's
unchecked input on is named first. The agent gets the same from `get_blast_radius`.

With the cached `archplan hotspots`, `security.risk_hotspot` marks the
components that change often (the top quarter by commits, at least 5) and
that lie on paths to sinks. Traces only cover what the tests run, so an
entry point that no test runs has no blast radius.

## Data flow and trust boundaries

`archplan dfd` derives the skeleton of a data flow diagram (DFD) for a
threat model from the model and the repository's deploy config. It runs
nothing: it reads the files as text.

- **Processes** are the deployable units: `Procfile` entries, the `CMD` and
  `ENTRYPOINT` of each `Dockerfile`, compose services with `build`, mix
  releases, `manage.py` (when nothing else describes the program),
  `[project.scripts]` in `pyproject.toml`, `bin` and `scripts.start` in
  `package.json`, and Go `main.go` programs. archplan maps each command to
  the components it names (`gunicorn shop.wsgi`, `celery -A shop.tasks`,
  `python -m pkg`, `./cmd/api`) and adds every component they depend on,
  because imported code runs in the same process. A web server and a worker
  of one monolith stay two processes.
- **Data stores** are the database of the `schema` section, compose services
  with a database, cache, search, object storage or broker image, and the
  stores and queues behind client libraries the code depends on (psycopg,
  redis, boto3, celery, kafka and others). A queue is a data store here.
- **Outside parties** are the callers of entry points (HTTP clients, an
  operator at a terminal, senders of outside input declared `source`) and
  third-party APIs reached through client libraries (requests, stripe,
  httpx and others). Other libraries run in the process and are no party.
- **Flows** go from the side that starts them: requests into routes and
  declared entry points, commands, reads and writes of tables, calls of
  APIs, and traced HTTP or queue hops between processes. Each flow lists the
  data it carries (routes, parameter types, tables, libraries) and where the
  code shows it.

What the exporters give: routes come from the Go exporter only; elsewhere
HTTP entry points come from `auth` declarations and traces. Database tables
come from the built-in schema readers (Django, Ecto, Rails, Prisma, SQL).
Traced hops between processes need sequences (`archplan trace-python`,
`archplan trace-elixir`, `archplan trace-go`).

### Trust boundaries

archplan cannot know where each process runs, so it assumes the worst:
every flow crosses a trust boundary, unless the product itself runs both
ends in one process, such as an SQLite file. You change that in
`.archplan/boundaries.json`, one entry per boundary or trusted hop:

```json
{"entries": [
  {"id": "public-edge", "kind": "boundary", "name": "Internet edge",
   "flows": [{"from": "external:http-client", "to": "process:web"}],
   "description": "The load balancer in front of the web process.",
   "context": "Managed by the platform team.",
   "assumptions": ["TLS ends at the load balancer"],
   "controls": [{"kind": "encryption", "text": "TLS 1.2 or later"}],
   "status": "confirmed"},
  {"id": "app-db", "kind": "trusted", "flows": [{"from": "process:*", "to": "store:db"}],
   "description": "The database only accepts connections from the app subnet.",
   "status": "proposed"}]}
```

- `flows` match the node ids of `archplan dfd` with globs (`*`, `?`).
- `controls` are `authentication`, `encryption` or `validation`, each with
  a line of text.
- A trusted hop needs a description or assumptions that say why.
- The agent proposes entries with `propose_boundaries`. A proposed entry
  changes nothing. You confirm or reject it in the editor's **Data flow**
  tab, or with `archplan boundaries confirm ID`. Confirming records the
  flows the entry matches at that moment; its trust and controls apply
  only to those. A process added later is worst case again until you
  confirm the entry once more.
- The agent cannot replace or remove a confirmed entry. It can still edit
  the file like any other file, so review changes to
  `.archplan/boundaries.json` in the pull request.

A marker comment names the boundary a function's flows cross:

```python
# archplan: boundary=public-edge
def webhook(request): ...
```

A marker can only name a boundary. It cannot make a hop trusted or add a
control, so a change in the code never lowers scrutiny. A boundary named only
in code counts as declared, without description or controls.

`security.boundary_flow` reports the flows that cross a boundary without
authentication, encryption or input validation. For a flow into a process
it judges each entry point: authentication is verified by a traced request
that passes a guard, declared by `auth=required` or `auth=authz`, accepted
by `auth=none` with a reason, or missing. Input validation is verified by a
traced call of a `validates` function, or seen when the entry point's code
names one. Encryption, and the controls of a flow out to a store or an API,
are deployment settings: only a control on a confirmed entry shows them.

The JSON of `archplan dfd --json` is meant for renderers too: nodes have
`kind` `process`, `store` or `external`, and each flow has
`boundary.state` `declared`, `trusted`, `colocated` or `undeclared`. The
format is in [`dfd.md`](src/archplan/format/dfd.md).

## Exporters

An exporter writes an [archmodel/1](src/archplan/format/archmodel.md) file.
`archplan init` picks one from the files in the repository:

- **Go** (`go.mod`): [`exporters/archplan-go`](exporters/archplan-go), run with
  `go run github.com/vloothuis/archplan/exporters/archplan-go@v0.YYMM.N`.
  `archplan init` writes the exporter version that was released with the
  running archplan, so the model does not change when a new exporter comes
  out. A development build writes `@latest`. It reads
  `.go-arch-lint.yml` when present, and call traces with `-steps`:
  `archplan trace-go` runs the tests and writes them to
  `.archplan/sequences-go`, where the default command reads them.
  It lists file references and the routes registered on a `net/http`
  `ServeMux`.
- **Python** (`pyproject.toml`, `setup.py`): `archplan export-python`, built in.
  It reads import-linter `forbidden` contracts as rules, and Django model
  fields as type fields. `archplan trace-python` runs the tests and records
  call sequences. See [Python tracing](#python-tracing).
- **Elixir** (`mix.exs`, in the root or a subdirectory):
  `archplan export-elixir`, which needs `mix`. `archplan trace-elixir` runs
  tests and records call sequences. See [`exporters/elixir`](exporters/elixir).
- **TypeScript and JavaScript** (`package.json` with `tsconfig.json` or
  sources, in the root or a subdirectory such as `frontend/`):
  `archplan export-ts`, which needs `node` and the project's own `typescript`
  package, so run `npm install` first. It follows `tsconfig.json`, including
  `paths` aliases such as `@/`, and reads the `<script>` blocks of Vue and
  Svelte files. Components are folders under `src`; npm packages are external
  components. It runs the project's installed `typescript`, so `archplan
  init` does not approve it: read the command, then run `archplan trust`.

The Go, Python, TypeScript and Elixir exporters also list function signatures,
string literals and enum-like value sets (`signatures`, `literals` and
`enums` in the [format](src/archplan/format/archmodel.md)). Detectors use
them to find concepts the code has no type for.

- **Java, Kotlin, C#, Ruby, PHP, Rust, Swift and Scala**: `archplan export-lite`,
  built in. It reads the source with regular expressions, not a compiler.
  Components are packages, namespaces or folders. It resolves imports to
  files (Java and Kotlin packages, C# `using`, PHP `use` with PSR-4, Ruby
  `require` and Zeitwerk constants, Rust `mod` and `use`) and lists types
  with simple fields. It misses calls and anything a compiler would infer;
  see [its limits](src/archplan/format/archmodel.md).

### Python tracing

`archplan trace-python` runs a Python project's tests with a tracer and
writes one trace file per test to `.archplan/sequences`. `archplan export`
turns them into sequences.

```sh
archplan trace-python                        # all tests, with the runner it picks
archplan trace-python pytest tests/api -k order
archplan trace-python unittest discover -s tests
archplan trace-python -C src django openzaak.components.zaken --keepdb
```

It runs the tests with the project's own python: the active virtual
environment, then `.venv` or `venv`, then `python3`. Use `--python` to name
another one. Without a runner, it picks one as follows:

- pytest, when that python has it. For a Django project (one with
  `manage.py`), pytest-django must be installed too.
- `manage.py test`, for a Django project without pytest-django.
- unittest, otherwise.

pytest also runs unittest classes, and Django's test runner is built on
unittest, so the tracer records tests in all three. Arguments after the
runner go to it.

What it records:

- Calls of functions in the project's own files. It skips virtual
  environments, test files, migrations, lambdas and dunder methods other than
  `__call__`. Calls within one module are not kept.
- Only while a test function runs, not its fixtures or `setUp`. Calls in other
  threads, such as those of a live server, count for the running test.
- Module and qualified name only. Argument and return values are never
  recorded. A call that may have refused gets the kind of its outcome:
  `raise` (Python 3.12 and later), `false` or `status:4xx`.
- A call reached through a web framework's request handling gets the actor
  `Client`. A call from the test itself gets `Test`. When a test makes
  requests, only the requests are kept, not the test's own calls such as
  factories that create records. Set `ARCHPLAN_TRACE_TEST=1` to keep both.
- The trace's entry is the view that the framework dispatches to. This can be
  a Django view, a DRF viewset action such as `ZaakViewSet.create`, a Ninja,
  Flask or FastAPI endpoint, or an `http.server` handler. It is named even
  when DRF supplies the handler or refuses the request first. Without a
  view, the entry is the first request. A test that makes no requests has no
  entry, so the security detectors do not take its first call for an entry
  point.
- With `--canary`, whether arguments hold the canary marker, never the
  values. It also notes calls of library functions that run or resolve
  input: Django's cursor, `mark_safe`, psycopg, SQLAlchemy's `text` and
  `exec_driver_sql`, `subprocess` with `shell=True`, `os.popen`,
  `yaml.load`, Jinja's `from_string`, `urlopen`, requests and httpx. It wraps
  `os.system`, `pickle.loads`, `marshal.loads` and sqlite3's `execute`
  methods while the tests run, because tracing cannot see the arguments of
  C functions.

The export keeps only calls that cross a component boundary. It cuts
sequences at 400 messages and 12 levels, and merges repeated calls into a
loop.

On Python 3.12 and later the tracer uses `sys.monitoring`. It turns off
events for code outside the project, so library code runs at full speed.
archplan's own tests took about 1.6 times as long with tracing. Older
versions use `sys.setprofile`, which sees every call.

Limits:

- Django's `--parallel` mode and pytest-xdist workers started with `spawn` do
  not load the tracer. Run those tests in one process.
- A request a test sends to a server in another process is not traced.
- Before Python 3.11, the tracer finds a method's class from `self` or `cls`.
  A static method gets its bare name.

### Excluding paths

To leave folders or files out of the model, list glob patterns under
`exclude` in `.archplan/config.json`:

```json
"exclude": ["prototype/**", "research/", "**/fixtures"]
```

Patterns are relative to the project root, the folder that holds
`.archplan` (normally the repository root). `**` matches any number of
folders; `*` and `?` match within one name. A pattern that matches a folder
excludes everything in it, so `prototype`, `prototype/` and `prototype/**`
do the same. Patterns are anchored at the root: use `**/fixtures` for a
folder name at any depth.

Excluded files give no components, types, dependencies, files, signatures,
literals or findings. The built-in Python, TypeScript and lite exporters skip
them while reading. For other exporters, `archplan export` removes them from
the model afterwards. Hotspots, the architecture profile, glossary candidates,
schema detection and `archplan init`'s exporter detection skip them too.
`archplan status` and `archplan exporters` list the active patterns. Changing
`exclude` does not need a new `archplan trust`: it only narrows what is read.

### Your own components and layers

An exporter groups files into components by its own rules, such as one
component per folder. To choose the grouping yourself, list components under
`components` in `.archplan/config.json`:

```json
"components": {
  "probe/core": {"match": ["packages/probe/src/core/**"], "name": "probe core", "layer": "framework"},
  "tools/symbols": {"match": ["tools/symbols/"]}
},
"layers": [
  {"name": "app", "components": ["web", "api/*"]},
  {"name": "framework"}
]
```

- `match` lists glob patterns, with the same rules as `exclude`. A file goes
  to the first component in the list whose pattern matches it. Files that
  match no pattern keep the exporter's component.
- `name`, `layer` and `doc` are optional.
- `archplan export` applies this after any exporter. It moves the files'
  types, signatures, literals and enums along, removes exporter components
  that lost all their files, and adds up the dependencies between the new
  components again, without edges from a component to itself. With a `files`
  section in the model, those weights count importing files, tests left out.
  Without one, archplan splits a dependency by the files in its evidence.
- `layers` lists layers from top to bottom. Each names its components by id
  or by a glob over ids. A component's `layer` puts it in that layer too.
  The layers go into the model and replace the inferred ones when
  `archplan profile infer` proposes a profile; a locked profile keeps its own.

### Subprojects

A repository can hold several projects, such as a server and a client in
different languages and the spec they share. List them under `subprojects`
in `.archplan/config.json`:

```json
"subprojects": {
  "spec":   {"kind": "spec", "match": ["spec/**"]},
  "server": {"name": "Go server", "kind": "server", "match": ["go/server/**"], "uses": ["domain"]},
  "domain": {"kind": "library", "match": ["go/domain/**"]},
  "web":    {"name": "Web client", "kind": "client", "match": ["ts/**"], "implements": "spec"}
}
```

- A component goes to the subproject whose `match` covers most of its
  files. An export entry with a `prefix` makes a subproject of that name
  for its components, so several exporters need no extra configuration.
- `kind` is `server`, `client`, `library`, `tool`, `spec` or `other`.
- `uses` lists the subprojects this one may import. Other imports between
  subprojects are findings (`boundaries.subproject_crossing`).
- A layer with `"subproject": "<id>"` only takes components of that
  subproject, so each subproject can have its own layers.
- The editor's Overview shows one box per subproject; double-click one, or
  pick it in the selector next to Focus, to see only that subproject.
  The agent tools `find`, `get_findings` and `get_hotspots` take a `scope`
  with the same effect. CI and the ratchet always cover the whole
  repository.

The design is in [docs/subprojects.md](docs/subprojects.md).

These exporters are entries in a registry,
[`src/archplan/contrib/exporters`](src/archplan/contrib/exporters).
`archplan exporters` shows which ones match and which are installed. Any
program can be an exporter: add an entry in `.archplan/exporters/`, or set
`export` in `.archplan/config.json`. The contract is in
[`exporter-plugins.md`](src/archplan/format/exporter-plugins.md), and
`archplan export-check` tests a model against it. A command from a project
entry still needs `archplan trust`.

A repository with a server and a browser app in different languages can
use several exporters: make `export` a list of commands that each write to
`{out}`. archplan merges their models, and joins the app's HTTP calls with
the server code they reach. See
[Several exporters](src/archplan/format/exporter-plugins.md#several-exporters).

## Security

- The editor listens on 127.0.0.1 only and has no login. It refuses writes from
  pages on other origins.
- The editor answers only requests addressed to localhost, so a web page
  cannot reach it through DNS rebinding.
- The `export` command in `.archplan/config.json` runs in a shell, and a cloned
  repository supplies it. The agent's `refresh_model` and the editor's "From
  code" button run it only after you approved that exact command on this
  machine. `archplan init` approves the command it writes only for the
  `python` and `lite` exporters, which read the code without running it. The
  TypeScript, Elixir and Go exporters run code from the repository (its
  `typescript` package, its `mix.exs`, the go toolchain), so `archplan init`
  leaves them unapproved and says so. Run `archplan trust` (or `archplan
  export`, which asks) in a terminal. There is no flag to skip the question,
  so an agent cannot approve a command. Approvals live in
  `~/.config/archplan/trusted.json`. When `export` is a list, one approval
  covers the whole list, and any change to it needs a new one.
- An approval also stores a sha256 hash of each repository file the command
  names as an argument, such as `tools/check.py` in `python3 tools/check.py
  {ctx}`. This holds for export commands and external detectors. When such a
  file changes, for example after a `git pull`, the command needs a new
  approval, and archplan names the changed file.
- archplan reads repository files as untrusted data. It reads only regular
  files inside the repository: a symlink, a device or a FIFO is skipped, and
  so is a file larger than its limit (about 2 MB for source files). Folder
  walks do not follow symlinked folders. The parsers avoid regular
  expressions that slow down on hostile input.
- `archplan schema --sqlite FILE` opens the database read-only, whatever the
  file name holds.
- Thread and plan text renders as Markdown without raw HTML; links only open
  http(s) and mailto addresses. The editor's libraries ship with the package.

## Development

```bash
python3 -m unittest discover -s tests
```

```bash
claude plugin validate .
```

```bash
claude --plugin-dir .
```

The editor is a single file, `src/archplan/static/index.html`. Add `?sample` to
its URL for the built-in example model.
