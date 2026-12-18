"""Record and apply human decisions on review-queue items (data/review/decisions.json).

    python -m review.decide list [--source ID] [--problem P] [--items]  # pending queue items, grouped
    python -m review.decide add DECISIONS.json [--no-quote-check]       # check and append decisions
    python -m review.decide apply [--write] [--source ID]               # dry run unless --write

A decision settles the queue items of one value (same source_id, problem, page, quote and value; the queue
`path` picks one when several values share them) and says what to do with the stored value in data/extracted
(found by section, field, page and quote; `extracted_path` picks one when the queue path, which counts the
reading result's records, no longer points at it):

- keep: accept the stored value as it is;
- correct: set `new_value` (and `units`, when given);
- set_units: add `units` to the stored value;
- drop: remove the stored value (it moves to the file's history);
- store: store a value that was not stored (`new_value`, `new_page`, `new_quote` default to the item's
  value, page and quote) at `extracted_path` ("rock_tests[3].rock_type", or "rock_tests[+].rock_type" for
  a new record of `kind`); its quote is checked against the cached page text as ingest does.

Changed and stored values stay StoredValues with extraction_method "review", the person's `inferred` flag
and the old value in their `review` notes and the file's `history`; derived fields are recomputed with
extract/renormalize.py. Decisions are applied again by every ingest of the same document, so re-reading it
neither brings a settled item back to the queue nor loses a correction. Applying is idempotent.
Compact water-test table cells take keep and drop only.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from extract import compact, ingest, renormalize, scope
from extract.packets import safe_id
from model.provenance import ExtractionMethod, StoredValue

DECISIONS = ingest.REVIEW_DIR / "decisions.json"
ACTIONS = ("keep", "correct", "set_units", "drop", "store")
FIELDS = {"id", "source_id", "problem", "path", "extracted_path", "page", "quote", "value", "action", "new_value",
          "units", "new_page", "new_quote", "kind", "confidence", "inferred", "note", "decided_by", "decided_at",
          "no_quote_check"}
ABOUT = "Human decisions on review-queue items (see review/README.md); applied by python -m review.decide apply."


class DecideError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(q) -> str:
    return ingest.normalize(q or "")


# --- files ------------------------------------------------------------------------------------

def load(path: Path = DECISIONS) -> dict:
    path = Path(path)
    doc = json.loads(path.read_text()) if path.exists() else {}
    return {"about": doc.get("about", ABOUT), "version": doc.get("version", 1), "items": doc.get("items", [])}


def _save(doc: dict, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


def _queue(review_dir: Path) -> list[dict]:
    q = Path(review_dir) / "queue.json"
    return json.loads(q.read_text()).get("items", []) if q.exists() else []


def _write_queue(review_dir: Path, items: list[dict]) -> None:
    q = Path(review_dir) / "queue.json"
    q.write_text(json.dumps({"about": "Extracted values that need a human look (see review/README.md).",
                             "count": len(items), "items": items}, indent=1, ensure_ascii=False) + "\n")


def _extracted(out_dir: Path, sid: str) -> dict | None:
    f = Path(out_dir) / f"{safe_id(sid)}.json"
    return json.loads(f.read_text()) if f.exists() else None


# --- paths --------------------------------------------------------------------------------------

def section_of(path: str) -> str:
    return path.split("[", 1)[0].split(".", 1)[0]


def field_of(path: str) -> str:
    """The field a value sits in: "observations[2].intervals[1].bottom" -> "bottom", "units[3].names[0]" -> "names"."""
    return re.findall(r"[A-Za-z_]+", path)[-1]


def _tokens(path: str) -> list:
    out = []
    for name, idx in re.findall(r"([A-Za-z_]+)|\[(\d+|\+)\]", path):
        out.append(name if name else (idx if idx == "+" else int(idx)))
    return out


def _entries(doc: dict):
    """(extracted path, section, field, entry) for every stored value in doc's sections."""
    for key in ingest.SECTIONS:
        for path, entry in renormalize._walk(doc.get(key, []), key):
            yield path, key, field_of(path), entry


def _ids(entry: dict) -> set[str]:
    return {r.get("decision") for r in entry.get("review") or []}


# --- matching -----------------------------------------------------------------------------------

def _queue_matches(d: dict, items: list[dict]) -> tuple[list[dict], str | None]:
    """The queue items d settles, or an error when they belong to more than one value."""
    found = [i for i in items if i.get("source_id") == d["source_id"] and i.get("problem") == d["problem"]
             and i.get("page") == d["page"] and _norm(i.get("quote")) == _norm(d["quote"])
             and ("value" not in d or i.get("value") == d["value"])]
    paths = {i["path"] for i in found}
    if len(paths) > 1:
        if d.get("path") in paths:
            found = [i for i in found if i["path"] == d["path"]]
        else:
            return [], f"ambiguous: {len(paths)} queue items share its page and quote ({sorted(paths)}); give `path`"
    return found, None


def _where(d: dict) -> tuple[str, str]:
    p = d.get("extracted_path") or d.get("path")
    return section_of(p), field_of(p.replace("[+]", "[0]"))


def _stored_matches(d: dict, doc: dict | None) -> tuple[list[tuple[str, dict]], str | None]:
    """[(extracted path, entry)] of the stored value d is about (at most one), or an error."""
    if doc is None:
        return [], None
    section, field = _where(d)
    found = [(p, e) for p, s, f, e in _entries(doc) if s == section and f == field and e.get("page") == d["page"]
             and _norm(e.get("quote")) == _norm(d["quote"])]
    mine = [(p, e) for p, e in found if d.get("id") in _ids(e)]
    if mine:
        return mine[:1], None
    if "value" in d:
        found = [(p, e) for p, e in found if e.get("value") == d["value"]]
    if len(found) > 1:
        for hint in (d.get("extracted_path"), d.get("path")):
            pick = [(p, e) for p, e in found if p == hint]
            if pick:
                return pick, None
        return [], (f"ambiguous: {len(found)} stored values share its field, page and quote "
                    f"({[p for p, _ in found]}); give `extracted_path`")
    return found, None


def _cell(d: dict, doc: dict | None) -> tuple[int, int, int] | None:
    """(table, row, column) of the compact-table cell d is about, or None."""
    if doc is None:
        return None
    m = re.search(r"cells\[(\d+)\]", d.get("extracted_path") or d.get("path") or "")
    if not m:
        return None
    j = int(m.group(1))
    for t_i, t in enumerate(doc.get(compact.SECTION) or []):
        for r, row in enumerate(t["rows"]):
            if row[0] == d["page"] and _norm(row[1]) == _norm(d["quote"]):
                if any(x.get("decision") == d.get("id") for x in t.get("review") or []):
                    return t_i, r, j
                if j < len(row[5]) and ("value" not in d or str(row[5][j]) == str(d["value"])):
                    return t_i, r, j
    return None


# --- checking -----------------------------------------------------------------------------------

def check(d: dict) -> list[str]:
    """Field errors of one decision (its matches are checked by add and apply)."""
    errs = [f"unknown field {k!r}" for k in d if k not in FIELDS]
    for k in ("source_id", "problem", "quote", "note"):
        if not isinstance(d.get(k), str) or not d[k].strip():
            errs.append(f"`{k}` is required (a non-empty string)")
    for k in ("page", "new_page"):
        if (k in d or k == "page") and (isinstance(d.get(k), bool) or not isinstance(d.get(k), int) or d[k] < 1):
            errs.append(f"`{k}` must be a page number")
    if d.get("action") not in ACTIONS:
        errs.append(f"`action` must be one of {', '.join(ACTIONS)}")
    if not d.get("path") and not d.get("extracted_path"):
        errs.append("give `path` (the queue item's) or `extracted_path`")
    if "inferred" in d and not isinstance(d["inferred"], bool):
        errs.append("`inferred` must be true or false")
    if "confidence" in d and (isinstance(d["confidence"], bool) or not isinstance(d["confidence"], (int, float))
                              or not 0 <= d["confidence"] <= 1):
        errs.append("`confidence` must be between 0 and 1")
    a = d.get("action")
    if a == "correct" and d.get("new_value") is None:
        errs.append("correct needs `new_value`")
    if a == "set_units" and not (isinstance(d.get("units"), str) and d["units"].strip()):
        errs.append("set_units needs `units`")
    if a == "store" and not d.get("extracted_path"):
        errs.append("store needs `extracted_path` (where to store it)")
    if "units" in d and a not in ("correct", "set_units", "store"):
        errs.append(f"`units` is not used by {a}")
    sec = section_of(d.get("extracted_path") or d.get("path") or "x")
    if sec == compact.SECTION and a not in ("keep", "drop"):
        errs.append("compact water-test table cells take keep or drop only")
    elif sec != compact.SECTION and sec not in ingest.SECTIONS and (d.get("path") or d.get("extracted_path")):
        errs.append(f"unknown section {sec!r}")
    return errs


def _decision_id(d: dict) -> str:
    key = json.dumps([d["source_id"], d["problem"], d["page"], _norm(d["quote"]), d.get("value"), d.get("path"),
                      d["action"]], ensure_ascii=False)
    return "d-" + hashlib.sha1(key.encode()).hexdigest()[:10]


def _quote_match(d: dict, text_dir: Path, no_quote_check: bool) -> tuple[str | None, str | None, str | None]:
    """(quote match, page text method, error) for the quote a store decision cites."""
    page, quote = d.get("new_page", d["page"]), d.get("new_quote", d["quote"])
    f = Path(text_dir) / f"{safe_id(d['source_id'])}.json"
    if not f.exists():
        if no_quote_check or d.get("no_quote_check"):
            return "not_checked", None, None
        return None, None, (f"no cached page text for {d['source_id']} to check the quote; run python -m "
                            f"extract.next_batch --id {d['source_id']}, or pass --no-quote-check")
    text = json.loads(f.read_text())
    rec_scope = scope.for_record(d["source_id"], text, scope.load())
    if rec_scope and page not in rec_scope["pages"]:
        return None, None, f"page {page} is outside the record's own pages (config/catalog_scope.json)"
    pg = next((p for p in text["pages"] if p["page"] == page), None)
    match = ingest.find_quote(quote, pg) if pg else None
    if match is None:
        return None, None, f"the quote {quote!r} is not on page {page}"
    return match, pg.get("method"), None


def add(new: list[dict], decisions_path: Path = DECISIONS, review_dir: Path = ingest.REVIEW_DIR,
        out_dir: Path = ingest.OUT_DIR, text_dir: Path = ingest.TEXT_DIR, no_quote_check: bool = False) -> list[dict]:
    """Check decisions against the queue and the extracted files and append them; all or none."""
    doc = load(decisions_path)
    have = {d["id"] for d in doc["items"]}
    queue = _queue(review_dir)
    added, errors = [], []
    for n, raw in enumerate(new):
        d = {k: v for k, v in raw.items() if v is not None or k in ("value", "new_value")}
        errs = check(d)
        if errs:
            errors += [f"decision {n + 1}: {e}" for e in errs]
            continue
        items, err = _queue_matches(d, queue)
        extracted = _extracted(out_dir, d["source_id"])
        if err:
            errors.append(f"decision {n + 1}: {err}")
            continue
        if items:
            d.setdefault("value", items[0].get("value"))
            d.setdefault("path", items[0]["path"])
        is_cell = section_of(d.get("extracted_path") or d["path"]) == compact.SECTION
        stored, err = ([], None) if is_cell else _stored_matches(d, extracted)
        if err:
            errors.append(f"decision {n + 1}: {err}")
            continue
        if not items and not stored and not (is_cell and _cell(d, extracted)):
            errors.append(f"decision {n + 1}: matches no queue item and no stored value")
            continue
        if d["action"] in ("keep", "correct", "set_units") and not stored and not is_cell:
            errors.append(f"decision {n + 1}: {d['action']} needs a stored value, and none matches; use store")
            continue
        if d["action"] == "store":
            if stored:
                errors.append(f"decision {n + 1}: the value is already stored; use keep or correct")
                continue
            d.setdefault("new_value", d.get("value"))
            match, _, err = _quote_match(d, text_dir, no_quote_check)
            if err:
                errors.append(f"decision {n + 1}: {err}")
                continue
            if match == "not_checked":
                d["no_quote_check"] = True
        d.setdefault("inferred", False)
        d.setdefault("decided_by", "user")
        d.setdefault("decided_at", _now())
        d.setdefault("id", _decision_id(d))
        if d["id"] in have:
            errors.append(f"decision {n + 1}: {d['id']} is already in {Path(decisions_path).name}")
            continue
        have.add(d["id"])
        added.append(d)
    if errors:
        raise DecideError("decisions refused:\n  " + "\n  ".join(errors))
    doc["items"] += added
    _save(doc, decisions_path)
    return added


# --- applying -----------------------------------------------------------------------------------

def _note(d: dict, **extra) -> dict:
    return {"decision": d["id"], "action": d["action"], "by": d.get("decided_by", "user"),
            "at": d.get("decided_at"), "note": d["note"], **extra}


def _set_path(doc: dict, path: str, entry: dict, kind: str | None) -> str | None:
    """Put entry at path (a record field; "[+]" appends a new record); an error when it cannot."""
    toks = _tokens(path)
    if len(toks) < 3 or not isinstance(toks[-1], str):
        return f"extracted_path {path!r} must name a field of a record"
    node = doc.setdefault(toks[0], [])
    for i, t in enumerate(toks[1:-1], 1):
        if t == "+":
            if not isinstance(node, list):
                return f"extracted_path {path!r}: [+] needs a list"
            node.append({"kind": kind} if kind else {})
            node = node[-1]
            continue
        try:
            node = node[t]
        except (KeyError, IndexError, TypeError):
            return f"extracted_path {path!r}: {toks[:i + 1]} does not exist"
    if not isinstance(node, dict):
        return f"extracted_path {path!r} does not end in a record"
    if toks[-1] in node:
        return f"extracted_path {path!r} already holds a value"
    node[toks[-1]] = entry
    return None


def _review_entry(entry: dict, **changes) -> dict:
    """entry with changes, checked as a StoredValue (raises on missing provenance)."""
    new = entry | changes
    sv = StoredValue.from_dict(new)
    return new | sv.to_dict()


def _apply_one(d: dict, doc: dict, rec: dict | None, text_dir: Path, no_quote_check: bool, history: list):
    """'applied', 'already' or 'nothing' (drop of a value never stored); raises DecideError."""
    section, field = _where(d)
    if section == compact.SECTION:
        cell = _cell(d, doc)
        if cell is None:
            return "nothing" if d["action"] == "drop" else None
        t_i, r, j = cell
        table = doc[compact.SECTION][t_i]
        if any(x.get("decision") == d["id"] for x in table.get("review") or []):
            return "already"
        where = f"{compact.SECTION}[{t_i}].rows[{r}].cells[{j}]"
        if d["action"] == "drop":
            old = table["rows"][r][5][j]
            table["rows"][r][5][j] = None
            history.append({"section": compact.SECTION, "path": where, "value": old,
                            "row": table["rows"][r][:2]})
        table.setdefault("review", []).append(_note(d, row=r + 1, column=j + 1))
        return "applied"
    if d["action"] == "store":
        if any(d["id"] in _ids(e) for _, _, _, e in _entries(doc)):
            return "already"
        match, method, err = _quote_match(d, text_dir, no_quote_check)
        if err:
            raise DecideError(err)
        page = d.get("new_page", d["page"])
        if "confidence" in d:
            conf = d["confidence"]
        elif rec is not None:
            conf = ingest.confidence(rec, method or "pdf_text", match if match != "not_checked" else "fuzzy", None,
                                     d.get("inferred", False), section=section)
        else:
            raise DecideError(f"{d['source_id']} is not in the catalog; give `confidence`")
        sv = StoredValue(value=d["new_value"], source_id=d["source_id"], page=page,
                         extraction_method=ExtractionMethod.REVIEW, confidence=conf,
                         inferred=bool(d.get("inferred")), locator=ingest.image_locators({"files": doc.get("files", [])}).get(page))
        entry = sv.to_dict() | {"quote": d.get("new_quote", d["quote"]), "quote_match": match,
                                "text_method": method, "verification": None}
        if d.get("units"):
            entry["units"] = d["units"]
        entry["review"] = [_note(d)]
        err = _set_path(doc, d["extracted_path"], entry, d.get("kind"))
        if err:
            raise DecideError(err)
        return "applied"
    found, err = _stored_matches(d, doc)
    if err:
        raise DecideError(err)
    if not found:
        if d["action"] != "drop":
            return None
        return "already" if any(h.get("decision") == d["id"] for h in doc.get("history") or []) else "nothing"
    path, entry = found[0]
    if d["id"] in _ids(entry):
        return "already"
    old = {k: entry.get(k) for k in ("value", "units", "extraction_method", "confidence", "inferred") if k in entry}
    if d["action"] == "drop":
        history.append({"section": section, "path": path, "value": copy.deepcopy(entry)})
        entry["_drop"] = True
        return "applied"
    if d["action"] == "keep":
        entry.setdefault("review", []).append(_note(d))
        return "applied"
    changes = {"extraction_method": ExtractionMethod.REVIEW.value, "inferred": bool(d.get("inferred"))}
    if "confidence" in d:
        changes["confidence"] = d["confidence"]
    if d["action"] == "correct":
        changes["value"] = d["new_value"]
    if d.get("units"):
        changes["units"] = d["units"]
    history.append({"section": section, "path": path, "value": copy.deepcopy(entry)})
    new = _review_entry(entry, **changes)
    new["review"] = list(entry.get("review") or []) + [_note(d, old=old)]
    entry.clear()
    entry.update(new)
    return "applied"


def apply(decisions_path: Path = DECISIONS, out_dir: Path = ingest.OUT_DIR, review_dir: Path = ingest.REVIEW_DIR,
          text_dir: Path = ingest.TEXT_DIR, catalog: dict | None = None, lexicon=None, write: bool = False,
          source_ids: set[str] | None = None, no_quote_check: bool = False, strict: bool = True, grid=None) -> dict:
    """grid: as ingest's vgrid (None loads the configured grid, False means none)."""
    """Apply decisions to the extracted files and take settled items off the queue.

    strict: any error writes nothing (the command line); otherwise what can be applied is (ingest)."""
    decisions = [d for d in load(decisions_path)["items"] if source_ids is None or d["source_id"] in source_ids]
    report = {"write": write, "decisions": len(decisions), "applied": 0, "already": 0, "unmatched": [],
              "errors": [], "settled": 0, "files": []}
    if not decisions:
        return report
    catalog = catalog if catalog is not None else ingest._catalog()
    queue = _queue(review_dir)
    settle: list[int] = []
    docs: dict[str, dict] = {}
    changed: dict[str, list] = defaultdict(list)
    for d in decisions:
        sid = d["source_id"]
        if sid not in docs:
            docs[sid] = _extracted(out_dir, sid)
        doc = docs[sid]
        items, err = _queue_matches(d, queue)
        try:
            if err:
                raise DecideError(err)
            if doc is None:
                state = "nothing" if d["action"] == "drop" else None
            else:
                hist: list = []
                state = _apply_one(d, doc, catalog.get(sid), text_dir, no_quote_check, hist)
                if state == "applied":
                    changed[sid].append({"decision": d["id"], "action": d["action"], "replaced": hist})
        except DecideError as e:
            report["errors"].append(f"{d['id']}: {e}")
            continue
        if state is None:
            report["unmatched"].append(d["id"])
            continue
        if state in ("applied", "already"):
            report[state] += 1
        settle += [id(i) for i in items]
    report["settled"] = len(set(settle))
    if report["errors"] and strict:
        report["write"] = False
        return report
    for sid, events in changed.items():
        doc = docs[sid]
        for key in ingest.SECTIONS:
            if key in doc:
                doc[key] = [r for r in (ingest._prune(r, lambda f, v: bool(v.get("_drop"))) for r in doc[key])
                            if r is not None]
        lex = lexicon if lexicon is not None else ingest._lexicon()
        new, _ = renormalize.renormalize_doc(doc, lex, grid=ingest.default_grid() if grid is None else (grid or None),
                                             catalog_rec=catalog.get(sid))
        new["summary"] = ingest._totals({k: new.get(k, []) for k in ingest.SECTIONS})
        new["updated_at"] = _now()
        new["history"] = list(new.get("history") or []) + [
            {"at": _now(), "reason": f"review decision: {e['action']}", "decision": e["decision"],
             "replaced": e["replaced"]} for e in events if e["replaced"]]
        docs[sid] = new
        report["files"].append(f"{safe_id(sid)}.json")
    if write:
        for sid in changed:
            (Path(out_dir) / f"{safe_id(sid)}.json").write_text(ingest.dumps(docs[sid]))
        if settle:
            gone = set(settle)
            _write_queue(review_dir, [i for i in queue if id(i) not in gone])
    return report


# --- listing ------------------------------------------------------------------------------------

def pending(decisions_path: Path = DECISIONS, review_dir: Path = ingest.REVIEW_DIR, source: str | None = None,
            problem: str | None = None, **_) -> list[dict]:
    """Queue items no decision settles, grouped by source, problem and field."""
    queue = _queue(review_dir)
    decided = {id(i) for d in load(decisions_path)["items"] for i in _queue_matches(d, queue)[0]}
    groups: dict[tuple, list] = defaultdict(list)
    for i in queue:
        if id(i) in decided or (source and i.get("source_id") != source) or (problem and i.get("problem") != problem):
            continue
        groups[(i["source_id"], i["problem"], field_of(i["path"]))].append(i)
    return [{"source_id": s, "problem": p, "field": f, "count": len(v),
             "items": [{k: i.get(k) for k in ("path", "page", "value", "quote")} for i in v]}
            for (s, p, f), v in sorted(groups.items())]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record and apply human review decisions (see review/README.md).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cmds = {"list": sub.add_parser("list", help="pending queue items, grouped by source, problem and field"),
            "add": sub.add_parser("add", help="check decisions from a JSON file and append them"),
            "apply": sub.add_parser("apply", help="apply decisions (dry run unless --write)")}
    for p in cmds.values():
        p.add_argument("--decisions", type=Path, default=DECISIONS)
        p.add_argument("--review-dir", type=Path, default=ingest.REVIEW_DIR)
        p.add_argument("--out-dir", type=Path, default=ingest.OUT_DIR)
        p.add_argument("--text-dir", type=Path, default=ingest.TEXT_DIR)
    cmds["list"].add_argument("--source")
    cmds["list"].add_argument("--problem")
    cmds["list"].add_argument("--items", action="store_true", help="show each item, not only the counts")
    cmds["add"].add_argument("file", type=Path, help='{"items": [decision, ...]} or a list of decisions')
    cmds["add"].add_argument("--no-quote-check", action="store_true",
                             help="store values whose page text is not cached (marked quote_match not_checked)")
    cmds["apply"].add_argument("--write", action="store_true")
    cmds["apply"].add_argument("--source", action="append", help="only this source_id (repeatable)")
    cmds["apply"].add_argument("--no-quote-check", action="store_true")
    a = ap.parse_args(argv)
    paths = dict(decisions_path=a.decisions, review_dir=a.review_dir)
    if a.cmd == "list":
        groups = pending(**paths, source=a.source, problem=a.problem)
        if not a.items:
            groups = [{k: g[k] for k in ("source_id", "problem", "field", "count")} for g in groups]
        print(json.dumps({"pending": sum(g["count"] for g in groups), "groups": groups}, indent=1,
                         ensure_ascii=False))
        return 0
    if a.cmd == "add":
        raw = json.loads(a.file.read_text())
        try:
            added = add(raw["items"] if isinstance(raw, dict) else raw, **paths, out_dir=a.out_dir,
                        text_dir=a.text_dir, no_quote_check=a.no_quote_check)
        except DecideError as e:
            print(e, file=sys.stderr)
            return 1
        print(json.dumps({"added": [d["id"] for d in added]}, indent=1))
        return 0
    report = apply(**paths, out_dir=a.out_dir, text_dir=a.text_dir, write=a.write,
                   source_ids=set(a.source) if a.source else None, no_quote_check=a.no_quote_check)
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
