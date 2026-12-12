# Design: sequence playback, scenario variants and concern stickers

Status: draft for review, 2026-12-12.

## Goal

Three additions to the editor, taken from an interactive chain-explorer
mockup:

1. **Playback.** Step through one sequence on the component map. The current
   call's caller and callee and the line between them stand out. The last
   few calls stay visible as a faint trail. The same step is highlighted in
   the Sequences view.
2. **Scenario variants.** Sequences that run the same entry point form one
   group. Each sequence gets a verdict: allowed, refused (and where), no
   guard, or guards off. A missing variant, such as "no traced refusal" for
   an entry point that needs auth, shows as a dashed placeholder.
3. **Concern stickers.** Small markers on each component box for the
   security concerns it holds: entry point, guard, sink, validator,
   interpreter, outside input source, gateway, table owner. Each kind has
   its own shape and colour, so the markers read without colour. A legend
   explains them. A component can carry several stickers.

## Data

### Server: `GET /api/scenarios`

New module `archplan/scenarios.py`, one function `scenarios(ctx)`. It reuses
the security helpers (`runs`, `hit`, `guards`, `decls`, `target`,
`participant`) so the editor and the detectors agree on what a guard or a
sink is.

```json
{
  "sequences": {
    "<sid>": {
      "entry": "<entry id>",
      "verdict": "allowed | refused | unguarded | off | plain",
      "refused": "<message id>",
      "marks": { "<message id>": ["guard:authz", "sink:write", "refused"] }
    }
  },
  "entries": {
    "<entry id>": { "name": "...", "component": "...", "auth": "required",
                    "sequences": ["<sid>"], "missing": ["refusal"] }
  },
  "concerns": {
    "<component id>": [ { "kind": "guard", "value": "authz",
                          "items": [ { "name": "require_owner", "file": "a.py", "line": 3 } ] } ]
  }
}
```

- `verdict` per sequence: `off` when `"guards": "off"`; `refused` when a
  message has a refusing `outcome`; `allowed` when a declared guard is hit;
  `unguarded` when guards are declared and none is hit; `plain` when the
  project declares no guards (then only the outcome says anything).
- `marks` key messages by id, not position, so they survive edits to the
  target's copy of the sequence. Only messages with a mark appear.
- `missing: ["refusal"]` when the entry point is declared `required` or
  `authz`, a run passes its guard, and no run shows a refusal. This is the
  rule of `security.untested_denial`, through `blast.entries` gaps.
- Concerns come from declarations (`function.guard`, `sink`, `validates`,
  `interprets`, `source`, `component.gateway`), entry point declarations and
  `routes` (entry), and `schema.maps` (table owner). A function's component
  is the one that owns its file (`component_of`).
- Computed from the as-is model under `arch_lock`, cached by model etag.
  Without declarations, `concerns` is empty and verdicts are `plain` or
  `refused`.

### Editor without a server

A model opened from a file has no API. The editor then groups sequences by
their `entry` and marks a sequence refused when a message has a refusing
`outcome`. It shows no stickers and no guard or sink marks.

## UI

### Player bar

A bar at the bottom of the canvas, above the zoom bar. It shows in the
Sequences view, and in the Components view when "Only what a sequence
touches" is set. Controls: first, previous, play/pause, next, a range
slider, speed (0.5, 1, 2 steps a second), and the current step:
`3/12 · web → acl · FromContext()` with its marks (`🛡 guard`, `▼ sink
write`, `✕ refused status:403`, `async via http`).

- Components view: caller gets a green border, callee a blue one; the line
  between them is thick and blue, or red when the call refused. The last
  four calls are drawn as a faint trail. Boxes that have taken part so far
  stay at full opacity; boxes that have not yet are faded. A self-call
  highlights only its box. An outside actor (`Caller`) has no box.
- Sequences view: the current row is highlighted and scrolled into view;
  later rows are faded.
- `[` and `]` step back and forward; `\` plays or pauses. Arrow keys and the
  space bar already move the canvas.
- Changing the sequence resets the step to 0. Leaving both views stops the
  timer.
- Highlights are cytoscape classes added after render; they do not change
  the model, the layout, the undo stack or the published target.

### Scenario picker

- The Sequences view's select groups sequences by entry point
  (`<optgroup>`), each option prefixed with a verdict glyph: `✓` allowed,
  `✕` refused, `⚠` no guard, `○` guards off, nothing for plain.
- The player bar shows the variants of the current entry point as chips,
  same glyphs and colours, plus a dashed `+ no traced refusal` chip when the
  entry point misses one. Clicking a chip switches the sequence. The dashed
  chip opens the `security.untested_denial` finding when there is one.
- The sequence filter in the Display menu uses the same grouping.

### Stickers

- Drawn as one SVG data URI per component box, used as the node's
  `background-image`, positioned in a strip along the bottom of the box. The
  box grows by the strip's height. The SVG holds only fixed shapes and
  colours chosen by kind; no model text goes into it.
- Shapes and colours (Okabe–Ito palette, dark outline so the shape reads in
  greyscale):

  | Kind | Shape | Colour |
  |---|---|---|
  | entry point | triangle pointing right | blue `#0072B2` |
  | guard | shield | bluish green `#009E73` |
  | sink | triangle pointing down | vermillion `#D55E00` |
  | validates | diamond | yellow `#F0E442` |
  | interprets | hexagon | reddish purple `#CC79A7` |
  | outside input | circle | sky blue `#56B4E9` |
  | gateway | square with a gap (door) | orange `#E69F00` |
  | owns tables | cylinder | grey `#999999` |

- The legend lists the kinds present in the view.
- The component's side panel lists its concerns with names and files.
- A Display menu toggle turns stickers off; the choice is kept in
  `localStorage`.

## Threat model

Assets: the repository's model and its threads; the user's browser session
on the local server.

| Threat | Where | Mitigation |
|---|---|---|
| Script injection through model text (component names, labels, entry ids, file names) from an untrusted repository | player bar, chips, select, side panel, sequence SVG | All model text goes through `esc()`. The sticker SVG holds no model text: shapes and colours come from a fixed table keyed by kind; unknown kinds are dropped. |
| Data URI injection | sticker `background-image` | The URI is built only from constants; the kind list is filtered server- and client-side against the fixed table. |
| Another site reads the analysis | `GET /api/scenarios` | Same `refuse()` check as every route: only loopback `Host`, so DNS rebinding fails. The route is read-only and no CORS headers are sent. |
| Secrets in traces shown on screen | step label | Labels hold no argument values by the format's rule; this feature shows only labels, outcomes and declared names that the Sequences view already shows. |
| Resource use on a large model | server computation; timer in the page | Computation is linear in messages × declarations, done once per model etag, under `arch_lock`. The page has one timer at a time, cleared when the view changes or the sequence ends. |
| Misleading security picture | verdicts, stickers | Verdicts reuse the detectors' rules, so the editor never says "allowed" where a detector says "unguarded". `plain` is shown with no glyph, so no guard data never looks like a pass. |

No new writes, no new files, no new dependencies.

## Out of scope

- Domain state per step (the mockup's decision panel). Traces carry no
  values.
- Concern filtering of steps (idea 3 of the discussion beyond stickers).
- Stickers in the Types view.

## Tests

- `tests/test_scenarios.py`: verdicts (allowed, refused, unguarded, off,
  plain), marks by message id, missing refusal, concerns from each
  declaration key, routes and schema maps, a model without declarations.
- Server route returns 200 with the shape above, and refuses a non-local
  Host.
- Browser check of the player, chips and stickers on a sample project.

## Review outcome

A design review against the code changed these points. They replace the
text above where the two differ.

- **Verdicts follow the detectors.** `scenarios.judge` is built from the
  detectors' own functions: `guards_off`, `turned_away`, `guarded` (an
  `authz` entry point needs an `authz` guard) and `shows_refusal` (only the
  entry point or a needed guard can refuse; a test title can say so). The
  verdicts are `off`, `failed` (title ends in "(failed)"), `turned away`,
  `exempt` (`auth=none`), `refused`, `allowed`, `unguarded` and `plain`.
- **Per request.** `runs()` splits a sequence into requests. The response
  lists `requests` per sequence: entry, verdict, first and last message
  index. A sequence appears under every entry point it runs.
- **Missing refusal** comes from these verdicts, not from `blast.entries`.
  Entries are keyed by declaration id, with each request's traced name.
- **No verdicts without a server.** The editor then groups by `entry` only.
- **Marks by index, checked against the as-is copy.** The response holds
  `model_etag`; the editor refetches when the model changes. A played message
  gets marks only when its id, `from`, `to` and `label` match the as-is
  message the marks belong to.
- **Highlights survive renders.** The player keeps its step in a variable
  and reapplies classes after every render. A step only toggles classes.
- **One sequence variable.** The player plays `curSeq`. Setting the
  sequence filter sets `curSeq`; picking a sequence while the filter is on
  moves the filter too. The step is clamped when the sequence shrinks.
- **Stickers are constant images.** One SVG per kind, drawn at 3× size,
  used through cytoscape's multiple background images. The box height is
  computed from leaks and stickers. Legend and side panel swatches sit
  under the same dark-theme filter as the canvas.
- **Keys** are `,` and `.` to step and `p` to play or pause.
- **Cut:** speed choices (one rate), the four-call trail, stickers for
  gateway and table owner.
- **Threat model additions:** new attributes use double quotes (`esc()`
  does not escape `'`); at most 2000 messages per sequence are judged; the
  analysis runs under `arch_lock`, because the security helpers keep
  module-level caches.
- **Measured cost.** 50 sequences of 2000 calls against 60 declared
  functions take about 12 s on a laptop, once per model version. Real
  exports cap a sequence at 400 calls, so this is far above normal. While it
  runs it holds `arch_lock`, so findings wait. This is a residual risk for
  extreme models, not a bound.
- **Model values are not trusted in the page.** The server drops line
  numbers that are not integers and cuts names and files to 200 and 300
  characters. The page shows a line number only when it is an integer,
  and ignores verdicts and sticker kinds it does not know.

