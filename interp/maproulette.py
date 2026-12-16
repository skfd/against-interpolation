"""Stage 3: upload tasks to MapRoulette challenges and keep them in step.

Two API versions, on purpose. MapRoulette removed API keys in autumn 2026; the
access tokens (mrt_...) that replaced them work only on v3, and v3 has one way to
write tasks: PUT the complete set. v3 cannot list tasks yet, so reads still use
v2, which is public and gets no credentials.

Mirrors the sibling bikeshare tool's src/MaprouletteApi.cs.
"""
import json
import os
import time

import requests


class MaprouletteError(RuntimeError):
    pass


# MapRoulette task status codes (fixed enum).
STATUS_CREATED = 0
STATUS_SKIPPED = 3
# The open statuses, and the only ones a refresh may change. Everything else
# (fixed, falsePositive, deleted, alreadyFixed, tooHard, closed) is a mapper's
# judgment or a prior refresh — never touch those.
REFRESHABLE_STATUSES = {STATUS_CREATED, STATUS_SKIPPED}

_TOKEN_VAR = "MAPROULETTE_API_KEY"
_HOW_TO_GET_A_TOKEN = (
    "Create an access token with the challenges:write scope in your "
    f"maproulette.org settings (it starts with mrt_) and put it in {_TOKEN_VAR}."
)


def _token() -> str:
    token = (os.environ.get(_TOKEN_VAR) or "").strip()
    if not token:
        raise MaprouletteError(
            f"{_TOKEN_VAR} environment variable is not set. {_HOW_TO_GET_A_TOKEN}"
        )
    if not token.startswith("mrt_"):
        raise MaprouletteError(
            f"{_TOKEN_VAR} holds an old MapRoulette API key, and MapRoulette no "
            f"longer accepts those. {_HOW_TO_GET_A_TOKEN}"
        )
    return token


def _v3(api_base: str) -> str:
    """The v3 base that goes with the configured v2 one."""
    return api_base.rsplit("/", 1)[0] + "/v3"


def _session(with_token: bool = False) -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "against-interpolation"})
    if with_token:
        s.headers["Authorization"] = f"Bearer {_token()}"
    return s


def _request_with_retry(method, *args, retries: int = 4, **kwargs):
    """Issue a request, retrying transient network timeouts with backoff.

    A lone timeout shouldn't abort a sync of dozens of challenges, and every
    request here is safe to repeat: an upload states the whole task set. Only the connection-level timeouts/errors are retried — an HTTP
    error response is returned to the caller to handle.
    """
    transient = (requests.exceptions.Timeout, requests.exceptions.ConnectionError)
    for attempt in range(1, retries + 1):
        try:
            return method(*args, **kwargs)
        except transient as e:
            if attempt == retries:
                raise
            wait = 2 ** attempt
            print(f"  transient network error ({type(e).__name__}); "
                  f"retry {attempt}/{retries - 1} in {wait}s...")
            time.sleep(wait)


def _get_json(url: str, what: str, **params):
    resp = _request_with_retry(_session().get, url, params=params, timeout=120)
    if not resp.ok:
        raise MaprouletteError(f"{what} failed ({resp.status_code}): {resp.text}")
    return resp.json()


def check_token(api_base: str) -> None:
    """Raise unless MapRoulette accepts the token.

    Reading a project proves nothing about it, because projects are public.
    """
    resp = _request_with_retry(
        _session(with_token=True).get, f"{_v3(api_base)}/me", timeout=60
    )
    if resp.status_code == 401:
        raise MaprouletteError(
            f"MapRoulette rejected the access token in {_TOKEN_VAR}: it is "
            f"wrong, revoked, expired, or went unused for 90 days. "
            f"{_HOW_TO_GET_A_TOKEN}"
        )
    if not resp.ok:
        raise MaprouletteError(
            f"Checking the access token failed ({resp.status_code}): {resp.text}"
        )


def validate_project(api_base: str, project_id: int) -> str:
    """Return the project name, or raise if there is no such project."""
    project = _get_json(
        f"{api_base}/project/{project_id}", f"Reading project {project_id}"
    )
    return project.get("name", f"project {project_id}")


def challenges_by_name(api_base: str, project_id: int) -> dict[str, int]:
    """{name: id} of the project's challenges."""
    listed = _get_json(
        f"{api_base}/project/{project_id}/challenges",
        f"Listing challenges of project {project_id}", limit=1000,
    )
    return {c["name"]: c["id"] for c in listed}


def create_challenge(
    api_base: str, name: str, description: str, instruction: str,
    changeset_comment: str,
) -> int:
    """Create an empty, unlisted challenge and return its id.

    It lands in the token owner's home project; v3 offers no other. Not retried:
    a timeout may hide a success, and a second try would make a twin.
    """
    resp = _session(with_token=True).post(
        f"{_v3(api_base)}/challenges", timeout=120,
        json={
            "name": name, "description": description, "instruction": instruction,
            "difficulty": "expert", "changeset_comment": changeset_comment,
        },
    )
    if not resp.ok:
        raise MaprouletteError(
            f"Creating challenge '{name}' failed ({resp.status_code}): {resp.text}"
        )
    return resp.json()["id"]


def make_public(api_base: str, challenge_id: int) -> None:
    resp = _request_with_retry(
        _session(with_token=True).patch, f"{_v3(api_base)}/challenges/{challenge_id}",
        json={"visibility": "public"}, timeout=120,
    )
    if not resp.ok:
        raise MaprouletteError(
            f"Making challenge {challenge_id} public failed "
            f"({resp.status_code}): {resp.text}"
        )


def get_tasks(api_base: str, challenge_id: int) -> list[dict]:
    """Return {id, name, status, feature} for every task in the challenge.

    Tasks created by our uploader are named after the feature's `@id`
    ("way/<osm id>"), so the name maps a task back to its OSM way.

    The result decides which tasks an upload keeps, and an upload closes
    whatever it leaves out, so a short read must never pass for the whole
    challenge: the number of tasks is checked against v3's own count.
    """
    out: dict[int, dict] = {}
    page, limit = 0, 1000
    while True:
        batch = _get_json(
            f"{api_base}/challenge/{challenge_id}/tasks",
            f"Listing tasks of challenge {challenge_id}", limit=limit, page=page,
        )
        for t in batch:
            out[t["id"]] = {
                "id": t["id"], "name": t["name"], "status": t["status"],
                "feature": to_feature(t.get("geometries"), t["name"]),
            }
        if len(batch) < limit:
            break
        page += 1
    counts = _get_json(
        f"{_v3(api_base)}/challenges/{challenge_id}",
        f"Reading challenge {challenge_id}",
    )["counts"]
    expected = counts["open"] + counts["resolved"] + counts["closed"]
    if len(out) != expected:
        raise MaprouletteError(
            f"Challenge {challenge_id} has {expected} tasks but {len(out)} were "
            f"listed. Nothing was uploaded, because an upload closes every task "
            f"it does not include."
        )
    return list(out.values())


def to_feature(collection: dict | None, key: str) -> dict | None:
    """The one feature of a FeatureCollection, as v3 expects it.

    v3 matches tasks by the feature's id. None unless the collection holds
    exactly one feature with a geometry.
    """
    features = (collection or {}).get("features") or []
    if len(features) != 1 or not features[0].get("geometry"):
        return None
    return {
        "type": "Feature",
        "id": key,
        "geometry": features[0]["geometry"],
        "properties": {**(features[0].get("properties") or {}), "@id": key},
    }


def upload_tasks(
    api_base: str, challenge_id: int, keep: list[dict], new: list[dict],
) -> tuple[dict, dict[str, str]]:
    """Make the challenge's open tasks exactly `keep` + `new` (Features).

    Returns (the server's summary, {refused new task: reason}).

    The server applies an upload whole or not at all, and one bad feature
    rejects it. A refused new task is dropped and the rest sent again. A refused
    task the challenge already has is a different matter: leaving it out would
    close it, so then nothing is uploaded and this raises.
    """
    kept = {f["id"] for f in keep}
    remaining = keep + new
    refused: dict[str, str] = {}
    while True:
        resp = _put_tasks(api_base, challenge_id, remaining)
        if resp.ok:
            return resp.json(), refused
        rejected = _rejected(resp, remaining) if resp.status_code == 422 else {}
        if not rejected:
            raise MaprouletteError(
                f"Uploading tasks to challenge {challenge_id} failed "
                f"({resp.status_code}): {resp.text}"
            )
        existing = {k: why for k, why in rejected.items() if k in kept}
        if existing:
            raise MaprouletteError(
                f"Challenge {challenge_id} was not updated: MapRoulette refuses "
                f"{len(existing)} task(s) it already has, and leaving them out "
                f"would close them: "
                + "; ".join(f"{k} {why}" for k, why in existing.items())
            )
        refused.update(rejected)
        remaining = [f for f in remaining if f["id"] not in rejected]


def _put_tasks(api_base: str, challenge_id: int, features: list[dict]):
    body = "\n".join(
        json.dumps(f, ensure_ascii=False, separators=(",", ":")) for f in features
    ).encode("utf-8")
    attempts = 4
    for attempt in range(1, attempts + 1):
        resp = _request_with_retry(
            _session(with_token=True).put,
            f"{_v3(api_base)}/challenges/{challenge_id}/tasks",
            data=body,
            headers={"Content-Type": "application/x-ndjson"},
            timeout=360,
        )
        if resp.status_code != 503 or attempt == attempts:
            return resp
        after = resp.headers.get("Retry-After", "")
        wait = int(after) if after.isdigit() else 10 * attempt
        print(f"  MapRoulette is busy; retry {attempt}/{attempts - 1} in {wait}s...")
        time.sleep(wait)


def _rejected(resp, sent: list[dict]) -> dict[str, str]:
    """{task key: reason} from a 422, or {} if an error names no single task."""
    try:
        errors = resp.json().get("errors") or []
    except ValueError:
        return {}
    out: dict[str, str] = {}
    for e in errors:
        line = e.get("line")
        if not isinstance(line, int) or not 1 <= line <= len(sent):
            return {}
        why = f"{e.get('pointer', '')} {e.get('message', 'refused')}".strip()
        out.setdefault(sent[line - 1]["id"], why)
    return out
