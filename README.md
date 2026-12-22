# against-interpolation

Generates MapRoulette tasks to retire redundant `addr:interpolation` lines in
Toronto. This is the cleanup phase that the sibling
[`toronto-2-address-import`](https://github.com/toronto-maps/toronto-2-address-import)
project deferred as out of scope: now that the City's per-address points are in
OSM, the old StatCan/CanVec interpolation lines that span the same blocks can be
removed.

One MapRoulette task is created **per interpolation line**. Each task shows the
house numbers the City actually has for the block (the ground truth — the
interpolation's in-between numbers are only estimates and many never existed)
and walks a mapper through two steps:

1. **Verify the addresses** — every City house number present as an individual
   node, or as an address on a building when that building has only the one
   address. The [Toronto Address Layer](https://toronto-maps.github.io/toronto-addresses-layer/)
   helps spot misaligned or missing ones.
2. **Remove the interpolation line** — delete the endpoint nodes (the editor
   takes the way with them); keep an endpoint that is part of a building or
   carries other tags.

Each line is assigned to one of the City's 158 neighbourhoods by
point-in-polygon on its midpoint (boundaries auto-downloaded from Toronto Open
Data). Because the neighbourhood polygons union to exactly the city boundary,
this doubles as the Toronto crop: ways whose midpoint falls in no polygon (the
fetch bbox bleeds into Mississauga/Vaughan/Markham) go to `data/outside.geojson`
and get no task. Lines whose range can't be read (`unknown`) or with **zero**
matching City points (`uncovered`) are likewise held back in
`data/excluded.geojson` for manual review: a task with an empty house-number
list gives a mapper nothing to verify against.

## Cities

Toronto is the default and keeps the original layout (`config.toml`,
`data/`, `manifest.json`). Every other city is selected with `--city`, which
goes before the command, and has its own `config.<city>.toml`, `data/<city>/`
and `manifest.<city>.json`:

```bash
python run.py --city guelph fetch
python run.py --city guelph build
python run.py --city guelph create --dry-run
```

Guelph has one challenge for the whole city, Toronto one per neighbourhood.

**Guelph** (`config.guelph.toml`, `instructions/guelph.md`) differs from
Toronto in what it tasks. The City's 2026 gap-fill import put every City
address in OSM, so Guelph also tasks the lines Toronto holds back:
`uncovered` (no City address in range: the line can only produce numbers that
don't exist) and `same_number` (N to N interpolates nothing). Each task
carries a `guidance` property, which the instruction embeds as
`{{guidance}}`. Still held, in `excluded.geojson` with a `held` reason where
one applies:

- `unknown`: only one end is numbered. A hand case.
- `unmatched_street`: the City has no street spelt like the end nodes'
  (Glenholme for Glenholm Drive). The end nodes want fixing first.
- `outside-city`: any node outside the 23 Guelph Areas, where the City's
  roster doesn't speak.
- `neighbour-addresses`: Wellington County has points on the line's street,
  range and parity (Eramosa Road 706–768 holds 750 and 756, which only the
  line records).

**Cities being prepared.** `config.oakville.toml` and `config.thunder-bay.toml`
are drafts. `fetch`, `build` and `stats` work; `create` refuses while
`project_id` is 0 or the instructions still hold a TODO. A line may only be
deleted once the city's points are in OSM, so before going live:

1. The address import has finished, at least for the wards to be published.
2. The cleanup has its own forum post (Thunder Bay's import proposal promises
   one), linked in `instructions/<city>.md` in place of the TODO.
3. `project_id = 63965`, then `fetch --force`, `build` and `create --dry-run`.

Until then both task only lines with a City point to check against, as Toronto
does. Thunder Bay's proposal promises that in public. With
`--by-neighbourhood --hoods <ward>` a finished ward can go first.

The survey behind Guelph's rules is
`guelph-address-import/mechanical-edits/interpolation-multinode/`.

## How it relates to the sibling projects

- **Data** comes from the `address-importer-friend` engine (the `t2` package,
  forked out of
  [`toronto-2-address-import`](https://github.com/toronto-maps/toronto-2-address-import)),
  which `build` requires. We import `t2` read-only for the Toronto address DB
  (`source_db`) and the street-name normalizer (`conflate.normalize_street`).
  Set the engine's location in `config.toml` under `[t2] root` and the Toronto
  city checkout under `[t2] city_dir` (exported as `T2_CITY_DIR` before
  import) — the defaults work when all repos are cloned side by side. The city
  checkout's own `config.toml` supplies the SQLite path, so we don't duplicate
  it.
- **MapRoulette task shape** mirrors `bikeshare-toronto-maproulette`:
  record-separator-delimited GeoJSON (one `FeatureCollection` per line, each
  prefixed with a `U+001E` record separator), with the challenge instruction in
  `instructions/interpolation.md` and `{{property}}` mustache substitution per
  task.

## Setup

Python 3.11+.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e .            # installs `requests`
```

Then edit `config.toml`:

- `[t2] root` — path to the `address-importer-friend` engine checkout (the
  `t2` package), relative to this project or absolute. Defaults to a sibling
  checkout.
- `[t2] city_dir` — path to the
  [`toronto-2-address-import`](https://github.com/toronto-maps/toronto-2-address-import)
  city checkout. `build` reads its address DB, so clone it too. Defaults to a
  sibling checkout.
- `[maproulette] project_id` — the MapRoulette project the challenges belong in
  (required before `create`).

## Run

```bash
# 1. Enumerate addr:interpolation ways from OSM (tiled Overpass, cached).
#    Use a small --bbox to test; omit it for the whole city (~69k ways, slow).
python run.py fetch --bbox "43.645,-79.42,43.665,-79.39"

# 2. Compute per-line coverage from the City DB and write the task GeoJSON.
python run.py build
python run.py stats          # coverage breakdown of the last build

# 3. Create the challenges that don't exist yet, unlisted, and upload their
#    tasks. Needs MAPROULETTE_API_KEY set and a real project_id. Preview first:
python run.py create --dry-run
python run.py create --limit 20      # upload a small first batch
python run.py create                 # full upload
python run.py create --name "..."    # override the challenge name (test runs)
python run.py create --by-neighbourhood   # one challenge per neighbourhood
#    Then, on maproulette.org, use "Move challenge" to put each new one into the
#    project, check it, and make it public:
python run.py publish

# 4. Later: sync the live challenges with a fresh fetch+build. Closes tasks
#    whose ways are gone from OSM and uploads tasks for
#    newly eligible ways. Mapper-set statuses are never overwritten.
python run.py fetch --force && python run.py build
python run.py refresh --dry-run      # preview per challenge; needs no token
python run.py refresh                # apply it
```

MapRoulette removed API keys in autumn 2026. Create an **access token** in your
maproulette.org settings with the `challenges:write` scope (it starts with `mrt_`,
is shown once, and stops working after 90 days unused), then (PowerShell):

```powershell
$env:MAPROULETTE_API_KEY = "<your token>"
```

## Outputs (under `data/`, gitignored)

| File | Contents |
|---|---|
| `interpolation_ways.json` | raw enumerated ways (geometry + endpoint housenumbers/street) |
| `neighbourhoods.geojson` | City neighbourhood boundaries (auto-downloaded) |
| `tasks.geojson` | RS-delimited MapRoulette tasks (`full`/`partial`, Toronto only, tagged with neighbourhood) |
| `excluded.geojson` | `uncovered`/`unknown` Toronto ways held back from upload, for review |
| `outside.geojson` | ways whose midpoint falls outside the city boundary (no task) |
| `summary.json` | coverage + per-neighbourhood breakdown for the last `build` |

## Notes

- **Street names match as in the address import:** the City's name goes through the
  city checkout's `[streets.overrides]` and the engine's normalizer, OSM's through the
  normalizer alone. A new override there takes effect here at the next `build`.
- **Coverage matching** keys on that street name **and** a distance
  guard (`coverage.match_radius_m`, default 150 m) from the interpolation line,
  so the same street name in different GTA municipalities doesn't cross-match.
- **Street aliases:** where a line's end nodes spell a street differently from the
  City ("12th Street" for Twelfth Street), `[coverage.street_aliases]` maps it to
  the road's name. The list is kept by hand, one entry per confirmed street.
- The coverage category (`full`/`partial`) is kept as a hidden task property
  and in the `build` stats; it is **not** shown to mappers. An interpolation
  range enumerates estimates, not real addresses, so "missing" intermediate
  numbers are expected and not warned about.
- **Staleness:** the fetch cache is timestamped and `create`/`refresh` warn
  when it is more than a week old (refetch + rebuild before uploading). Every
  created challenge is recorded in the committed `manifest.json` (challenge id,
  neighbourhood, way ids, fetch time), which is what `refresh` diffs against.
- **Refresh rules:** a task is closed only when its way is
  gone from the raw OSM fetch — not merely absent from `tasks.geojson`, since
  a way can drop out of the build while still existing in OSM. Only tasks
  still in `created`/`skipped` status are ever touched; fixed, falsePositive
  and other mapper-set statuses always win. New tasks go to the
  existing neighbourhood challenge, and a closed task is never uploaded again.
- **Uploads replace a challenge's whole task set.** MapRoulette's v3 API has no
  "add" or "close": one PUT closes the open tasks it leaves out and reopens the
  closed ones it includes. So every upload carries the open tasks that should stay
  open, exactly as MapRoulette stores them, and if the current list cannot be read
  completely, nothing is uploaded.
- **Failures:** a new task MapRoulette refuses is dropped and reported; a challenge
  that fails is skipped. The rest goes on, and the command exits 1 at the end.
- `create`, `publish` and `refresh` are the outward-facing steps. The API puts every
  new challenge into your home project and cannot move it, so that one step is
  yours, on maproulette.org. `create` records a challenge before filling it, so
  after a failed upload run it again: it makes no second one.
