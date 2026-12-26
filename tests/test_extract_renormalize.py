"""extract/renormalize.py: recompute derived fields of committed extractions, never the readings."""

import copy
import json
from pathlib import Path

import pytest

from extract import ingest, renormalize
from model.units import Lexicon

ROOT = Path(__file__).resolve().parent.parent
DERIVED = ("normalized", "derived_coordinates", "navd88", "coordinates_not_derived")


def stored(value, page=3, **kw):
    return {"value": value, "source_id": "ngmdb:9", "page": page, "extraction_method": "llm", "confidence": 0.85,
            "inferred": False, "locator": None, "quote": f"quote of {value}", "quote_match": "exact",
            "text_method": "pdf_text", "verification": None, **kw}


DOC = {
    "source_id": "ngmdb:9", "title": "T", "year": 1985, "schema_version": 1, "updated_at": "2026-10-01T00:00:00+00:00",
    "summary": {"stored": 4}, "units": [], "structures": [], "references": [],
    "groundwater": [
        {"aquifer": stored("Floridan aquifer"),
         "head": stored("minimum of –97 ft", normalized={"min_ft": 97.0, "max_ft": None, "unit": "ft",
                                                         "approximate": False})},
        {"head": stored("about 2 feet below sea level",
                        normalized={"min_ft": 2.0, "max_ft": 2.0, "unit": "ft", "approximate": True})},
        {"head": stored("5 ft above NAVD 88")},
    ],
    "observations": [{"kind": "well", "location": stored("lat 324512, long 0795841", normalized={
        "lat": 32.7533, "lon": -79.9781, "format": "dms", "hemisphere_inferred": True})}],
}


def strip(node):
    if isinstance(node, dict):
        return {k: strip(v) for k, v in node.items() if k not in DERIVED}
    if isinstance(node, list):
        return [strip(v) for v in node]
    return node


def test_recomputes_normalized_and_reports_changes():
    before = copy.deepcopy(DOC)
    new, changes = renormalize.renormalize_doc(DOC, Lexicon([]))
    assert DOC == before  # the input is not modified
    heads = [g["head"]["normalized"] for g in new["groundwater"]]
    assert (heads[0]["min_ft"], heads[0]["max_ft"]) == (-97.0, None)
    assert (heads[1]["min_ft"], heads[1]["max_ft"]) == (-2.0, -2.0)
    got = {(c["path"], c["key"]) for c in changes}
    assert ("groundwater[0].head", "normalized") in got and ("groundwater[1].head", "normalized") in got
    assert ("observations[0].location", "derived_coordinates") in got
    # A head with no datum stated gets no NAVD88 value.
    assert "navd88" not in new["groundwater"][0]["head"]
    # "below sea level" (1985: NGVD29) needs a location and the grid: no NAVD88 value here.
    assert "navd88" not in new["groundwater"][1]["head"]
    assert ("groundwater[0].aquifer", "normalized") not in got
    # The old lenient parse of a location is dropped; derived_coordinates replaces it.
    assert ("observations[0].location", "normalized") in got
    assert "normalized" not in new["observations"][0]["location"]
    c = next(c for c in changes if c["path"] == "groundwater[1].head")
    assert c["old"]["min_ft"] == 2.0 and c["new"]["min_ft"] == -2.0 and c["value"] == "about 2 feet below sea level"


def test_never_changes_readings_quotes_pages_or_provenance():
    new, _ = renormalize.renormalize_doc(DOC, Lexicon([]))
    assert strip(new) == strip(DOC)
    assert new["groundwater"][2]["head"]["navd88"]["extraction_method"] == "datum_conversion"
    d = new["observations"][0]["location"]["derived_coordinates"]
    assert d["inferred"] is True and d["extraction_method"] == "inference" and d["page"] == 3


def test_idempotent():
    once, _ = renormalize.renormalize_doc(DOC, Lexicon([]))
    twice, changes = renormalize.renormalize_doc(once, Lexicon([]))
    assert changes == [] and twice == once


def test_cli_dry_run_writes_nothing_and_write_mode_writes(tmp_path, capsys):
    p = tmp_path / "ngmdb_9.json"
    text = renormalize.dumps(DOC)
    p.write_text(text)
    assert renormalize.main([str(p)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["files_changed"] == 1 and report["changes"] >= 3
    assert p.read_text() == text
    assert renormalize.main([str(p), "--write"]) == 0
    capsys.readouterr()
    out = json.loads(p.read_text())
    assert out["groundwater"][0]["head"]["normalized"]["min_ft"] == -97.0
    assert strip(out) == strip(DOC) and out["updated_at"] == DOC["updated_at"]
    assert renormalize.main([str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["changes"] == 0


def test_compact_table_column_parameters_are_renormalized():
    col = lambda name, norm=None: {"field": "value", "parameter": stored(name, **({"normalized": norm} if norm else {}))}
    doc = copy.deepcopy(DOC) | {"water_test_tables": [{"compact": True, "source_id": "ngmdb:9", "columns": [
        {"field": "observation", "header": stored("Well")},
        col("Vinyl chloride", {"name": "chloride", "category": "major_ion", "inferred": True}),
        col("Chloride", {"name": "chloride", "category": "major_ion", "inferred": True}),
        col("Chloroform"),
        col("VC", {"name": "chloride", "category": "major_ion", "inferred": True}),
    ], "row_fields": [], "rows": []}]}
    new, changes = renormalize.renormalize_doc(doc, Lexicon([]))
    cols = new["water_test_tables"][0]["columns"]
    assert cols[1]["parameter"]["normalized"]["name"] == "vinyl chloride"
    assert cols[2]["parameter"]["normalized"]["name"] == "chloride"
    assert cols[3]["parameter"]["normalized"] == {"name": "chloroform", "category": "organic", "inferred": True}
    assert "normalized" not in cols[4]["parameter"]  # an abbreviation is not guessed
    assert "normalized" not in cols[0]["header"]
    got = {(c["path"], c["key"]) for c in changes}
    assert {("water_test_tables[0].columns[1].parameter", "normalized"),
            ("water_test_tables[0].columns[3].parameter", "normalized"),
            ("water_test_tables[0].columns[4].parameter", "normalized")} <= got
    assert ("water_test_tables[0].columns[2].parameter", "normalized") not in got
    assert strip(new) == strip(doc)
    again, more = renormalize.renormalize_doc(new, Lexicon([]))
    assert more == [] and again == new


FILES = sorted((ROOT / "data" / "extracted").glob("*.json"))


@pytest.fixture(scope="module")
def lexicon():
    return ingest._lexicon()


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_committed_files_keep_their_readings_and_format(path, lexicon):
    text = path.read_text()
    doc = json.loads(text)
    # an unchanged file is written back byte for byte: in the current layout, or in the old indented one until
    # `python -m extract.renormalize --reformat --write` has been run over it
    assert text in (renormalize.dumps(doc), renormalize.dumps_legacy(doc))
    new, _ = renormalize.renormalize_doc(doc, lexicon)
    assert strip(new) == strip(doc)


def test_feet_and_inches_are_recomputed_as_one_length():
    wrong = lambda vals: {"min_ft": min(vals), "max_ft": max(vals), "values_ft": vals, "unit": "ft",
                          "approximate": False}
    doc = copy.deepcopy(DOC) | {"units": [
        {"name": stored("Wando Formation"), "thickness": stored("6 ft 6 in.", normalized=wrong([6.0, 0.5]))},
        {"name": stored("Penholoway Formation"), "thickness": stored("4 ft 0 in.", normalized=wrong([4.0, 0.0]))},
        {"name": stored("Ten Mile Hill beds"), "thickness": stored("2-3 ft", normalized={
            "min_ft": 2.0, "max_ft": 3.0, "unit": "ft", "approximate": False})},
    ]}
    new, changes = renormalize.renormalize_doc(doc, Lexicon([]))
    t = [u["thickness"]["normalized"] for u in new["units"]]
    assert t[0] == {"min_ft": 6.5, "max_ft": 6.5, "unit": "ft", "approximate": False}
    assert t[1] == {"min_ft": 4.0, "max_ft": 4.0, "unit": "ft", "approximate": False}
    assert t[2] == doc["units"][2]["thickness"]["normalized"]
    got = {c["path"] for c in changes if c["key"] == "normalized"}
    assert {"units[0].thickness", "units[1].thickness"} <= got and "units[2].thickness" not in got
    assert strip(new) == strip(doc)
    again, more = renormalize.renormalize_doc(new, Lexicon([]))
    assert more == [] and again == new


def test_linked_well_location_gives_navd88_and_stays_idempotent(tmp_path):
    from model import vdatum
    from tests import geotiff_writer
    g = tmp_path / "grid.tif"
    geotiff_writer.write(g, [[-0.3] * 5 for _ in range(5)], -81.0, 34.0, 0.5, 0.5)
    grid = vdatum.read_geotiff(g)
    doc = copy.deepcopy(DOC)
    doc["observations"][0]["label"] = stored("A-1")
    doc["surfaces"] = [{"elevation": stored(-300, units="ft"), "datum": stored("sea level"),
                        "observation": stored("A-1")}]
    once, changes = renormalize.renormalize_doc(doc, Lexicon([]), grid=grid)
    n = once["surfaces"][0]["elevation"]["navd88"]
    assert n["from_datum"] == "NGVD29" and n["location_from"] == "observation A-1 (linked by label)"
    assert ("surfaces[0].elevation", "navd88") in {(c["path"], c["key"]) for c in changes}
    twice, again = renormalize.renormalize_doc(once, Lexicon([]), grid=grid)
    assert again == [] and twice == once


def test_removes_navd88_from_depth_readings_and_stays_idempotent():
    doc = copy.deepcopy(DOC)
    wrong = {"value": {"min_ft": 8.0, "max_ft": 8.0}, "source_id": "ngmdb:9", "page": 3,
             "extraction_method": "datum_conversion", "confidence": 0.6, "inferred": True, "locator": None,
             "from_datum": None, "shift_ft": 0.0, "conversion": "none (datum not stated)", "approximate": True}
    doc["groundwater"] += [{"head": stored("8.0", units="ft below land-surface datum", navd88=dict(wrong))},
                           {"head": stored("3.1", units="ft below MP", navd88=dict(wrong))},
                           {"head": stored("12", units="ft", navd88=dict(wrong))}]
    once, changes = renormalize.renormalize_doc(doc, Lexicon([]))
    for g in once["groundwater"][3:]:
        assert "navd88" not in g["head"]
    removed = {c["path"] for c in changes if c["key"] == "navd88" and c["new"] is None}
    assert {"groundwater[3].head", "groundwater[4].head", "groundwater[5].head"} <= removed
    assert once["groundwater"][2]["head"]["navd88"]["value"]["min_ft"] == 5.0
    twice, again = renormalize.renormalize_doc(once, Lexicon([]))
    assert again == [] and twice == once
