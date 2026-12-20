"""The layout of data/extracted files: one stored value per line, no indentation padding inside it.

The 5 MB cap in test_extract_data.py is for derived data; the old `indent=1` layout spent about a quarter of a
large file on whitespace. Readers only ever json.load these files, so the layout changes nothing they see."""

import json

from extract import ingest, renormalize
from model.provenance import StoredValue


def sv(value, page=1, **kw):
    return {"value": value, "source_id": "ngmdb:9", "page": page, "extraction_method": "llm", "confidence": 0.85,
            "inferred": False, "locator": None, "quote": f"quote of {value}", "quote_match": "exact",
            "text_method": "pdf_text", "verification": "agree", **kw}


def big_doc(n=300):
    nav = {"value": {"min_ft": -10.0, "max_ft": -10.0}, "source_id": "ngmdb:9", "page": 2,
           "extraction_method": "datum_conversion", "confidence": 0.6, "inferred": True, "locator": None,
           "assumptions": ["vertical datum not stated"]}
    return {
        "source_id": "ngmdb:9", "title": "T", "year": 1990, "schema_version": 1, "notes": "a\nb",
        "packets": ["packet-01"], "blocks_done": ["1"], "summary": {"stored": n * 3},
        "units": [{"name": sv("Wando Formation"), "age": sv("late Pleistocene", normalized={"younger_ma": 0.01})}],
        "surfaces": [{"unit": sv("Ocala Limestone", page=2), "boundary": sv("top", page=2),
                      "elevation": sv(-10 - i, page=2, units="ft", table=True, navd88=nav,
                                      normalized={"min_ft": -10.0 - i, "max_ft": -10.0 - i, "unit": "ft",
                                                  "approximate": False})} for i in range(n)],
        "water_test_tables": [{"compact": True, "source_id": "ngmdb:9", "extraction_method": "llm",
                               "columns": [{"field": "value", "parameter": sv("Chloride")}],
                               "row_fields": ["page", "quote", "quote_match", "text_method", "confidence", "cells"],
                               "rows": [[3, "W-1 12 mg/L and a long row quote " * 4, "exact", "pdf_text", 0.85, ["12"]]]}],
        "history": [{"at": "2026-11-01T00:00:00+00:00", "reason": "re-read", "packets": ["reread-01"], "pages": [2],
                     "replaced": [{"section": "surfaces", "record": {"elevation": sv(-3, page=2)}}]}],
    }


def _stored_values(node):
    if ingest._is_stored(node):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _stored_values(v)
    elif isinstance(node, list):
        for v in node:
            yield from _stored_values(v)


def test_layout_round_trips_and_ends_with_a_newline():
    doc = big_doc(5)
    text = ingest.dumps(doc)
    assert json.loads(text) == doc and text.endswith("}\n") and not text.endswith("\n\n")


def test_each_stored_value_is_one_whole_line_with_its_provenance():
    doc = big_doc(5)
    lines = ingest.dumps(doc).splitlines()
    values = list(_stored_values(doc))
    assert len(values) > 15
    for v in values:
        one = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        hits = [ln for ln in lines if one in ln]
        assert hits, v  # never split across lines
        StoredValue.from_dict(json.loads(hits[0].split(":", 1)[1].rstrip(",")))  # provenance complete on the line


def test_top_level_keys_and_records_start_their_own_lines():
    text = ingest.dumps(big_doc(5))
    for key in ("source_id", "units", "surfaces", "history", "water_test_tables"):
        assert f'\n "{key}":' in text
    assert '\n  {\n   "unit":{' in text  # a record opens, then one field per line
    assert '\n    [3,"W-1 12 mg/L' in text  # a compact table row stays on one line


def test_non_ascii_is_kept_as_text():
    text = ingest.dumps({"source_id": "x", "units": [{"name": sv("–97 ft")}]})
    assert "–97 ft" in text and "\\u2013" not in text


def test_layout_is_much_smaller_than_the_old_indented_one():
    doc = big_doc()
    new, old = len(ingest.dumps(doc).encode()), len(renormalize.dumps_legacy(doc).encode())
    assert new < 0.82 * old


def test_renormalize_writes_the_same_layout_as_ingest():
    doc = big_doc(3)
    assert renormalize.dumps(doc) == ingest.dumps(doc)


def test_reformat_rewrites_old_layout_files_without_changing_their_data(tmp_path, capsys):
    p, q = tmp_path / "ngmdb_9.json", tmp_path / "ngmdb_10.json"
    doc = big_doc(20)
    p.write_text(renormalize.dumps_legacy(doc))
    q.write_text(ingest.dumps(doc))
    before = p.stat().st_size
    assert renormalize.main([str(p), str(q), "--reformat", "--write"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert json.loads(p.read_text()) == doc and p.read_text() == ingest.dumps(doc)
    assert p.stat().st_size < before
    assert report["reformatted"] == ["ngmdb_9.json"]  # already in the layout: untouched


def test_reformat_dry_run_writes_nothing(tmp_path, capsys):
    p = tmp_path / "ngmdb_9.json"
    text = renormalize.dumps_legacy(big_doc(3))
    p.write_text(text)
    assert renormalize.main([str(p), "--reformat"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["reformatted"] == ["ngmdb_9.json"] and p.read_text() == text
