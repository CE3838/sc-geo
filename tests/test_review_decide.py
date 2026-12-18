"""Human review decisions (review/decide.py, data/review/decisions.json)."""

import copy
import json

import pytest

from extract import ingest, renormalize
from model.provenance import ExtractionMethod, StoredValue
from model.units import Lexicon
from review import decide
from tests.test_extract_ingest_tests import RECORD, RESULT, SID, env, v  # noqa: F401  (env is a fixture)

CATALOG = {SID: RECORD}


def paths(tmp_path):
    return dict(decisions_path=tmp_path / "data" / "review" / "decisions.json",
                review_dir=tmp_path / "data" / "review", out_dir=tmp_path / "data" / "extracted",
                text_dir=tmp_path / ".cache" / "text")


def opts(tmp_path, **kw):
    return {**paths(tmp_path), "catalog": CATALOG, "lexicon": Lexicon([]), **kw}


def read(tmp_path):
    out = json.loads((tmp_path / "data" / "extracted" / "ngmdb_78.json").read_text())
    queue = json.loads((tmp_path / "data" / "review" / "queue.json").read_text())["items"]
    return out, queue


def queued(queue, path, problem):
    return any(i["path"] == path and i["problem"] == problem for i in queue)


# The queue items the fixture result produces (see tests/test_extract_ingest_tests.py).
SPRING = dict(source_id=SID, problem="missing_units", path="water_tests[4].value", page=2, quote="chloride 8.1")
POINT = dict(source_id=SID, problem="missing_units", path="rock_tests[3].value", page=4, quote="Point load 0.8")
SLUG = dict(source_id=SID, problem="ocr_digit", path="water_tests[6].value", page=3, quote="K | to 6 feet per day")
GRANITE = dict(source_id=SID, problem="quote_not_found", path="rock_tests[3].rock_type", page=4, quote="granite core")


def decision(base, action, **kw):
    return {**base, "action": action, "note": kw.pop("note", "checked on the page"), **kw}


def stored_values(node):
    if isinstance(node, dict):
        if "value" in node and ("source_id" in node or "quote" in node):
            yield node
            return
        for x in node.values():
            yield from stored_values(x)
    elif isinstance(node, list):
        for x in node:
            yield from stored_values(x)


def assert_no_bare_values(out):
    for val in stored_values({k: out.get(k, []) for k in ingest.SECTIONS}):
        sv = StoredValue.from_dict(val)  # raises on missing provenance
        assert sv.source_id == SID and sv.page is not None and val.get("quote")
        if val.get("review") and val["extraction_method"] == "review":
            assert sv.extraction_method is ExtractionMethod.REVIEW


# --- the decisions file -------------------------------------------------------------------

def test_add_writes_the_file_with_ids_and_defaults(env, tmp_path):
    env()
    added = decide.add([decision(SPRING, "keep")], **paths(tmp_path))
    doc = json.loads(paths(tmp_path)["decisions_path"].read_text())
    assert set(doc) == {"about", "version", "items"} and doc["items"] == added
    d = added[0]
    assert d["id"].startswith("d-") and d["decided_by"] == "user" and d["decided_at"]
    assert d["value"] == 8.1 and d["inferred"] is False  # filled from the queue item


@pytest.mark.parametrize("bad,needle", [
    ({"action": "approve"}, "action"),
    ({"note": ""}, "note"),
    ({"action": "correct"}, "new_value"),
    ({"action": "set_units"}, "units"),
    ({"colour": "red"}, "unknown field"),
    ({"page": 0}, "page"),
])
def test_add_refuses_invalid_decisions(env, tmp_path, bad, needle):
    env()
    with pytest.raises(decide.DecideError, match=needle):
        decide.add([{**decision(SPRING, "keep"), **bad}], **paths(tmp_path))
    assert not paths(tmp_path)["decisions_path"].exists()


def test_add_refuses_a_decision_that_matches_nothing(env, tmp_path):
    env()
    with pytest.raises(decide.DecideError, match="matches no"):
        decide.add([decision({**SPRING, "quote": "chloride 9.9"}, "keep")], **paths(tmp_path))


def test_add_refuses_duplicates(env, tmp_path):
    env()
    decide.add([decision(SPRING, "keep")], **paths(tmp_path))
    with pytest.raises(decide.DecideError, match="already"):
        decide.add([decision(SPRING, "keep")], **paths(tmp_path))


def test_list_groups_pending_items_and_leaves_out_decided_ones(env, tmp_path):
    env()
    groups = decide.pending(**paths(tmp_path))
    keys = {(g["source_id"], g["problem"], g["field"]) for g in groups}
    assert (SID, "missing_units", "value") in keys and (SID, "quote_not_found", "rock_type") in keys
    n = sum(g["count"] for g in groups)
    decide.add([decision(SPRING, "keep")], **paths(tmp_path))
    assert sum(g["count"] for g in decide.pending(**paths(tmp_path))) == n - 1


# --- every action -------------------------------------------------------------------------

def test_keep(env, tmp_path):
    env()
    decide.add([decision(SPRING, "keep")], **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    val = out["water_tests"][4]["value"]
    assert val["value"] == 8.1 and val["extraction_method"] == "llm"
    assert val["review"][0]["action"] == "keep" and val["review"][0]["by"] == "user"
    assert not queued(queue, SPRING["path"], "missing_units")
    assert_no_bare_values(out)


def test_correct_keeps_the_old_value_in_history(env, tmp_path):
    env()
    decide.add([decision(SPRING, "correct", new_value=8.2, units="mg/L", note="table header gives mg/L")],
               **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    val = out["water_tests"][4]["value"]
    assert val["value"] == 8.2 and val["units"] == "mg/L" and val["extraction_method"] == "review"
    assert val["page"] == 2 and val["quote"] == "chloride 8.1" and val["source_id"] == SID
    assert val["normalized"]["number"] == 8.2  # derived fields recomputed
    assert val["review"][0]["old"]["value"] == 8.1
    last = out["history"][-1]
    assert last["decision"] == val["review"][0]["decision"] and last["replaced"][0]["value"]["value"] == 8.1
    assert not queued(queue, SPRING["path"], "missing_units")
    assert_no_bare_values(out)


def test_set_units(env, tmp_path):
    env()
    decide.add([decision(POINT, "set_units", units="MPa", inferred=True, note="column header on p. 4")],
               **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    val = out["rock_tests"][3]["value"]
    assert val["value"] == 0.8 and val["units"] == "MPa" and val["extraction_method"] == "review"
    assert val["inferred"] is True
    assert not queued(queue, POINT["path"], "missing_units")
    assert_no_bare_values(out)


def test_drop(env, tmp_path):
    env()
    _, before = read(tmp_path)
    decide.add([decision(SLUG, "drop", note="the digit cannot be read")], **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    assert "value" not in out["water_tests"][6]
    assert out["history"][-1]["replaced"][0]["value"]["value"] == "1 to 6 feet per day"
    assert not queued(queue, SLUG["path"], "ocr_digit")
    assert len(queue) == len(before) - 1
    assert out["summary"]["stored"] == sum(1 for _ in stored_values({k: out.get(k, []) for k in ingest.SECTIONS}))


def test_store_checks_the_quote_on_the_page(env, tmp_path):
    env()
    decide.add([decision(GRANITE, "store", new_value="limestone", new_quote="102.0-102.6 limestone",
                         extracted_path="rock_tests[3].rock_type", note="row R-1 gives limestone")],
               **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    val = out["rock_tests"][3]["rock_type"]
    assert val["value"] == "limestone" and val["page"] == 4 and val["quote"] == "102.0-102.6 limestone"
    assert val["extraction_method"] == "review" and val["quote_match"] == "exact" and 0 < val["confidence"] <= 1
    assert not queued(queue, GRANITE["path"], "quote_not_found")
    assert_no_bare_values(out)


def test_store_into_a_new_record(env, tmp_path):
    env()
    decide.add([decision(GRANITE, "store", new_value="limestone", new_quote="102.0-102.6 limestone",
                         extracted_path="rock_tests[+].rock_type", kind="core")], **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, _ = read(tmp_path)
    assert out["rock_tests"][-1]["kind"] == "core" and out["rock_tests"][-1]["rock_type"]["value"] == "limestone"


def test_store_refuses_a_quote_not_on_the_page(env, tmp_path):
    env()
    with pytest.raises(decide.DecideError, match="quote"):
        decide.add([decision(GRANITE, "store", new_value="granite", extracted_path="rock_tests[3].rock_type")],
                   **paths(tmp_path))


def test_store_without_page_text_needs_no_quote_check(env, tmp_path):
    env()
    d = decision(GRANITE, "store", new_value="limestone", new_quote="102.0-102.6 limestone",
                 extracted_path="rock_tests[3].rock_type")
    for f in (tmp_path / ".cache" / "text").iterdir():
        f.unlink()
    with pytest.raises(decide.DecideError, match="no-quote-check"):
        decide.add([d], **paths(tmp_path))
    decide.add([d], no_quote_check=True, **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, _ = read(tmp_path)
    assert out["rock_tests"][3]["rock_type"]["quote_match"] == "not_checked"


# --- matching -----------------------------------------------------------------------------

def _with_dropped_record():
    """A first rock-test record whose every quote is missing: it is not stored, so the stored indices shift."""
    res = copy.deepcopy(RESULT)
    res["rock_tests"].insert(0, {"kind": "core", "observation": v("CH-9", 4, "no such hole"),
                                 "test_type": v("RQD", 4, "no such test"), "value": v(50, 4, "no such value")})
    return res


def test_match_by_extracted_path(env, tmp_path):
    env(_with_dropped_record())
    _, queue = read(tmp_path)
    assert queued(queue, "rock_tests[4].value", "missing_units")
    point = {**POINT, "path": "rock_tests[4].value", "extracted_path": "rock_tests[3].value"}
    decide.add([decision(point, "set_units", units="MPa")], **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    assert out["rock_tests"][3]["value"]["units"] == "MPa"
    assert not queued(queue, "rock_tests[4].value", "missing_units")


def _with_twin_springs():
    res = copy.deepcopy(RESULT)
    twin = copy.deepcopy(res["water_tests"][4])
    twin["observation"] = v("DOR-SP2", 2, "Spring DOR-SP1 at Givhans")
    res["water_tests"].append(twin)
    return res


def test_ambiguous_matches_are_refused(env, tmp_path):
    env(_with_twin_springs())
    no_path = {k: val for k, val in SPRING.items() if k != "path"} | {"extracted_path": "water_tests[9].value"}
    with pytest.raises(decide.DecideError, match="ambiguous"):
        decide.add([decision(no_path, "keep")], **paths(tmp_path))
    # naming the queue path settles exactly one of the two
    decide.add([decision(SPRING, "keep")], **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out, queue = read(tmp_path)
    assert out["water_tests"][4]["value"].get("review") and not out["water_tests"][7]["value"].get("review")
    assert not queued(queue, "water_tests[4].value", "missing_units")
    assert queued(queue, "water_tests[7].value", "missing_units")


# --- apply ---------------------------------------------------------------------------------

ALL = [decision(SPRING, "correct", new_value=8.2, units="mg/L"),
       decision(POINT, "set_units", units="MPa"),
       decision(SLUG, "drop"),
       decision(GRANITE, "store", new_value="limestone", new_quote="102.0-102.6 limestone",
                extracted_path="rock_tests[3].rock_type")]


def test_apply_is_a_dry_run_by_default(env, tmp_path):
    env()
    decide.add(ALL, **paths(tmp_path))
    out_file = tmp_path / "data" / "extracted" / "ngmdb_78.json"
    q_file = tmp_path / "data" / "review" / "queue.json"
    before = out_file.read_text(), q_file.read_text()
    report = decide.apply(**opts(tmp_path))
    assert report["applied"] == 4 and report["write"] is False
    assert (out_file.read_text(), q_file.read_text()) == before


def test_apply_is_idempotent(env, tmp_path):
    env()
    decide.add(ALL, **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    out_file = tmp_path / "data" / "extracted" / "ngmdb_78.json"
    q_file = tmp_path / "data" / "review" / "queue.json"
    first = out_file.read_text(), q_file.read_text()
    report = decide.apply(write=True, **opts(tmp_path))
    assert report["applied"] == 0 and report["already"] == 4
    assert (out_file.read_text(), q_file.read_text()) == first


def test_decisions_survive_reingest_and_renormalize(env, tmp_path):
    env()
    decide.add(ALL, **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    summary, out, queue = env()  # the same document read and ingested again
    assert summary["decisions"]["applied"] == 4
    for d in ALL:
        assert not queued(queue, d["path"], d["problem"])
    assert out["water_tests"][4]["value"]["value"] == 8.2
    assert out["rock_tests"][3]["value"]["units"] == "MPa"
    assert "value" not in out["water_tests"][6]
    assert out["rock_tests"][3]["rock_type"]["value"] == "limestone"
    assert_no_bare_values(out)
    again, changes = renormalize.renormalize_doc(out, Lexicon([]))
    assert again["water_tests"][4]["value"]["value"] == 8.2 and again["water_tests"][4]["value"]["units"] == "mg/L"
    assert not [c for c in changes if c["path"].startswith("water_tests[4].value")]


def test_cli_list_add_apply(env, tmp_path, capsys):
    env()
    p = paths(tmp_path)
    src = tmp_path / "batch.json"
    src.write_text(json.dumps({"items": [decision(SPRING, "keep")]}))
    common = ["--decisions", str(p["decisions_path"]), "--review-dir", str(p["review_dir"]),
              "--out-dir", str(p["out_dir"]), "--text-dir", str(p["text_dir"])]
    assert decide.main(["list", *common]) == 0
    assert "missing_units" in capsys.readouterr().out
    assert decide.main(["add", str(src), *common]) == 0
    capsys.readouterr()
    assert decide.main(["apply", *common]) == 0
    assert json.loads(capsys.readouterr().out)["write"] is False


# --- compact water-test table cells: keep and drop -------------------------------------------

def test_compact_cells_keep_and_drop(env, tmp_path):
    from tests.test_extract_compact import result_with_table
    res = result_with_table()
    del res["water_test_tables"][0]["units"]  # the cells now lack units
    env(res)
    _, queue = read(tmp_path)
    row = "DOR-120   12.5      <0.5       ND"
    assert queued(queue, "water_test_tables[0].rows[0].cells[1]", "missing_units")
    cell = dict(source_id=SID, problem="missing_units", page=2, quote=row)
    batch = [decision({**cell, "path": "water_test_tables[0].rows[0].cells[1]"}, "keep"),
             decision({**cell, "path": "water_test_tables[0].rows[0].cells[2]"}, "drop")]
    with pytest.raises(decide.DecideError, match="keep or drop"):
        decide.add([decision({**cell, "path": "water_test_tables[0].rows[0].cells[1]"}, "set_units", units="mg/L")],
                   **paths(tmp_path))
    decide.add(batch, **paths(tmp_path))
    decide.apply(write=True, **opts(tmp_path))
    for _ in range(2):  # applied, then re-ingested
        out, queue = read(tmp_path)
        t = out["water_test_tables"][0]
        assert t["rows"][0][5] == ["DOR-120", "12.5", None, "ND"]
        assert {r["action"] for r in t["review"]} == {"keep", "drop"}
        assert not any(i["path"].startswith("water_test_tables[0].rows[0].cells") and i["problem"] == "missing_units"
                       for i in queue)
        env(res)
