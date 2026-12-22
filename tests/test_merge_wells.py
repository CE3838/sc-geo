"""Known wells, borings, cores, test holes and springs for the map, and water and rock tests per site (merge/wells.py)."""

import copy
import json

import pytest

from merge import site_tests, wells
from tests.test_merge_site_tests import COORD, DOC, SID, sv

BBOX = [-80.4, 32.8, -79.9, 33.2]
CATALOG = {SID: {"id": SID, "bbox": BBOX, "citation": DOC["citation"], "title": DOC["title"], "year": 1998,
                 "publisher": "U.S. Geological Survey", "ngmdb_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_78.htm"},
           "ngmdb:79": {"id": "ngmdb:79"}}


def derived(lat, lon, page, **kw):
    return {**COORD, "value": {"lat": lat, "lon": lon}, "page": page, "format": "decimal", **kw}


def doc():
    d = copy.deepcopy(DOC)
    d["observations"] += [
        {"kind": "boring", "label": sv("B-7", 3, "Boring B-7"),
         "location": sv("33.05, -80.12 (NAD 83)", 3, "33.05, -80.12",
                        derived_coordinates=derived(33.05, -80.12, 3, datum="NAD83", approximate=False)),
         "total_depth": sv("61 ft", 3, "total depth 61 ft", normalized={"min_ft": 61.0, "max_ft": 61.0})},
        {"kind": "well", "label": sv("DOR-5", 3, "Well DOR-5"),
         "location": sv("33.1, -80.2", 3, "33.1, -80.2", derived_coordinates=derived(33.1, -80.2, 3))},
        {"kind": "auger_hole", "label": sv("AH-1", 3, "Auger hole AH-1"),
         "location": sv("near the river", 3, "near the river")},
        {"kind": "outcrop", "label": sv("OC-1", 3, "Outcrop OC-1"),
         "location": sv("33.0512, -80.1201 (NAD 83)", 3, "33.0512, -80.1201",
                        derived_coordinates=derived(33.0512, -80.1201, 3, datum="NAD83"))},
    ]
    d["observations"][0]["elevation"]["navd88"] = {
        "value": {"min_ft": 42.9, "max_ft": 42.9}, "source_id": SID, "page": 1, "extraction_method": "datum_conversion",
        "confidence": 0.6, "inferred": True, "locator": None, "conversion": "VERTCON"}
    d["water_test_tables"] = [{
        "compact": True, "source_id": SID, "extraction_method": "llm", "kind": "well",
        "source_table": sv("Table 9", 5, "Table 9"),
        "units": sv("milligrams per liter", 5, "milligrams per liter"),
        "columns": [{"field": "observation", "header": sv("Well", 5, "Well")},
                    {"field": "value", "parameter": sv("Sulfate", 5, "Sulfate",
                                                        normalized={"name": "sulfate", "category": "major_ion",
                                                                    "inferred": True})}],
        "row_fields": ["page", "quote", "quote_match", "text_method", "confidence", "cells"],
        "rows": [[5, "DOR-120  3.1", "exact", "pdf_text", 0.8, ["DOR-120", "3.1"]]],
    }]
    return d


@pytest.fixture
def extracted(tmp_path):
    d = tmp_path / "extracted"
    d.mkdir()
    (d / "ngmdb_78.json").write_text(json.dumps(doc()))
    return d


@pytest.fixture
def out(extracted):
    return wells.build(extracted, CATALOG)


def feats(out):
    return {f["properties"]["l"]: f for f in out["wells"]["features"]}


def test_every_well_kind_with_a_location_is_a_point(out):
    f = feats(out)
    assert set(f) == {"DOR-120", "B-7"}          # DOR-5: radius > 1 mile; AH-1, DOR-SP1, CH-2: no location
    assert "OC-1" not in f                       # outcrops are not wells
    assert out["wells"]["type"] == "FeatureCollection"
    b7 = f["B-7"]
    assert b7["geometry"] == {"type": "Point", "coordinates": [-80.12, 33.05]}
    p = b7["properties"]
    assert p["k"] == "boring" and p["s"] == SID and p["p"] == 3 and p["q"] == "33.05, -80.12"
    assert p["ci"] == 1 and p["r"] == pytest.approx(727, abs=10) and p["r"] <= wells.MAX_LOCATION_RADIUS_M
    assert p["td"] == {"v": "61 ft", "ft": 61.0, "p": 3, "q": "total depth 61 ft", "c": 0.8, "i": 0,
                       "m": "llm", "lc": None}
    assert p["wt"] == 0 and p["rt"] == 0


def test_well_with_tests_has_counts_elevation_and_navd88(out):
    p = feats(out)["DOR-120"]["properties"]
    assert p["id"] == f"{SID}#DOR120"
    assert p["wt"] == 3                           # two water_tests + one compact table cell
    assert p["el"]["ft"] == 42.0 and p["el"]["d"] == "NGVD29" and p["el"]["p"] == 1
    assert p["el"]["n88"] == {"ft": 42.9, "c": 0.6, "i": 1, "m": "datum_conversion", "cv": "VERTCON", "p": 1}
    assert p["r"] < 100                           # packed DMS to the second, datum not printed


def test_coordinates_are_rounded_and_keys_are_documented(out):
    for f in out["wells"]["features"]:
        for x in f["geometry"]["coordinates"]:
            assert round(x, 6) == x
    keys = out["wells"]["keys"]
    for f in out["wells"]["features"]:
        assert set(f["properties"]) <= set(keys)
    assert "without warranty" in out["wells"]["notes"]


def test_drop_counts_by_reason_and_kind(out):
    s = out["wells"]["counts"]
    assert s["kept"] == {"well": 1, "boring": 1}
    assert s["no_location"] == {"auger_hole": 1, "spring": 1, "core": 1}
    assert s["radius_over_limit"] == {"well": 1}


def test_water_tests_on_their_own_keyed_by_site(out):
    w = out["water"]
    assert w["format"] == "sc-geo water tests" and "without warranty" in w["notes"]
    site = w["sites"][f"{SID}#DOR120"]
    rows = [dict(zip(w["columns"], r)) for r in site["rows"]]
    assert len(rows) == 3
    ph = rows[0]
    assert ph["parameter"] == "pH" and ph["value"] == 5.4 and ph["units"] == "standard units"
    assert ph["page"] == 1 and ph["quote"] == "5.4" and ph["inferred"] == 0 and ph["top_ft"] == 15.0
    so4 = rows[2]
    assert so4["parameter"] == "Sulfate" and so4["units"] == "milligrams per liter"
    assert so4["locator"] == "water_test_tables[0] row 1 column 2" and so4["page"] == 5
    # sites dropped from the map are not in the map files
    assert set(w["sites"]) == {f"{SID}#DOR120"}
    assert out["rock"]["sites"] == {}             # CH-2 has no location
    assert SID in w["sources"] and "url" in w["sources"][SID]


def test_site_tests_export_includes_compact_tables(extracted):
    full = site_tests.build(extracted, catalog=CATALOG)
    well = next(s for s in full["sites"] if s["label"] == "DOR-120")
    assert len(well["water_tests"]) == 3


def test_cli_writes_four_files(extracted, tmp_path):
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps(list(CATALOG.values())))
    dest = tmp_path / "sites"
    assert wells.main(["--extracted", str(extracted), "--catalog", str(cat), "--out-dir", str(dest),
                       "--conflicts", str(tmp_path / "conflicts.json")]) == 0
    assert {p.name for p in dest.iterdir()} == {"wells.geojson", "water-tests.json", "rock-tests.json",
                                                "well-logs.json"}
    assert json.loads((dest / "wells.geojson").read_text())["counts"]["kept"]["well"] == 1


def test_real_extracted_data_builds():
    out = wells.build()
    assert all(f["properties"]["r"] is None or f["properties"]["r"] <= wells.MAX_LOCATION_RADIUS_M
               for f in out["wells"]["features"])


# --- logs for the section tool: intervals, unit tops, water levels (well-logs.json) ---------------------------

def logs_doc():
    d = doc()
    b7 = d["observations"][1]
    b7["depth_reference"] = sv("land surface", 3, "depths below land surface")
    b7["elevation"] = sv("20 ft", 3, "altitude 20 ft", units="ft", normalized={"min_ft": 20.0, "max_ft": 20.0})
    b7["datum"] = sv("NAVD 88", 3, "NAVD 88", normalized="NAVD88")
    b7["intervals"] = [
        {"top": sv("0 ft", 3, "0-12 sand", normalized={"min_ft": 0.0, "max_ft": 0.0}),
         "bottom": sv("12 ft", 3, "0-12 sand", normalized={"min_ft": 12.0, "max_ft": 12.0}),
         "unit": sv("Wando Formation", 3, "Wando Formation", inferred=True),
         "description": sv("sand, fine", 3, "0-12 sand")},
        {"top": sv("40 ft", 3, "screen 40-50", normalized={"min_ft": 40.0, "max_ft": 40.0}),
         "bottom": sv("50 ft", 3, "screen 40-50", normalized={"min_ft": 50.0, "max_ft": 50.0}),
         "description": sv("well screen", 3, "screen 40-50")},
        {"description": sv("clay, gray", 3, "gray clay")},      # no depths: not drawable, left out
    ]
    b7["water_level"] = sv("12.5 ft below land surface", 3, "water level 12.5 ft",
                           normalized={"min_ft": 12.5, "max_ft": 12.5})
    b7["water_level_date"] = sv("May 3, 1990", 3, "May 3, 1990", normalized="1990-05-03")
    well = d["observations"][0]
    well["water_level"] = sv("35.2 ft above sea level", 1, "35.2", normalized={"min_ft": 35.2, "max_ft": 35.2})
    d["observations"].append({"kind": "well", "label": sv("DOR-120", 2, "DOR-120 declined"),
                              "water_level": sv("declined 5 ft", 2, "declined 5 ft",
                                                normalized={"min_ft": 5.0, "max_ft": 5.0})})
    d["surfaces"] = [
        {"surface": sv("top of the Cooper Group", 3, "top of Cooper at 30 ft"),
         "unit": sv("Cooper Group", 3, "Cooper Group"),
         "boundary": sv("top", 3, "top of Cooper at 30 ft", inferred=True),
         "depth": sv(30, 3, "top of Cooper at 30 ft", units="ft", normalized={"min_ft": 30.0, "max_ft": 30.0}),
         "datum": sv("BLS", 3, "below land surface", normalized="land surface"),
         "observation": sv("B 7", 3, "boring B-7")},
        {"surface": sv("base of the Wando", 3, "Wando base -2 ft"),
         "unit": sv("Wando Formation", 3, "Wando"),
         "boundary": sv("base", 3, "Wando base"),
         "elevation": sv("-2", 3, "Wando base -2 ft", units="ft", normalized={"min_ft": -2.0, "max_ft": -2.0},
                         navd88={"value": {"min_ft": -2.0, "max_ft": -2.0}, "source_id": SID, "page": 3,
                                 "extraction_method": "datum_conversion", "confidence": 0.64, "inferred": True,
                                 "locator": None, "conversion": "none (already NAVD88)"}),
         "datum": sv("NAVD 88", 3, "NAVD 88", normalized="NAVD88"),
         "observation": sv("B-7", 3, "boring B-7")},
        {"surface": sv("top of the Cooper Group", 3, "regional top"),
         "unit": sv("Cooper Group", 3, "Cooper Group"),
         "elevation": sv("-40", 3, "regional -40", units="ft", normalized={"min_ft": -40.0, "max_ft": -40.0})},
    ]
    return d


@pytest.fixture
def logs(tmp_path):
    d = tmp_path / "extracted"
    d.mkdir()
    (d / "ngmdb_78.json").write_text(json.dumps(logs_doc()))
    return wells.build(d, CATALOG)["logs"]


def test_logs_are_keyed_by_placed_site_and_documented(logs):
    assert logs["format"] == "sc-geo well logs" and "without warranty" in logs["notes"]
    assert set(logs["sites"]) == {f"{SID}#B7", f"{SID}#DOR120"}
    for site in logs["sites"].values():
        assert set(site) <= {"l", "s", "iv", "tp", "wl"}
        for k in ("iv", "tp", "wl"):
            for item in site.get(k, []):
                assert set(item) <= set(logs["keys"][k + "_fields"])
    assert SID in logs["sources"]


def test_intervals_keep_depths_reference_and_citation(logs):
    iv = logs["sites"][f"{SID}#B7"]["iv"]
    assert len(iv) == 2                                   # the interval without depths is left out
    sand, screen = iv
    assert sand == {"t": 0.0, "b": 12.0, "ref": "land surface", "u": "Wando Formation", "ds": "sand, fine",
                    "p": 3, "q": "0-12 sand", "c": 0.8, "i": 1}
    assert screen["ds"] == "well screen" and screen["t"] == 40.0 and screen["i"] == 0 and "u" not in screen


def test_interval_without_a_depth_reference_is_read_as_depths_and_flagged(tmp_path):
    d = logs_doc()
    del d["observations"][1]["depth_reference"]
    (tmp_path / "ngmdb_78.json").write_text(json.dumps(d))
    iv = wells.build(tmp_path, CATALOG)["logs"]["sites"][f"{SID}#B7"]["iv"]
    assert iv[0]["ref"] == "land surface" and iv[0]["ri"] == 1 and "not printed" in iv[0]["rb"]


def test_unit_tops_of_the_site_only_with_their_navd88(logs):
    tp = logs["sites"][f"{SID}#B7"]["tp"]
    assert len(tp) == 2                                   # the regional surface names no site
    top, base = tp
    assert top["u"] == "Cooper Group" and top["bd"] == "top" and top["dp"] == 30.0 and top["ref"] == "land surface"
    assert top["i"] == 1 and "el" not in top and top["p"] == 3 and top["q"] == "top of Cooper at 30 ft"
    assert base["el"] == -2.0 and base["d"] == "NAVD88" and base["bd"] == "base"
    assert base["n88"] == {"ft": -2.0, "c": 0.64, "i": 1, "cv": "none (already NAVD88)"}


def test_water_levels_with_their_reference_inferred(logs):
    b7 = logs["sites"][f"{SID}#B7"]["wl"]
    assert b7 == [{"v": "12.5 ft below land surface", "ft": 12.5, "ref": "land surface",
                   "rb": "printed with the value", "dt": "May 3, 1990", "p": 3, "q": "water level 12.5 ft",
                   "c": 0.8, "i": 0, "ri": 1}]
    dor = {w["v"]: w for w in logs["sites"][f"{SID}#DOR120"]["wl"]}
    asl = dor["35.2 ft above sea level"]
    assert asl["ref"] == "elevation" and asl["ft"] == 35.2 and asl["d"] == "NGVD29" and asl["ri"] == 1
    # NGVD 29 like the land surface: the same NAVD 88 shift (42.0 -> 42.9), a derived, inferred value
    assert asl["n88"]["ft"] == pytest.approx(36.1) and asl["n88"]["i"] == 1
    assert "land-surface" in asl["n88"]["cv"]
    change = dor["declined 5 ft"]
    assert change["ref"] is None and "change" in change["rb"]   # a change in level, never drawn


def test_signed_water_level_below_land_surface():
    assert wells._water_level_ref("–1.2", None, None, "land surface")[:2] == ("land surface", -1.2)
    assert wells._water_level_ref("3.0 ft", None, None, None)[0] is None
    assert wells._water_level_ref("2.09 ft relative to NAVD 88", None, None, None)[0] == "elevation"
    assert wells._water_level_ref("1.56", "feet rel. navd 88", None, None)[0] == "elevation"


def test_unit_top_in_the_land_surface_datum_takes_its_navd88_shift(tmp_path):
    d = logs_doc()
    d["surfaces"].append({"surface": sv("top of the Santee", 1, "Santee -60"), "unit": sv("Santee Limestone", 1, "Santee"),
                          "boundary": sv("top", 1, "top"),
                          "elevation": sv("-60", 1, "Santee -60", units="ft", normalized={"min_ft": -60.0, "max_ft": -60.0}),
                          "datum": sv("NGVD 29", 1, "NGVD 29", normalized="NGVD29"),
                          "observation": sv("DOR-120", 1, "DOR-120")})
    (tmp_path / "ngmdb_78.json").write_text(json.dumps(d))
    tp = wells.build(tmp_path, CATALOG)["logs"]["sites"][f"{SID}#DOR120"]["tp"]
    assert tp[0]["el"] == -60.0 and tp[0]["d"] == "NGVD29"
    assert tp[0]["n88"]["ft"] == pytest.approx(-59.1) and tp[0]["n88"]["i"] == 1 and "land-surface" in tp[0]["n88"]["cv"]
