"""extract/elevations.py: a derived NAVD88 value next to every elevation with a usable datum."""

import copy

import pytest

from extract import elevations
from model import vdatum
from model.provenance import ExtractionMethod, StoredValue
from tests import geotiff_writer

FT = 0.3048
SHIFT_M = -0.3  # a uniform synthetic grid: NAVD88 = NGVD29 - 0.3 m


@pytest.fixture
def grid(tmp_path):
    p = tmp_path / "grid.tif"
    geotiff_writer.write(p, [[SHIFT_M] * 5 for _ in range(5)], -81.0, 34.0, 0.5, 0.5)
    return vdatum.read_geotiff(p)


CFG = {"msl_as_ngvd29_before": 1991, "fallback_ngvd29_to_navd88_ft": None, "approximate_factor": 0.9}


def s(value, page=2, units=None, **kw):
    e = {"value": value, "source_id": "ngmdb:9", "page": page, "extraction_method": "llm", "confidence": 0.85,
         "inferred": False, "locator": None, "quote": f"q {value}", "quote_match": "exact"}
    if units:
        e["units"] = units
    return {**e, **kw}


def loc(lat, lon, page=2):
    return s(f"{lat}, {lon}", page, derived_coordinates={"value": {"lat": lat, "lon": lon}})


def sections():
    return {
        "observations": [
            {"kind": "well", "elevation": s("42 ft"), "datum": s("NGVD 29", normalized="NGVD29", page=3),
             "location": loc(32.8, -79.9), "depth_reference": s("elevation"),
             "intervals": [{"top": s(-10, units="ft"), "bottom": s("-30 ft")}]},
            {"kind": "boring", "elevation": s("12 ft above NAVD 88")},                       # datum in the text
            {"kind": "boring", "elevation": s("15 ft"), "location": loc(32.8, -79.9),
             "intervals": [{"top": s("0 ft")}]},                                               # depths: untouched
        ],
        "surfaces": [
            {"surface": s("top of Cooper Marl"), "elevation": s(-62, units="ft"),
             "datum": s("NGVD 29", normalized="NGVD29"), "location": loc(32.75, -79.98)},
            {"elevation": s("-62 ft"), "datum": s("NGVD 29", normalized="NGVD29")},           # no location
            {"elevation": s("120 ft below sea level"), "location": loc(32.8, -79.9)},       # MSL in the text
            {"depth": s("35 ft"), "datum": s("land surface", normalized="land surface")},
        ],
        "groundwater": [
            {"head": s("minimum of –97 ft"), "datum": s("NGVD 29", normalized="NGVD29"), "location": loc(32.8, -79.9)},
            {"head": s("12 ft below land surface", normalized={"min_ft": 12.0, "max_ft": 12.0,
                                                               "relative_to": "land surface"})},
        ],
        "sections": [{
            "datum": s("sea level", normalized="MSL"),
            "start": {"location": loc(32.9, -80.2)}, "end": {"coordinates": loc(32.7, -79.9)},
            "units_along": [{"top_elevation": s("-40 ft"), "base_elevation": s("-110 ft")}],
        }],
    }


def test_ngvd29_values_get_a_navd88_value_with_provenance(grid):
    sec = sections()
    stats = elevations.attach_navd88(sec, 1985, grid, CFG)
    n = sec["surfaces"][0]["elevation"]["navd88"]
    sv = StoredValue.from_dict(n)
    assert sv.inferred and sv.extraction_method is ExtractionMethod.DATUM_CONVERSION
    assert sv.page == 2 and sv.source_id == "ngmdb:9"
    assert n["value"]["min_ft"] == pytest.approx(-62 + SHIFT_M / FT)
    assert n["from_datum"] == "NGVD29" and n["datum_from"] == "datum field" and n["datum_page"] == 2
    assert n["confidence"] == round(0.85 * 0.8, 3)
    assert sec["surfaces"][0]["elevation"]["value"] == -62  # the reading is unchanged
    assert stats["converted"] >= 5


def test_observation_elevation_and_elevation_intervals(grid):
    sec = sections()
    elevations.attach_navd88(sec, 1985, grid, CFG)
    obs = sec["observations"][0]
    assert obs["elevation"]["navd88"]["value"]["min_ft"] == pytest.approx(42 + SHIFT_M / FT)
    assert obs["elevation"]["navd88"]["datum_page"] == 3
    iv = obs["intervals"][0]
    assert iv["top"]["navd88"]["value"]["min_ft"] == pytest.approx(-10 + SHIFT_M / FT)
    assert iv["bottom"]["navd88"]["value"]["min_ft"] == pytest.approx(-30 + SHIFT_M / FT)
    assert sec["observations"][1]["elevation"]["navd88"]["value"]["min_ft"] == 12.0  # NAVD88 already
    assert sec["observations"][1]["elevation"]["navd88"]["datum_from"] == "value text"
    assert "navd88" not in sec["observations"][2]["intervals"][0]["top"]           # a depth, not an elevation
    # no datum stated: kept as printed, approximate, lower confidence
    e = sec["observations"][2]["elevation"]["navd88"]
    assert e["value"]["min_ft"] == 15.0 and e["approximate"] is True
    assert e["confidence"] == round(0.85 * 0.8 * 0.9, 3)


def test_skips_are_counted_with_reasons(grid):
    sec = sections()
    stats = elevations.attach_navd88(sec, 1985, grid, CFG)
    assert "navd88" not in sec["surfaces"][1]["elevation"]
    assert any("location" in r for r in stats["skipped"])
    assert "navd88" not in sec["surfaces"][3]["depth"]
    assert "navd88" not in sec["groundwater"][1]["head"]
    assert any("land surface" in r for r in stats["skipped"])


def test_msl_before_and_after_navd88(grid):
    sec = sections()
    elevations.attach_navd88(sec, 1985, grid, CFG)
    m = sec["surfaces"][2]["elevation"]["navd88"]
    assert m["value"]["min_ft"] == pytest.approx(-120 + SHIFT_M / FT) and m["approximate"] is True
    assert m["datum_from"] == "value text"
    sec2 = sections()
    elevations.attach_navd88(sec2, 2005, grid, CFG)
    assert "navd88" not in sec2["surfaces"][2]["elevation"]


def test_heads_keep_bounds_and_sections_use_their_ends(grid):
    sec = sections()
    elevations.attach_navd88(sec, 1985, grid, CFG)
    h = sec["groundwater"][0]["head"]["navd88"]
    assert h["value"]["min_ft"] == pytest.approx(-97 + SHIFT_M / FT) and h["value"]["max_ft"] is None
    u = sec["sections"][0]["units_along"][0]
    t = u["top_elevation"]["navd88"]
    assert t["value"]["min_ft"] == pytest.approx(-40 + SHIFT_M / FT)
    assert t["datum_from"] == "section datum" and t["location_from"] == "section ends (midpoint)"
    assert u["base_elevation"]["navd88"]["value"]["min_ft"] == pytest.approx(-110 + SHIFT_M / FT)


def test_without_grid_ngvd29_is_skipped_and_navd88_still_passes():
    sec = sections()
    stats = elevations.attach_navd88(sec, 1985, None, CFG)
    assert "navd88" not in sec["surfaces"][0]["elevation"]
    assert any("harvest.vertcon" in r for r in stats["skipped"])
    assert sec["observations"][1]["elevation"]["navd88"]["value"]["min_ft"] == 12.0


def test_idempotent_and_stale_values_removed(grid):
    sec = sections()
    elevations.attach_navd88(sec, 1985, grid, CFG)
    first = repr(sec)
    elevations.attach_navd88(sec, 1985, grid, CFG)
    assert repr(sec) == first
    elevations.attach_navd88(sec, 1985, None, CFG)
    assert "navd88" not in sec["surfaces"][0]["elevation"]


# --- a surface or head tied to a well by its `observation` label --------------------------------------------

def linked():
    return {
        "observations": [
            {"kind": "well", "label": s("W-7"), "location": loc(32.8, -79.9)},
            {"kind": "well", "label": s("W-9"), "location": loc(32.7, -80.0)},
            {"kind": "well", "label": s("w 9"), "location": loc(32.6, -80.1)},   # same label as W-9
            {"kind": "well", "label": s("W-11")},                                # no location
        ],
        "surfaces": [
            {"elevation": s(-120, units="ft"), "datum": s("sea level", normalized="MSL"), "observation": s("w7")},
            {"elevation": s(-80, units="ft"), "datum": s("NGVD 29", normalized="NGVD29"), "observation": s("W-8")},
            {"elevation": s(-90, units="ft"), "datum": s("NGVD 29", normalized="NGVD29"), "observation": s("W-9")},
            {"elevation": s(-95, units="ft"), "datum": s("NGVD 29", normalized="NGVD29"), "observation": s("W-11")},
            {"elevation": s(-60, units="ft"), "datum": s("NGVD 29", normalized="NGVD29"), "observation": s("W-7"),
             "location": loc(32.5, -80.5)},                                       # its own location wins
        ],
        "groundwater": [
            {"head": s("12 ft below sea level"), "observation": s("W-7")},
        ],
    }


def test_linked_observation_gives_the_location_flagged_inferred(grid):
    sec = linked()
    stats = elevations.attach_navd88(sec, 1978, grid, CFG)
    n = sec["surfaces"][0]["elevation"]["navd88"]
    assert n["from_datum"] == "NGVD29" and n["value"]["min_ft"] == pytest.approx(-120 + SHIFT_M / FT)
    assert n["inferred"] is True and n["approximate"] is True  # sea level read as NGVD29
    assert n["location_from"] == "observation W-7 (linked by label)"
    assert n["location_inferred"] is True
    assert any("W-7" in a and "inferred" in a for a in n["assumptions"])
    h = sec["groundwater"][0]["head"]["navd88"]
    assert h["value"]["min_ft"] == pytest.approx(-12 + SHIFT_M / FT) and h["location_from"].startswith("observation W-7")
    assert stats["location_from_observation"] == 2
    assert "location" not in sec["surfaces"][0]  # nothing is written into the reading itself


def test_own_location_wins_over_the_linked_observation(grid):
    sec = linked()
    elevations.attach_navd88(sec, 1978, grid, CFG)
    n = sec["surfaces"][4]["elevation"]["navd88"]
    assert n["location_from"] == "location" and "location_inferred" not in n


def test_unmatched_ambiguous_or_unlocated_link_gives_no_location(grid):
    sec = linked()
    stats = elevations.attach_navd88(sec, 1978, grid, CFG)
    for i in (1, 2, 3):  # no such label; two observations share the label; the observation has no location
        assert "navd88" not in sec["surfaces"][i]["elevation"]
    assert stats["skipped"]["NGVD29 value without a location; the shift varies by place"] == 3
    assert stats["skipped_links"] == {"no observation with this label": 1,
                                      "label shared by 2 observations; not guessed": 1,
                                      "linked observation has no location": 1}


def test_linked_location_is_idempotent(grid):
    sec = linked()
    elevations.attach_navd88(sec, 1978, grid, CFG)
    once = copy.deepcopy(sec)
    elevations.attach_navd88(sec, 1978, grid, CFG)
    assert sec == once


# --- a groundwater head is converted only when it is an elevation with a stated datum -----------------------

DEPTH = "depth, not an elevation"
NO_DATUM = "head with no datum stated; not converted"


def heads():
    here = loc(32.8, -79.9)
    return {"groundwater": [
        {"head": s("4.5", units="ft below land-surface datum"), "location": here},
        {"head": s("3.2", units="ft above land surface"), "location": here},
        {"head": s("7.9", units="ft below MP"), "location": here},
        {"head": s("6.1 ft below measuring point"), "location": here},
        {"head": s("depth to water 9 ft"), "location": here},
        {"head": s("11", units="ft below LSD"), "location": here},
        {"head": s("30 ft above sea level (NGVD of 1929)"), "location": here},
        {"head": s("25 ft above NAVD 88"), "location": here},
        {"head": s("18", units="ft above msl"), "location": here},
        {"head": s(-14, units="ft"), "datum": s("NGVD 29", normalized="NGVD29"), "location": here},
        {"head": s("22", units="ft"), "location": here},                                   # no datum stated
    ]}


def test_depth_readings_get_no_navd88(grid):
    sec = heads()
    stats = elevations.attach_navd88(sec, 1978, grid, CFG)
    for g in sec["groundwater"][:6]:
        assert "navd88" not in g["head"], g["head"]
    assert stats["skipped"][DEPTH] == 6


def test_heads_relative_to_a_datum_still_convert(grid):
    sec = heads()
    elevations.attach_navd88(sec, 1978, grid, CFG)
    g = sec["groundwater"]
    assert g[6]["head"]["navd88"]["value"]["min_ft"] == pytest.approx(30 + SHIFT_M / FT)
    assert g[7]["head"]["navd88"]["value"]["min_ft"] == 25.0
    assert g[8]["head"]["navd88"]["value"]["min_ft"] == pytest.approx(18 + SHIFT_M / FT)
    assert g[8]["head"]["navd88"]["datum_from"] == "units"
    assert g[9]["head"]["navd88"]["value"]["min_ft"] == pytest.approx(-14 + SHIFT_M / FT)


def test_head_with_no_datum_gets_no_zero_shift_value(grid):
    sec = heads()
    stats = elevations.attach_navd88(sec, 1978, grid, CFG)
    assert "navd88" not in sec["groundwater"][10]["head"]
    assert stats["skipped"][NO_DATUM] == 1
    assert not any(e["head"].get("navd88", {}).get("conversion") == "none (datum not stated)"
                   for e in sec["groundwater"])


def test_wrong_head_values_from_earlier_runs_are_removed(grid):
    sec = heads()
    stale = {"value": {"min_ft": 4.5, "max_ft": 4.5}, "conversion": "none (datum not stated)", "shift_ft": 0.0}
    for g in sec["groundwater"]:
        g["head"]["navd88"] = dict(stale)
    elevations.attach_navd88(sec, 1978, grid, CFG)
    assert [("navd88" in g["head"]) for g in sec["groundwater"]] == [False] * 6 + [True] * 4 + [False]
    once = copy.deepcopy(sec)
    elevations.attach_navd88(sec, 1978, grid, CFG)
    assert sec == once
