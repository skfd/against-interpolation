"""The sync against a pretend MapRoulette. What matters most is what goes into an
upload: MapRoulette closes every open task that an upload leaves out."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from interp import cli, maproulette, osm, refresh, tasks  # noqa: E402
from interp.config import load  # noqa: E402

BASE = "https://mr.test/api/v2"


class _Reply:
    def __init__(self, code, body, headers=None):
        self.status_code = code
        self.ok = code < 400
        self.text = json.dumps(body)
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


class FakeServer:
    """Holds {challenge: {name: status}} and applies uploads by v3's rules."""

    def __init__(self):
        self.challenges = {}
        self.names = {}
        self.uploads = []
        self.writes_allowed = True
        self.refuse = set()
        self.broken = {}
        self.busy = 0
        self.hidden = 0
        self.token_works = True
        self.made = []
        self.public = []

    def session(self, with_token=False):
        if with_token:
            maproulette._token()  # raises as the real one does
        return _Session(self, with_token)

    def get(self, url, params, with_token):
        assert with_token == url.endswith("/v3/me"), "only /me and writes get the token"
        tail = url.removeprefix("https://mr.test/api/")
        if tail == "v3/me":
            return _Reply(200 if self.token_works else 401, {"id": 1})
        if tail.endswith("/challenges"):
            return _Reply(200, [{"name": n, "id": i} for n, i in self.names.items()])
        if tail.startswith("v2/project/"):
            return _Reply(200, {"name": "p"})
        cid = int(tail.split("/")[2])
        stored = self.challenges[cid]
        if tail.startswith("v2/"):
            return _Reply(200, [
                {"id": cid * 1000 + i, "name": name, "status": status,
                 "geometries": _collection(name, "stored")}
                for i, (name, status) in enumerate(stored.items())
            ][:len(stored) - self.hidden])
        count = lambda *st: sum(s in st for s in stored.values())  # noqa: E731
        return _Reply(200, {"counts": {
            "open": count(0, 3), "closed": count(4, 9), "resolved": count(1, 2, 5, 6)}})

    def post(self, url, body):
        assert self.writes_allowed, "a dry run must not write"
        assert url == "https://mr.test/api/v3/challenges"
        self.made.append(body)
        cid = 900 + len(self.made)
        self.challenges[cid] = {}
        return _Reply(201, {"id": cid})

    def patch(self, url, body):
        assert body == {"visibility": "public"}
        self.public.append(int(url.split("/")[-1]))
        return _Reply(200, {})

    def put(self, url, body):
        assert self.writes_allowed, "a dry run must not write"
        assert url.startswith("https://mr.test/api/v3/challenges/")
        cid = int(url.split("/")[-2])
        if self.busy:
            self.busy -= 1
            return _Reply(503, {}, {"Retry-After": "1"})
        if cid in self.broken:
            return _Reply(self.broken[cid], {"title": "broken"})
        sent = [json.loads(ln) for ln in body.decode().split("\n") if ln]
        errors = [{"line": i, "key": f["id"], "pointer": "/geometry", "message": "is invalid"}
                  for i, f in enumerate(sent, 1) if f["id"] in self.refuse]
        if errors:
            return _Reply(422, {"errors": errors})
        self.uploads.append((cid, sent))
        stored, keys = self.challenges[cid], [f["id"] for f in sent]
        created = [k for k in keys if k not in stored]
        reopened = [k for k in keys if stored.get(k) in (4, 9)]
        closed = [k for k, s in stored.items() if s in (0, 3) and k not in keys]
        stored.update({k: 0 for k in created + reopened} | {k: 9 for k in closed})
        return _Reply(200, {"created": len(created), "closed": len(closed),
                            "reopened": len(reopened), "open_tasks": len(keys)})


class _Session:
    def __init__(self, server, with_token):
        self.server, self.with_token = server, with_token

    def get(self, url, params=None, timeout=None):
        return self.server.get(url, params, self.with_token)

    def post(self, url, json=None, timeout=None):
        assert self.with_token
        return self.server.post(url, json)

    def patch(self, url, json=None, timeout=None):
        assert self.with_token
        return self.server.patch(url, json)

    def put(self, url, data=None, headers=None, timeout=None):
        assert self.with_token
        assert headers["Content-Type"] == "application/x-ndjson"
        return self.server.put(url, data)


def _collection(name, street):
    return {"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[-79.4, 43.65], [-79.39, 43.65]]},
        "properties": {"@id": name, "osm_way": name, "street": street, "neighbourhood": "Alpha"}}]}


def _line(way, hood="Alpha"):
    fc = _collection(f"way/{way}", "new")
    fc["features"][0]["properties"]["neighbourhood"] = hood
    return tasks.to_line(fc)


@pytest.fixture
def server(monkeypatch):
    s = FakeServer()
    monkeypatch.setattr(maproulette, "_session", s.session)
    monkeypatch.setattr(maproulette.time, "sleep", lambda _: None)
    monkeypatch.setenv("MAPROULETTE_API_KEY", "mrt_test")
    return s


@pytest.fixture
def city(tmp_path, monkeypatch):
    """Runs `refresh` or `create` over made-up data; returns the manifest after."""
    monkeypatch.setattr(osm, "fetched_at", lambda cfg: None)
    cfg = load("toronto")
    cfg.mr_api_base = BASE
    cfg.data_dir = tmp_path
    cfg.manifest_path = tmp_path / "manifest.json"

    class City:
        manifest = {"project_id": 1, "challenges": {}}

        def challenge(self, cid, hood, ways):
            self.manifest["challenges"][str(cid)] = {
                "name": f"X - {hood}", "neighbourhood": hood, "way_ids": ways,
                "task_count": len(ways)}

        def run(self, *argv, osm_ways=(), lines=()):
            monkeypatch.setattr(osm, "load_cached", lambda c: [{"way_id": w} for w in osm_ways])
            monkeypatch.setattr(cli, "load", lambda: cfg)
            (tmp_path / "tasks.geojson").write_text("\n".join(lines), encoding="utf-8")
            if self.manifest["challenges"]:
                cfg.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
            try:
                cli.main(list(argv))
            finally:
                if cfg.manifest_path.exists():
                    self.manifest = json.loads(cfg.manifest_path.read_text(encoding="utf-8"))

    City.manifest = {"project_id": 1, "challenges": {}}
    return City()


def test_upload_carries_every_task_that_should_stay_open(server, city):
    # way 2 is gone from OSM; way 3 is in OSM but left the build; way 4 was
    # skipped; 5 was fixed and 6 closed earlier; 7 is new.
    server.challenges[10] = {"way/1": 0, "way/2": 0, "way/3": 0, "way/4": 3,
                             "way/5": 1, "way/6": 9}
    city.challenge(10, "Alpha", [1, 2, 3, 4, 5, 6])
    city.run("refresh", osm_ways=[1, 3, 4, 7], lines=[_line(1), _line(7)])

    [(cid, sent)] = server.uploads
    assert [f["id"] for f in sent] == ["way/1", "way/3", "way/4", "way/7"]
    assert all(f["type"] == "Feature" for f in sent)
    assert sent[0]["properties"]["street"] == "stored"  # sent back as MR has it
    assert server.challenges[10] == {"way/1": 0, "way/2": 9, "way/3": 0, "way/4": 3,
                                     "way/5": 1, "way/6": 9, "way/7": 0}
    assert city.manifest["challenges"]["10"]["way_ids"] == [1, 2, 3, 4, 5, 6, 7]


def test_already_closed_ways_cause_no_upload(server, city):
    server.challenges[10] = {"way/1": 0, "way/2": 5}
    city.challenge(10, "Alpha", [1, 2])
    city.run("refresh", osm_ways=[1], lines=[_line(1)])
    assert server.uploads == []


def test_one_failed_challenge_does_not_stop_the_next(server, city):
    server.challenges = {10: {"way/1": 0}, 20: {"way/2": 0}}
    server.broken[10] = 403
    city.challenge(10, "Alpha", [1])
    city.challenge(20, "Beta", [2])
    with pytest.raises(SystemExit) as e:
        city.run("refresh", osm_ways=[99], lines=[])
    assert "X - Alpha" in str(e.value.code) and "403" in str(e.value.code)  # text -> exit 1
    assert server.challenges[20] == {"way/2": 9}
    assert "refreshed_at" not in city.manifest["challenges"]["10"]
    assert "refreshed_at" in city.manifest["challenges"]["20"]


def test_a_refused_new_task_is_dropped_reported_and_tried_again_next_time(server, city):
    server.challenges[10] = {"way/1": 0}
    server.refuse = {"way/8"}
    city.challenge(10, "Alpha", [1])
    with pytest.raises(SystemExit) as e:
        city.run("refresh", osm_ways=[1, 7, 8], lines=[_line(1), _line(7), _line(8)])
    assert "way/8" in str(e.value.code) and "is invalid" in str(e.value.code)
    assert server.challenges[10] == {"way/1": 0, "way/7": 0}
    assert city.manifest["challenges"]["10"]["way_ids"] == [1, 7]


def test_a_refused_existing_task_is_never_dropped(server, city):
    server.challenges[10] = {"way/1": 0}
    server.refuse = {"way/1"}
    city.challenge(10, "Alpha", [1])
    with pytest.raises(SystemExit, match="way/1"):
        city.run("refresh", osm_ways=[1, 7], lines=[_line(1), _line(7)])
    assert server.challenges[10] == {"way/1": 0}


def test_a_short_task_list_uploads_nothing(server, city):
    server.challenges[10] = {"way/1": 0, "way/2": 0}
    server.hidden = 1
    city.challenge(10, "Alpha", [1, 2])
    with pytest.raises(SystemExit, match="has 2 tasks but 1 were listed"):
        city.run("refresh", osm_ways=[1, 2, 7], lines=[_line(7)])
    assert server.uploads == []


def test_a_busy_server_is_asked_again(server, city):
    server.challenges[10] = {"way/1": 0}
    server.busy = 2
    city.challenge(10, "Alpha", [1])
    city.run("refresh", osm_ways=[99], lines=[])
    assert server.challenges[10] == {"way/1": 9}


def test_dry_run_needs_no_token_and_writes_nothing(server, city, monkeypatch, capsys):
    monkeypatch.delenv("MAPROULETTE_API_KEY")
    server.writes_allowed = False
    server.challenges[10] = {"way/1": 0, "way/2": 5}
    city.challenge(10, "Alpha", [1, 2])
    city.run("refresh", "--dry-run", osm_ways=[7], lines=[_line(7)])
    assert "would close 1 (way gone from OSM), create 1, 0 stay open" in capsys.readouterr().out
    assert city.manifest["challenges"]["10"]["way_ids"] == [1, 2]


def test_a_bad_token_fails_before_any_write(server, city, monkeypatch):
    server.challenges[10] = {"way/1": 0}
    city.challenge(10, "Alpha", [1])
    server.token_works = False
    with pytest.raises(maproulette.MaprouletteError, match="rejected the access token"):
        city.run("refresh", osm_ways=[99], lines=[])
    monkeypatch.setenv("MAPROULETTE_API_KEY", "2189|secret")
    with pytest.raises(maproulette.MaprouletteError, match="old MapRoulette API key") as e:
        city.run("refresh", osm_ways=[99], lines=[])
    assert "secret" not in str(e.value)
    assert server.uploads == []


def test_create_makes_only_the_challenges_that_are_missing(server, city):
    argv = ("create", "--project-id", "1", "--name", "X", "--by-neighbourhood")
    lines = [_line(1), _line(2, "Beta")]
    server.names = {"X - Alpha": 10}
    server.challenges = {10: {}}
    server.writes_allowed = False
    city.run(*argv, "--dry-run", lines=lines)

    server.writes_allowed = True
    city.run(*argv, lines=lines)
    assert [c["name"] for c in server.made] == ["X - Beta"]
    assert "{{street}}" in server.made[0]["instruction"]
    assert server.challenges == {10: {"way/1": 0}, 901: {"way/2": 0}}
    assert city.manifest["challenges"]["901"]["way_ids"] == [2]
    city.run("publish")
    assert server.public == [10, 901]


def test_a_failed_first_upload_is_resumed_without_a_second_challenge(server, city):
    argv = ("create", "--project-id", "1", "--name", "X")
    server.broken[901] = 500
    with pytest.raises(SystemExit, match="500"):
        city.run(*argv, lines=[_line(1), _line(2, "Beta")])
    assert city.manifest["challenges"]["901"]["way_ids"] == []

    server.broken.clear()
    city.run(*argv, lines=[_line(1), _line(2, "Beta")])
    assert len(server.made) == 1
    assert server.challenges == {901: {"way/1": 0, "way/2": 0}}
    assert city.manifest["challenges"]["901"]["way_ids"] == [1, 2]


def test_a_city_wide_challenge_gets_the_new_lines_of_every_neighbourhood(server, city, capsys):
    server.challenges[10] = {"way/1": 0}
    city.challenge(10, None, [1])
    city.run("refresh", osm_ways=[1, 2, 3], lines=[_line(1), _line(2), _line(3, "Beta")])
    assert server.challenges[10] == {"way/1": 0, "way/2": 0, "way/3": 0}
    assert city.manifest["challenges"]["10"]["way_ids"] == [1, 2, 3]
    assert "have no challenge" not in capsys.readouterr().out


def test_an_open_task_not_named_after_a_way_is_kept():
    live = [{"name": "odd", "status": 0}, {"name": "way/1", "status": 0}]
    keep, close, create = refresh.challenge_changes(live, [1], [1, 2], {0, 3})
    assert [t["name"] for t in keep] == ["odd"]
    assert [t["name"] for t in close] == ["way/1"]
    assert create == [2]


@pytest.mark.parametrize("name", ["oakville", "thunder-bay"])
def test_a_draft_city_cannot_go_live(server, name):
    server.writes_allowed = False
    with pytest.raises(SystemExit, match="No project id"):
        cli.main(["--city", name, "create"])
    with pytest.raises(SystemExit, match="is a draft"):
        cli.main(["--city", name, "create", "--project-id", "1"])
