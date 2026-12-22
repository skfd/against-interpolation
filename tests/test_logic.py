"""Unit tests for the pure logic: parity ranges, coverage categorization,
point-to-line distance, task rendering. No network or DB."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from interp import geo  # noqa: E402
from interp import hoods  # noqa: E402
from interp.coverage import (  # noqa: E402
    _parity_sequence, coverage_for_way, with_street_alias)
from interp import refresh  # noqa: E402
from interp import tasks  # noqa: E402


def test_parity_sequence():
    assert _parity_sequence(637, 655, "odd") == list(range(637, 656, 2))
    assert _parity_sequence(10, 28, "even") == list(range(10, 29, 2))
    assert _parity_sequence(1, 5, "all") == [1, 2, 3, 4, 5]
    # missing/odd parity tag falls back to every integer
    assert _parity_sequence(1, 4, None) == [1, 2, 3, 4]
    # reversed endpoints are normalized
    assert _parity_sequence(655, 637, "odd") == list(range(637, 656, 2))
    # an even start requested as odd skips to the first odd
    assert _parity_sequence(10, 16, "odd") == [11, 13, 15]


def test_point_to_polyline():
    # 1 deg lon at the equator-ish ref; use a short E-W segment.
    line = [(43.65, -79.40), (43.65, -79.39)]
    # a point right on the segment
    assert geo.point_to_polyline_m(43.65, -79.395, line) < 1.0
    # a point ~111 m north of the line (0.001 deg lat)
    d = geo.point_to_polyline_m(43.651, -79.395, line)
    assert 100 < d < 125
    # single-point line degrades to point distance
    assert geo.point_to_polyline_m(43.65, -79.40, [(43.65, -79.40)]) < 1.0


def _way(lo, hi, parity, street, geom):
    return {"way_id": 1, "lo": lo, "hi": hi, "parity": parity,
            "street": street, "geometry": geom, "source": "test"}


def test_coverage_full_partial_uncovered_unknown():
    geom = [(43.650, -79.400), (43.650, -79.399)]
    # index keyed by normalized street name
    pts = {
        "MAIN ST": [
            {"num": 1, "lat": 43.650, "lon": -79.3995, "apid": 11, "full": "1 Main St"},
            {"num": 3, "lat": 43.650, "lon": -79.3994, "apid": 13, "full": "3 Main St"},
        ]
    }
    full = coverage_for_way(_way(1, 3, "odd", "Main St", geom), pts, 150)
    assert full["category"] == "full" and full["present_count"] == 2

    partial = coverage_for_way(_way(1, 5, "odd", "Main St", geom), pts, 150)
    assert partial["category"] == "partial"
    assert [it["num"] for it in partial["items"] if not it["present"]] == [5]

    uncovered = coverage_for_way(_way(1, 3, "odd", "Elsewhere Rd", geom), pts, 150)
    assert uncovered["category"] == "uncovered" and uncovered["present_count"] == 0

    unknown = coverage_for_way(_way(4, 4, "even", "Main St", geom), pts, 150)
    assert unknown["category"] == "unknown"


def test_street_alias_lets_a_line_match():
    geom = [(43.650, -79.400), (43.650, -79.399)]
    pts = {"TWELFTH ST": [
        {"num": 1, "lat": 43.650, "lon": -79.3995, "apid": 11, "full": "1 Twelfth St"}]}
    aliases = {"12th Street": "Twelfth Street"}
    way = _way(1, 3, "odd", "12th Street", geom)
    assert coverage_for_way(way, pts, 150)["category"] == "uncovered"
    aliased = with_street_alias(way, aliases)
    assert coverage_for_way(aliased, pts, 150)["category"] == "partial"
    assert way["street"] == "12th Street"  # the fetched record is left alone
    # other names, and a line with none, pass through
    for street in ("Main St", None):
        assert with_street_alias(_way(1, 3, "odd", street, geom), aliases)["street"] == street


def test_source_street_key_applies_the_imports_overrides():
    from interp.t2bridge import normalize_street, source_street_key
    # Toronto's override table: the City's spelling lands on OSM's name
    assert source_street_key("Sunnyslope Ave") == normalize_street("Sunny Slope")
    assert source_street_key("KATHLEEN AVE") == normalize_street("Kathleen Crescent")
    # a street with no override only loses its spelling differences
    assert source_street_key("Twelfth St") == normalize_street("Twelfth Street")


def test_coverage_respects_radius():
    geom = [(43.650, -79.400), (43.650, -79.399)]
    # point on the right street + number but ~330 m away (0.003 deg lat)
    pts = {"MAIN ST": [
        {"num": 1, "lat": 43.653, "lon": -79.3995, "apid": 11, "full": "1 Main St"},
    ]}
    far = coverage_for_way(_way(1, 1, "all", "Main St", geom), pts, 150)
    # lo==hi -> unknown regardless; use a 2-number range to exercise the radius
    rng = coverage_for_way(_way(1, 3, "odd", "Main St", geom), pts, 150)
    assert rng["present_count"] == 0  # the only candidate is out of radius


def test_task_rendering():
    geom = [(43.650, -79.400), (43.650, -79.399)]
    way = _way(1, 3, "odd", "Main St", geom)
    cov = coverage_for_way(way, {"MAIN ST": [
        {"num": 1, "lat": 43.650, "lon": -79.3995, "apid": 11, "full": "1 Main St"},
        {"num": 3, "lat": 43.650, "lon": -79.3994, "apid": 13, "full": "3 Main St"},
    ]}, 150)
    fc = tasks.build_feature_collection(way, cov)
    props = fc["features"][0]["properties"]
    assert props["osm_way"] == "way/1"
    assert props["coverage_category"] == "full"
    assert props["range"] == "1-3 (odd)"
    assert props["housenumbers"] == "1, 3"
    assert fc["features"][0]["geometry"]["type"] == "LineString"
    # GeoJSON coordinates are lon,lat
    assert fc["features"][0]["geometry"]["coordinates"][0] == [-79.400, 43.650]

    line = tasks.to_line(fc)
    assert line.startswith(chr(0x1e))
    assert "\n" not in line


def test_locate_point_in_polygon():
    # Unit square at (-79.40..-79.39, 43.65..43.66) with a hole in the middle.
    outer = [(-79.40, 43.65), (-79.39, 43.65), (-79.39, 43.66),
             (-79.40, 43.66), (-79.40, 43.65)]
    hole = [(-79.397, 43.653), (-79.393, 43.653), (-79.393, 43.657),
            (-79.397, 43.657), (-79.397, 43.653)]
    bbox = (-79.40, 43.65, -79.39, 43.66)
    polys = [("Testville", [outer, hole], bbox)]

    assert hoods.locate(43.651, -79.399, polys) == "Testville"  # inside
    assert hoods.locate(43.655, -79.395, polys) is None         # in the hole
    assert hoods.locate(43.70, -79.395, polys) is None          # outside bbox
    assert hoods.locate(43.651, -79.50, polys) is None          # outside lon


def test_midpoint():
    assert hoods.midpoint([[43.0, -79.0], [44.0, -80.0]]) == (43.5, -79.5)


def _task_line(way_id, hood):
    fc = tasks.build_feature_collection(
        {"way_id": way_id, "lo": 1, "hi": 3, "parity": "odd", "street": "Main St",
         "geometry": [(43.65, -79.40), (43.65, -79.399)], "source": "test"},
        {"category": "full", "items": [], "present_count": 0},
        neighbourhood=hood,
    )
    return tasks.to_line(fc)


def test_refresh_lines_by_hood():
    lines = [_task_line(1, "Alpha"), _task_line(2, "Alpha"), _task_line(3, "Beta"),
             _task_line(4, None)]
    grouped = refresh.lines_by_hood(lines)
    assert set(grouped) == {"Alpha", "Beta", "(unassigned)"}
    assert set(grouped["Alpha"]) == {1, 2}
    assert grouped["Beta"][3] == lines[2]


def test_refresh_plan():
    manifest = {"challenges": {
        "100": {"name": "X - Alpha", "neighbourhood": "Alpha", "way_ids": [1, 2, 3]},
        "200": {"name": "X - Beta", "neighbourhood": "Beta", "way_ids": [4]},
    }}
    # way 2 deleted from OSM; way 5 is new in Alpha; way 6 builds under the
    # orphan hood Gamma. Way 3 is still in OSM but absent from the build
    # (coverage shifted) -- must NOT be reported gone.
    live = {1, 3, 4, 5, 6}
    hood_lines = {
        "Alpha": {1: "l1", 5: "l5"},
        "Beta": {4: "l4"},
        "Gamma": {6: "l6"},
    }
    entries, orphans = refresh.plan(manifest, live, hood_lines)
    assert orphans == ["Gamma"]
    alpha, beta = entries
    assert alpha["challenge_id"] == 100
    assert alpha["gone"] == [2]
    assert alpha["new"] == [5]
    assert beta["gone"] == [] and beta["new"] == []


def test_refresh_plan_way_moved_hoods_not_reuploaded():
    # Way 1 was uploaded under Alpha; the build now assigns it to Beta.
    # It must not become a "new" task in Beta (it is claimed by Alpha).
    manifest = {"challenges": {
        "100": {"name": "X - Alpha", "neighbourhood": "Alpha", "way_ids": [1]},
        "200": {"name": "X - Beta", "neighbourhood": "Beta", "way_ids": [2]},
    }}
    entries, orphans = refresh.plan(
        manifest, {1, 2}, {"Beta": {1: "l1", 2: "l2"}}
    )
    alpha, beta = entries
    assert alpha["gone"] == [] and alpha["new"] == []
    assert beta["gone"] == [] and beta["new"] == []
    assert orphans == []


# --- second city (Guelph): retry, task kinds, neighbour hold, properties ---

class _Resp:
    def __init__(self, code, base=None):
        self.status_code = code
        self.headers = {}
        self.base = base

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self.base is None:
            raise ValueError("no JSON")
        return {"osm3s": {"timestamp_osm_base": self.base}, "elements": []}


def _stamp(days_ago):
    from datetime import datetime, timedelta, timezone
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


class _Session:
    def __init__(self, script):
        self.script = list(script)
        self.urls = []

    def post(self, url, **kw):
        self.urls.append(url)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return _Resp(*step) if isinstance(step, tuple) else _Resp(step)


def _retry_cfg(attempts=10):
    from interp.config import load
    cfg = load(None)
    cfg.overpass_url = "https://main/api"
    cfg.overpass_fallback_urls = ["https://mirror/api"]
    cfg.overpass_attempts = attempts
    return cfg


def test_post_tile_rotates_endpoints_and_rides_out_busy(monkeypatch):
    import requests
    from interp import osm
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    s = _Session([504, requests.exceptions.ConnectionError(), 500, 200])
    resp = osm._post_tile(s, _retry_cfg(), "q", {}, "tile 1/1")
    assert resp.status_code == 200
    assert s.urls == ["https://main/api", "https://mirror/api",
                      "https://main/api", "https://mirror/api"]


def test_post_tile_skips_a_stale_endpoint_without_waiting(monkeypatch):
    from interp import osm
    waits = []
    monkeypatch.setattr(osm.time, "sleep", waits.append)
    s = _Session([(200, _stamp(10)), (200, _stamp(0.5))])
    resp = osm._post_tile(s, _retry_cfg(), "q", {}, "tile 1/1")
    assert resp.status_code == 200
    assert s.urls == ["https://main/api", "https://mirror/api"]
    assert waits == [0]


def test_post_tile_takes_a_fresh_or_undated_reply(monkeypatch):
    from interp import osm
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    for step in [(200, _stamp(1)), 200]:
        s = _Session([step])
        assert osm._post_tile(s, _retry_cfg(), "q", {}, "tile 1/1").status_code == 200
        assert len(s.urls) == 1


def test_post_tile_refuses_only_stale_replies(monkeypatch):
    from interp import osm
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    s = _Session([(200, _stamp(10))] * 2)
    try:
        osm._post_tile(s, _retry_cfg(attempts=2), "q", {}, "tile 1/1")
    except RuntimeError as e:
        assert "days old" in str(e)
    else:
        raise AssertionError("stale data on the last try must not pass")


def test_post_tile_fails_fast_on_a_real_error(monkeypatch):
    from interp import osm
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    s = _Session([400])
    try:
        osm._post_tile(s, _retry_cfg(), "q", {}, "tile 1/1")
    except RuntimeError:
        pass
    else:
        raise AssertionError("a 400 must not be retried")
    assert len(s.urls) == 1


def test_post_tile_gives_up_after_attempts(monkeypatch):
    from interp import osm
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    s = _Session([504] * 3)
    try:
        osm._post_tile(s, _retry_cfg(attempts=3), "q", {}, "tile 1/1")
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected the last 504 to raise")
    assert len(s.urls) == 3


def test_task_kind_same_number_and_unmatched_street():
    from interp.cli import _task_kind
    from interp.t2bridge import normalize_street
    index = {normalize_street("Glenholm Drive"): [{"num": 20}]}
    two_ends = [{"num": 306}, {"num": 306}]
    assert _task_kind({"lo": 306, "hi": 306, "anchors": two_ends},
                      {"category": "unknown"}, index) == "same_number"
    # one numbered end: still unknown, a hand case
    assert _task_kind({"lo": 80, "hi": 80, "anchors": [{"num": 80}]},
                      {"category": "unknown"}, index) == "unknown"
    assert _task_kind({"street": "Glenholme Drive"},
                      {"category": "uncovered"}, index) == "unmatched_street"
    assert _task_kind({"street": "Glenholm Drive"},
                      {"category": "uncovered"}, index) == "uncovered"
    assert _task_kind({}, {"category": "full"}, index) == "full"


def test_neighbour_hits_range_parity_and_radius():
    from interp.coverage import neighbour_hits
    from interp.t2bridge import normalize_street
    way = {"lo": 706, "hi": 768, "parity": "even", "street": "Eramosa Road",
           "geometry": [(43.58, -80.24), (43.58, -80.23)]}
    near, far = (43.5803, -80.235), (43.59, -80.235)  # ~33 m, ~1.1 km
    pts = [{"num": 750, "lat": near[0], "lon": near[1]},   # hit
           {"num": 751, "lat": near[0], "lon": near[1]},   # wrong parity
           {"num": 800, "lat": near[0], "lon": near[1]},   # out of range
           {"num": 756, "lat": far[0], "lon": far[1]}]     # too far
    idx = {normalize_street("Eramosa Road"): pts}
    assert neighbour_hits(way, idx, 150) == [750]
    assert neighbour_hits({**way, "hi": 706}, idx, 150) == []  # N to N


def test_feature_collection_extra_properties_only_when_given():
    way = {"way_id": 7, "lo": 1, "hi": 9, "parity": "odd", "street": "A St",
           "geometry": [(43.0, -80.0), (43.0, -80.001)]}
    cov = {"category": "full", "items": [{"num": 1, "present": True}]}
    props = tasks.build_feature_collection(way, cov)["features"][0]["properties"]
    assert "guidance" not in props and "held" not in props
    props = tasks.build_feature_collection(
        way, cov, guidance="g", held="outside-city")["features"][0]["properties"]
    assert props["guidance"] == "g" and props["held"] == "outside-city"


def test_neighbour_index_finds_a_street_whose_type_is_only_in_full(tmp_path):
    import sqlite3
    from interp.coverage import neighbour_index
    from interp.t2bridge import normalize_street

    db = sqlite3.connect(tmp_path / "n.db")
    db.execute('CREATE TABLE addresses (number, street, "full", latitude, longitude, max_snapshot_id)')
    db.executemany("INSERT INTO addresses VALUES (?,?,?,43.4,-79.8,1)", [
        ("2262", "KIRKBURN", "2262 KIRKBURN DR."),
        ("7030", "COPENHAGEN", "7030 COPENHAGEN RD UNIT 39"),
        ("1556", "GAINER CRESCENT", "1556 GAINER CRESCENT"),
        ("13", "DAMASCUS", None),
    ])
    db.commit()
    db.close()
    index = neighbour_index(str(tmp_path / "n.db"))
    for street, number in [("Kirkburn Drive", 2262), ("Copenhagen Road", 7030),
                           ("Gainer Crescent", 1556), ("Damascus", 13)]:
        assert [p["num"] for p in index[normalize_street(street)]] == [number]
