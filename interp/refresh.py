"""Refresh planning: diff the committed manifest against a fresh OSM fetch and
the current build, one entry per live challenge. Pure logic — no network.

The rules (mapper statuses always win; only ever act on still-open tasks):
  * a way in the manifest but gone from the fresh OSM fetch -> its task should
    be closed (someone removed the way outside MapRoulette). Which statuses may
    be overwritten is the caller's concern (see maproulette.REFRESHABLE_STATUSES).
  * a way in the current build but in no manifest challenge -> a new task for
    its neighbourhood's challenge.
  * a way in both -> leave alone. Note "gone" means gone from the raw fetch,
    NOT from tasks.geojson: a way can drop out of the build (e.g. coverage
    shifted to uncovered) while still existing in OSM.

An upload replaces a challenge's whole task set: an open task it leaves out is
closed, a closed one it includes is reopened. So "leave alone" means sending the
open task again, and `challenge_changes` lists those too.
"""
import json

from .tasks import RS


def way_id(task_line: str) -> int:
    props = json.loads(task_line.lstrip(RS))["features"][0]["properties"]
    return int(props["osm_way"].split("/")[1])


def lines_by_hood(task_lines: list[str]) -> dict[str, dict[int, str]]:
    """Group tasks.geojson lines as {neighbourhood: {way_id: line}}."""
    out: dict[str, dict[int, str]] = {}
    for ln in task_lines:
        props = json.loads(ln.lstrip(RS))["features"][0]["properties"]
        hood = props.get("neighbourhood") or "(unassigned)"
        out.setdefault(hood, {})[way_id(ln)] = ln
    return out


def lines_for(
    hood_lines: dict[str, dict[int, str]], hood: str | None, covered: set,
) -> dict[int, str]:
    """The build's lines that belong to a challenge: its neighbourhood's, or for
    a city-wide challenge (no neighbourhood) all that no other challenge covers."""
    if hood is not None:
        return hood_lines.get(hood, {})
    return {w: ln for h, lines in hood_lines.items() if h not in covered
            for w, ln in lines.items()}


def plan(
    manifest: dict,
    live_way_ids: set[int],
    hood_lines: dict[str, dict[int, str]],
) -> tuple[list[dict], list[str]]:
    """Return (entries, orphan_hoods).

    entries: one dict per manifest challenge (sorted by neighbourhood) with
      challenge_id, name, neighbourhood, gone (way ids to close) and new
      (way ids to upload).
    orphan_hoods: neighbourhoods present in the build but with no challenge
      in the manifest (needs `create --by-neighbourhood --hoods ...`).
    """
    challenges = manifest["challenges"]
    # A way already tracked by ANY challenge is never "new" — guards against
    # double-uploading a way whose neighbourhood assignment shifted.
    claimed = {w for ch in challenges.values() for w in ch["way_ids"]}
    covered = {ch["neighbourhood"] for ch in challenges.values()}

    entries = []
    for cid, ch in challenges.items():
        hood = ch["neighbourhood"]
        manifest_ways = set(ch["way_ids"])
        entries.append({
            "challenge_id": int(cid),
            "name": ch["name"],
            "neighbourhood": hood,
            "gone": sorted(manifest_ways - live_way_ids),
            "new": sorted(
                w for w in lines_for(hood_lines, hood, covered) if w not in claimed
            ),
        })
    entries.sort(key=lambda e: e["neighbourhood"] or "")

    orphan_hoods = [] if None in covered else sorted(set(hood_lines) - covered)
    return entries, orphan_hoods


def challenge_changes(
    live_tasks: list[dict], gone: list[int], new: list[int], open_statuses: set[int],
) -> tuple[list[dict], list[dict], list[int]]:
    """Return (keep, close, create) for one challenge.

    keep: open tasks that stay open, close: open tasks whose way is gone, create:
    way ids without a task in any status. An open task that isn't named after a
    way is kept.
    """
    gone_names = {f"way/{w}" for w in gone}
    names = {t["name"].lower() for t in live_tasks}
    still_open = [t for t in live_tasks if t["status"] in open_statuses]
    keep = [t for t in still_open if t["name"] not in gone_names]
    close = [t for t in still_open if t["name"] in gone_names]
    create = [w for w in new if f"way/{w}" not in names]
    return keep, close, create
