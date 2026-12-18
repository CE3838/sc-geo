"""Verify, normalize and store a reading model's extraction for one document.

    python -m extract.ingest <result.json> [<result-part2.json> ...] [--verify <verify.json>]
    python -m extract.ingest <result.json> --plan-verify      # which values the second pass re-reads

Steps (see extract/README.md for the confidence formula):

1. Validate each result against extract/schema.json; refuse the whole
   document on any schema error. For a record that is one paper of a larger
   volume (config/catalog_scope.json), also refuse it when any value cites a
   page outside the record's own pages.
2. Check every value's quote against the cached text of the page it cites
   (.cache/text/<id>.json), tolerant of whitespace, hyphenation at line
   breaks, ligatures, curly quotes, case and common OCR confusions. A quote
   found only on a neighbouring page, or not at all, is NOT stored; it goes
   to data/review/queue.json.
3. Normalize values with extract/patterns.py (feet, signed elevations,
   vertical datums, Munsell, USCS, SPT, strike/dip, coordinates, Ma ranges,
   Geolex names). Locations that model/coords.py can read also get a
   separate inferred `derived_coordinates` value.
4. Store each value as a model.provenance.StoredValue (extraction_method
   "llm", source_id = catalog id, page, confidence computed here) plus its
   quote, how the quote matched, and the second-pass verdict.
5. Write data/extracted/<safe-id>.json, update data/review/queue.json,
   apply again the human decisions on the document (data/review/decisions.json,
   review/decide.py) and mark the document done in .checkpoints/extract.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
import random
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from extract import elevations, packets, patterns, schema, scope
from extract.packets import safe_id
from merge.score import scale_weight
from model import coords, vdatum
from model.provenance import ExtractionMethod, StoredValue
from model.units import Lexicon

from extract import labtests  # water and rock tests
from extract import compact  # compact water-test tables

ROOT = Path(__file__).resolve().parent.parent
CONFIG: dict = json.loads((ROOT / "config" / "extract.json").read_text())
TEXT_DIR = ROOT / ".cache" / "text"
OUT_DIR = ROOT / "data" / "extracted"
REVIEW_DIR = ROOT / "data" / "review"
DONE_DIR = ROOT / ".checkpoints" / "extract"
PACKETS_DIR = ROOT / ".cache" / "packets"


class IngestError(Exception):
    pass


_GRID: dict = {}


def default_grid():
    """The NGVD29-to-NAVD88 grid from config (downloaded by harvest.vertcon), or None; read once."""
    if "grid" not in _GRID:
        path = Path(CONFIG["vertical_datum"]["grid_path"])
        _GRID["grid"] = vdatum.load_grid(path if path.is_absolute() else ROOT / path)
    return _GRID["grid"]


# --- quote matching ----------------------------------------------------------

_PUNCT = str.maketrans({"‘": "'", "’": "'", "‚": "'", "′": "'", "“": '"', "”": '"',
                        "„": '"', "″": '"', "–": "-", "—": "-", "‒": "-", "−": "-",
                        "‐": "-", "‑": "-", "­": None, "´": "'", "`": "'"})


def normalize(s: str, join_hyphens: bool = True) -> str:
    s = unicodedata.normalize("NFKC", s or "").translate(_PUNCT)
    if join_hyphens:
        s = re.sub(r"([A-Za-z])-[ \t]*\n\s*([a-z])", r"\1\2", s)
    else:
        s = re.sub(r"-[ \t]*\n\s*", "-", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s)


def ocr_fold(s: str) -> str:
    """Collapse characters OCR commonly confuses (both sides are folded the same way)."""
    s = s.replace("rn", "m").replace("vv", "w").replace("cl", "d")
    return s.translate(str.maketrans({"0": "o", "1": "l", "|": "l", "!": "l", "i": "l", "5": "s", "8": "b"}))


def _contains(hay: str, needle: str) -> bool:
    if not needle:
        return False
    pat = re.escape(needle)
    if needle[0].isalnum():
        pat = r"(?<![a-z0-9])" + pat
    if needle[-1].isalnum():
        pat += r"(?![a-z0-9])"
    return re.search(pat, hay) is not None


def _fuzzy(hay: str, needle: str, threshold: float = 0.9) -> bool:
    n = len(needle)
    if n < 20 or not hay:
        return False
    width = int(n * 1.15)
    step = max(1, n // 5)
    for start in range(0, max(1, len(hay) - n // 2), step):
        window = hay[start:start + width]
        sm = difflib.SequenceMatcher(None, window, needle, autojunk=False)
        if sm.real_quick_ratio() < threshold or sm.quick_ratio() < threshold:
            continue
        matched = sum(b.size for b in sm.get_matching_blocks())
        if matched / n >= threshold:
            return True
    return False


def _variants(page: dict) -> list[str]:
    cache = page.get("_norm")
    if cache is None:
        cache = []
        for key in ("text", "raw"):
            t = page.get(key) or ""
            if t:
                cache += [normalize(t, True), normalize(t, False)]
        page["_norm"] = cache
    return cache


def find_quote(quote: str, page: dict) -> str | None:
    """'exact', 'ocr' or 'fuzzy' when the quote is on this page, else None."""
    q = normalize(quote)
    if not q:
        return None
    hays = _variants(page)
    if any(_contains(h, q) for h in hays):
        return "exact"
    qa = _alnum(q)
    if len(qa) >= 12 and any(qa in _alnum(h) for h in hays):
        return "exact"
    qf = ocr_fold(q)
    if any(_contains(ocr_fold(h), qf) for h in hays):
        return "ocr"
    qs = re.sub(r"[^a-z0-9 ]+", "", qf)
    for h in hays:
        # A loose match must still contain every number of the quote (up to OCR confusions).
        if _numbers(q) <= _numbers(h) and _fuzzy(re.sub(r"[^a-z0-9 ]+", "", ocr_fold(h)), qs):
            return "fuzzy"
    return None


def _numbers(s: str) -> set[str]:
    """Number tokens, OCR-folded, so '3O' on an OCR page still counts as '30'."""
    return {ocr_fold(t) for t in re.findall(r"[0-9oil|]*\d[0-9oil|]*", s)}


# --- confidence ----------------------------------------------------------------

def map_sheet_pages(doc: dict) -> set[int]:
    """Pages that come from map sheets: NGMDB scans, or files named plate/sheet/map."""
    out: set[int] = set()
    for f in doc.get("files", []):
        name = (f.get("url") or "").rsplit("/", 1)[-1].lower()
        if f.get("via") in ("ngmdb_scan", "ngmdb_image") or re.search(r"plate|sheet|map", name):
            out |= set(range(f["first_page"], f["first_page"] + f["pages"]))
    return out


def image_locators(doc: dict) -> dict[int, str]:
    """{page: image URL} for pages OCRed from NGMDB browse images; the URL is the value's locator."""
    out = {}
    for f in doc.get("files", []):
        if f.get("via") == "ngmdb_image":
            out.update({n: f["url"] for n in range(f["first_page"], f["first_page"] + f["pages"])})
    return out


def source_weight(rec: dict, section: str | None = None, cfg: dict = CONFIG, map_sheet: bool = False,
                  contour: bool = False) -> float:
    """S: map scale for map-unit descriptions read from a map sheet; otherwise the publisher's weight.

    Unit descriptions on a map are generalized to its scale. Report text, a boring log,
    a measured structure or a reference is not, whatever the scale of the report's maps.
    """
    c = cfg["confidence"]
    if section == "units" and map_sheet and rec.get("scale"):
        w = scale_weight(int(rec["scale"]))
    elif contour and rec.get("scale") and c.get("contour_scale_weight", True):
        # Values read from a contour map are as good as the map: more detailed (larger-scale) maps
        # weigh more, as in the merge's ranking (1:24,000 0.95 ... 1:500,000 0.55).
        w = scale_weight(int(rec["scale"]))
    elif (rec.get("publisher") or "").strip() in cfg["trusted_publishers"]:
        w = c["agency_or_journal"]
    else:
        w = c["other_publisher"]
    if rec.get("status") == "draft":
        w = min(w, c["draft"])
    return w


def confidence(rec: dict, method: str, match: str, verdict: str | None, inferred: bool, cfg: dict = CONFIG,
               section: str | None = None, map_sheet: bool = False, contour: bool = False) -> float:
    c = cfg["confidence"]
    s = source_weight(rec, section, cfg, map_sheet, contour)
    m = c["ocr_factor"] if method == "ocr" else 1.0
    q = {"exact": 1.0, "ocr": 0.95, "fuzzy": c["fuzzy_quote_factor"]}[match]
    v = {"agree": c["verify_agree"], "disagree": c["verify_disagree"], "unclear": c["verify_unclear"],
         None: c["verify_unchecked"]}[verdict]
    i = c["inferred_factor"] if inferred else 1.0
    return round(min(1.0, max(0.0, s * m * q * v * i)), 3)


# --- normalizing ---------------------------------------------------------------

_LENGTH = {"top", "bottom", "thickness", "total_depth", "water_level", "depth", "interval", "length",
           "from_distance", "to_distance", "distance"}
_ELEVATION = {"elevation", "top_elevation", "base_elevation"}
SUBSURFACE = ("surfaces", "contours", "sections")


def normalized(path: str, val: dict, lexicon: Lexicon | None):
    field = re.sub(r"\[\d+\]", "", path).split(".")[-1]
    top = path.split("[", 1)[0]
    x = val.get("value")
    if x is None:
        return None
    if top in labtests.TESTS and field in labtests.FIELDS:
        return labtests.normalized(top, field, x)
    if field in _LENGTH:
        return patterns.length_ft(x, default_unit=val.get("units"))
    if field in _ELEVATION:
        return patterns.elevation_ft(x, default_unit=val.get("units"))
    if field == "head":
        # A head is an elevation and keeps its sign. One given relative to land surface stays as
        # printed ("12 ft below land surface" is +12, "-15 ft with reference to land surface" is -15),
        # marked relative_to land surface with the printed direction (below/above, or None when the
        # sign carries it), never flipped into an elevation.
        if patterns.vertical_datum(x) == "land surface":
            head = patterns.elevation_ft(x, default_unit=val.get("units")) \
                or patterns.length_ft(x, default_unit=val.get("units"))
            sense = re.search(r"(?i)\b(below|above)\b[^.;]{0,30}?\b(?:land|ground)\s+surface", str(x))
            return head and head | {"relative_to": "land surface",
                                    "direction": sense.group(1).lower() if sense else None}
        return patterns.elevation_ft(x, default_unit=val.get("units"))
    if field == "datum":
        return patterns.vertical_datum(x)
    if field in ("vertical_exaggeration", "values"):
        return patterns.number(x)
    if field == "munsell":
        return patterns.munsell(x)
    if field == "uscs":
        return patterns.uscs(x) or None
    if field == "spt_n":
        return patterns.spt_n(x)
    if field in ("liquid_limit", "plasticity_index", "moisture_content"):
        return patterns.number(x)
    if field == "strike_dip":
        return patterns.strike_dip(x)
    if field == "age":
        return patterns.age_ma(x)
    if field in ("date", "water_level_date"):
        return patterns.date(x)
    if lexicon and ((top == "units" and field == "name") or field == "unit"):
        return patterns.unit_name(x, lexicon)
    return None


# Unlabelled SC State Plane (no horizontal datum printed): NAD83 is assumed only for sources published
# after ASSUMED_DATUM_AFTER_YEAR, and kept only when the point falls inside the document's catalog bbox
# widened by BBOX_MARGIN_DEG. Its confidence is the printed-datum conversion's times ASSUMED_DATUM_FACTOR,
# capped at ASSUMED_DATUM_CAP (always below a printed-datum conversion). Rule set by the user, 2026-10.
ASSUMED_DATUM_AFTER_YEAR = 1990
ASSUMED_DATUM_FACTOR = 0.75
ASSUMED_DATUM_CAP = 0.5
BBOX_MARGIN_DEG = 0.05


def _in_bbox(lat: float, lon: float, bbox, margin: float = BBOX_MARGIN_DEG) -> bool:
    w, s, e, n = bbox
    return w - margin <= lon <= e + margin and s - margin <= lat <= n + margin


def derive_coordinates(path: str, val: dict, stored: dict, cfg: dict = CONFIG,
                       context: dict | None = None) -> tuple[dict | None, str | None]:
    """(derived coordinate or None, why an unlabelled State Plane location was left blank or None).

    context: the catalog record's {"year", "bbox"}; without it unlabelled State Plane stays blank, silently."""
    field = re.sub(r"\[\d+\]", "", path).split(".")[-1]
    if field not in ("location", "coordinates") or not isinstance(val.get("value"), str):
        return None, None
    c = coords.parse(val["value"])
    conf = stored["confidence"] * cfg["confidence"]["inferred_factor"]
    if c is None:
        if context is None:
            return None, None
        c = coords.parse(val["value"], assume_state_plane_nad83=True)
        if c is None or not c.get("datum_assumed"):
            return None, None
        year, bbox = context.get("year"), context.get("bbox")
        if not isinstance(year, int) or year <= ASSUMED_DATUM_AFTER_YEAR:
            return None, (f"State Plane datum not printed; NAD83 is assumed only for sources published after "
                          f"{ASSUMED_DATUM_AFTER_YEAR} (this one: {year if year is not None else 'no year'})")
        if not bbox or len(bbox) != 4:
            return None, "State Plane datum not printed; NAD83 assumed, but the document has no catalog bbox to check"
        if not _in_bbox(c["lat"], c["lon"], bbox):
            return None, (f"State Plane datum not printed; with NAD83 assumed the point ({c['lat']:.5f}, "
                          f"{c['lon']:.5f}) falls outside the catalog bbox (margin {BBOX_MARGIN_DEG} deg)")
        conf = min(conf * ASSUMED_DATUM_FACTOR, ASSUMED_DATUM_CAP)
    sv = StoredValue(value={"lat": round(c["lat"], 6), "lon": round(c["lon"], 6)}, source_id=stored["source_id"],
                     page=stored["page"], extraction_method=ExtractionMethod.INFERENCE,
                     confidence=round(conf, 3), inferred=True, locator=stored.get("locator"))
    out = sv.to_dict() | {k: c[k] for k in ("format", "datum", "approximate", "assumptions", "conversion")}
    if c.get("datum_assumed"):
        out |= {"datum_assumed": True, "note": coords.ASSUMED_NAD83_NOTE}
    return out, None


def derived_coordinates(path: str, val: dict, stored: dict, cfg: dict = CONFIG,
                        context: dict | None = None) -> dict | None:
    """A printed location converted to latitude/longitude by model.coords, as its own stored value.

    The value as printed stays the reading; the conversion is an inference (extraction_method
    'inference', inferred=True, confidence lowered by the inference factor) and names what it assumed."""
    return derive_coordinates(path, val, stored, cfg, context)[0]


# --- ingest ----------------------------------------------------------------------

def verify_sample(result: dict, fraction: float = CONFIG["verify_sample_fraction"]) -> list[str]:
    """Paths the second pass re-reads: every table value, every subsurface value (surfaces, contours,
    sections, observation datums), every water and rock test value, plus a seeded random share of the rest."""
    values = list(schema.iter_values(result))
    must = lambda p, v: v.get("table") or p.split("[", 1)[0] in SUBSURFACE + labtests.TESTS \
        or p.endswith((".datum", ".depth_reference"))
    table = [p for p, v in values if must(p, v)]
    others = [p for p, v in values if not must(p, v)]
    seed = int(hashlib.sha256(str(result.get("source_id")).encode()).hexdigest()[:12], 16)
    k = math.ceil(fraction * len(others)) if others else 0
    chosen = set(random.Random(seed).sample(others, k)) | set(table) | {p for p, v in values if v.get("image")}
    return [p for p, _ in values if p in chosen]


def _load_json(path: Path, what: str):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as err:
        raise IngestError(f"cannot read {what} {path}: {err}") from None


def _catalog() -> dict[str, dict]:
    return {r["id"]: r for r in json.loads((ROOT / "data" / "catalog" / "sc_catalog.json").read_text())}


def _lexicon() -> Lexicon:
    return Lexicon(json.loads((ROOT / "data" / "lexicon" / "geolex_sc.json").read_text()))


def _combine(results: list[dict]) -> dict:
    out = {k: results[0].get(k) for k in ("schema_version", "source_id", "reader", "notes") if k in results[0]}
    out["packets"] = [p for r in results for p in r.get("packets", [])]
    notes = [r["notes"] for r in results if r.get("notes")]
    if notes:
        out["notes"] = "\n".join(notes)
    for key in SECTIONS + (compact.SECTION,):
        out[key] = [x for r in results for x in r.get(key, [])]
    return out


def _store(node, path: str, ctx: dict):
    """Copy of a result node with each value replaced by its stored form; None when nothing survives."""
    if schema.is_value(node):
        return ctx["values"].get(path)
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            sub = f"{path}.{k}" if path else k
            if v == schema.NOT_STATED:
                continue
            if isinstance(v, (dict, list)):
                stored = _store(v, sub, ctx)
                if stored not in (None, [], {}):
                    out[k] = stored
            elif k == "kind":
                out[k] = v
        has_value = any(k != "kind" for k in out)
        return out if has_value else None
    if isinstance(node, list):
        items = [_store(x, f"{path}[{i}]", ctx) for i, x in enumerate(node)]
        return [x for x in items if x not in (None, {}, [])]
    return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _build_packet_index(rec: dict, text_path: Path, packets_dir: Path, scopes: dict) -> None:
    """Build a missing packet index from the cached page text (a fresh cache), as next_batch does; downloads nothing.

    Only when the text and packets share one cache folder (<cache>/text, <cache>/packets)."""
    cache_dir = packets_dir.parent
    if Path(text_path).resolve() != (cache_dir / "text" / Path(text_path).name).resolve():
        return
    from extract import next_batch
    next_batch.ensure_packets(rec, cache_dir, scopes=scopes)


def ingest(result_paths: list[Path], verify_path: Path | None = None, text_dir: Path = TEXT_DIR,
           out_dir: Path = OUT_DIR, review_dir: Path = REVIEW_DIR, catalog: dict | None = None,
           lexicon: Lexicon | None = None, done_dir: Path = DONE_DIR, cfg: dict = CONFIG,
           packets_dir: Path = PACKETS_DIR, scopes: dict | None = None, vgrid=None) -> dict:
    """vgrid: a model.vdatum.ShiftGrid; None loads the configured grid; False means no grid."""
    results = [_load_json(p, "result") for p in result_paths]
    for p, r in zip(result_paths, results):
        errs = schema.validate(r)
        if errs:
            raise IngestError(f"{p} does not match extract/schema.json:\n  " + "\n  ".join(errs[:40]))
    ids = {r["source_id"] for r in results}
    if len(ids) != 1:
        raise IngestError(f"results are for more than one document: {sorted(ids)}")
    result = _combine(results)
    sid = result["source_id"]
    catalog = catalog if catalog is not None else _catalog()
    lexicon = lexicon if lexicon is not None else _lexicon()
    rec = catalog.get(sid)
    if rec is None:
        raise IngestError(f"{sid} is not in the catalog")
    text_path = Path(text_dir) / f"{safe_id(sid)}.json"
    if not text_path.exists():
        raise IngestError(f"no cached text for {sid} at {text_path}; run python -m extract.next_batch --id {sid}")
    doc = _load_json(text_path, "text")
    pages = {p["page"]: p for p in doc["pages"]}
    index_path = Path(packets_dir) / safe_id(sid) / "index.json"
    scopes = scope.load() if scopes is None else scopes
    if not index_path.exists() and result.get("packets"):
        _build_packet_index(rec, text_path, Path(packets_dir), scopes)
    index = _load_json(index_path, "packet index") if index_path.exists() else None
    rec_scope = scope.for_record(sid, doc, scopes)
    if rec_scope:
        allowed = set(rec_scope["pages"])
        outside = [f"{path} (page {val['page']})" for path, val in schema.iter_values(result)
                   if val["page"] not in allowed]
        outside += [f"{compact.SECTION}[{i}].rows[{r}] (page {row['page']})"
                    for i, t in enumerate(result.get(compact.SECTION, [])) for r, row in enumerate(t["rows"])
                    if row["page"] not in allowed]
        if outside:
            raise IngestError(f"{sid} is one paper of a larger volume (config/catalog_scope.json); its pages are "
                              f"{scope.describe(rec_scope['pages'])}, but these values cite pages outside them:\n  "
                              + "\n  ".join(outside[:40]))
        if index is not None and index.get("scope") != rec_scope:
            raise IngestError(f"the packet index for {sid} was built for another page scope; "
                              f"run python -m extract.next_batch --id {sid} and read the rebuilt packets")
        pages = {n: p for n, p in pages.items() if n in allowed}
    if result.get("packets"):
        if index is None or "blocks" not in index:
            raise IngestError(f"no packet index for {sid} at {index_path}, and none could be built from the cached "
                              f"text; run python -m extract.next_batch --id {sid} (it builds the packets, getting the "
                              "text first if needed)")
        packet_blocks = {p["file"].removesuffix(".md"): p["blocks"] for p in index["packets"]}
        packet_blocks |= {n: p["blocks"] for n, p in packets.reread_index(index_path.parent).items()}
        unknown = [n for n in result["packets"] if n not in packet_blocks]
        if unknown:
            raise IngestError(f"{sid} has no {', '.join(unknown)} in {index_path} (packets: {sorted(packet_blocks)})")
    sheets = map_sheet_pages(doc)
    locators = image_locators(doc)
    from extract.images import IngestImages
    tiles = IngestImages(sid, Path(text_dir).parent / "images", cfg)  # values read from page images

    verdicts: dict[str, dict] = {}
    if verify_path:
        ver = _load_json(verify_path, "verify file")
        if ver.get("source_id") != sid:
            raise IngestError(f"verify file is for {ver.get('source_id')}, not {sid}")
        for c in ver.get("checks", []):
            if c.get("verdict") not in ("agree", "disagree", "unclear"):
                raise IngestError(f"bad verdict in verify file: {c}")
            verdicts[c["path"]] = c

    review: list[dict] = []
    stored: dict[str, dict] = {}
    counts = {"values": 0, "stored": 0, "exact": 0, "ocr": 0, "fuzzy": 0, "quote_not_found": 0, "wrong_page": 0,
              "agree": 0, "disagree": 0, "unclear": 0, "image": 0, "image_not_verified": 0}

    def queue(path, val, problem, **extra):
        review.append({"source_id": sid, "path": path, "problem": problem, "value": val.get("value"),
                       "page": val.get("page"), "quote": val.get("quote"), "added_at": _now(), **extra})

    contour_surfaces = {f"surfaces[{i}]" for i, r in enumerate(result.get("surfaces", []))
                        if isinstance(r.get("method"), dict) and r["method"].get("value") == "contour"}

    def from_contour(path: str) -> bool:
        return path.startswith("contours[") or path.split(".", 1)[0] in contour_surfaces

    def attach_coordinates(path: str, val: dict, entry: dict) -> None:
        """A printed location (read from text or a page image) gets its derived coordinate, or why not."""
        derived, why = derive_coordinates(path, val, entry, cfg, {"year": rec.get("year"), "bbox": rec.get("bbox")})
        if derived:
            entry["derived_coordinates"] = derived
        elif why:
            entry["coordinates_not_derived"] = why

    for path, val in schema.iter_values(result):
        counts["values"] += 1
        tiles.prepare(path, val)
        pg = pages.get(val["page"])
        match = find_quote(val["quote"], pg) if pg else None
        if val.get("image"):  # read from a page image: always checked against its tile, even if the text has it
            entry = tiles.entry(path, val, rec, verdicts.get(path), counts, queue, map_sheet=val["page"] in sheets,
                                text_match=match is not None)
            norm = normalized(path, val, lexicon) if entry else None
            if norm not in (None, [], {}):
                entry["normalized"] = norm
            if entry:
                attach_coordinates(path, val, entry)
                stored[path] = entry
                counts["stored"] += 1
            continue
        if match is None:
            near = [n for n in (val["page"] - 1, val["page"] + 1) if n in pages and find_quote(val["quote"], pages[n])]
            if near:
                counts["wrong_page"] += 1
                queue(path, val, "wrong_page", found_page=near[0])
            else:
                counts["quote_not_found"] += 1
                queue(path, val, "quote_not_found")
            continue
        counts[match] += 1
        check = verdicts.get(path)
        verdict = check["verdict"] if check else None
        if verdict:
            counts[verdict] += 1
        if match in ("ocr", "fuzzy") and pg.get("method") != "ocr":
            queue(path, val, "inexact_quote", match=match)  # the page has a real text layer
        if verdict in ("disagree", "unclear"):
            queue(path, val, f"verify_{verdict}", verify={k: v for k, v in check.items() if k != "path"})
        sv = StoredValue(value=val["value"], source_id=sid, page=val["page"], extraction_method=ExtractionMethod.LLM,
                         confidence=confidence(rec, pg.get("method", "pdf_text"), match, verdict, val["inferred"], cfg,
                                                    section=path.split("[", 1)[0], map_sheet=val["page"] in sheets,
                                                    contour=from_contour(path)),
                         inferred=bool(val["inferred"]), locator=locators.get(val["page"]))
        entry = sv.to_dict() | {"quote": val["quote"], "quote_match": match, "text_method": pg.get("method"),
                                "verification": verdict}
        for k in ("units", "table", "note"):
            if k in val:
                entry[k] = val[k]
        norm = normalized(path, val, lexicon)
        if norm not in (None, [], {}):
            entry["normalized"] = norm
        attach_coordinates(path, val, entry)
        stored[path] = entry
        counts["stored"] += 1
        if path.split("[", 1)[0] in labtests.TESTS:  # units never guessed, "|" read as a digit, unread values
            for problem, extra in labtests.review(path, val, schema.get_path(result, path.split(".", 1)[0])):
                queue(path, val, problem, **extra)

    ctx = {"values": stored}
    new_sections = {key: _store(result[key], key, ctx) or [] for key in SECTIONS}

    def check_row(path, page, quote):
        pg = pages.get(page)
        match = find_quote(quote, pg) if pg else None
        val = {"value": None, "page": page, "quote": quote}
        if match is None:
            near = [n for n in (page - 1, page + 1) if n in pages and find_quote(quote, pages[n])]
            if near:
                counts["wrong_page"] += 1
                queue(path, val, "wrong_page", found_page=near[0])
            else:
                counts["quote_not_found"] += 1
                queue(path, val, "quote_not_found")
            return None
        if match in ("ocr", "fuzzy") and pg.get("method") != "ocr":
            queue(path, val, "inexact_quote", match=match)
        return match, pg.get("method"), confidence(rec, pg.get("method", "pdf_text"), match, None, False, cfg,
                                                   section="water_tests", map_sheet=page in sheets)

    for t in result.get(compact.SECTION, []):
        if any(len(row["cells"]) != len(t["columns"]) for row in t["rows"]):
            raise IngestError(f"{sid}: a compact water-test table row has a different number of cells than columns")
    new_tables, compact_rows = compact.store_tables(
        result.get(compact.SECTION, []), stored, check_row,
        lambda quote, cell: _contains(normalize(quote), normalize(cell)),
        queue, sid)
    grid = default_grid() if vgrid is None else (vgrid or None)
    navd88 = elevations.attach_navd88(new_sections, rec.get("year"), grid, cfg["vertical_datum"],
                                      cfg["confidence"]["inferred_factor"])

    # Which part of the document this result covers (packet blocks, see extract/packets.py).
    all_blocks = index["blocks"] if index else [str(n) for n in sorted(pages)]
    if result.get("packets") and index:
        covered = [b for name in result["packets"] for b in packet_blocks[name]]
    else:
        covered = list(all_blocks)
    whole_pages = {packets.block_page(b) for b in covered if not packets.is_part(b)}
    reread = _reread_info(result, packets.reread_index(index_path.parent))
    if reread:
        whole_pages |= set(reread["pages"])  # a re-read covers every part of its pages
    new_keys = {_vkey(f, v) for f, v in _walk_values(new_sections)}

    out_dir, review_dir = Path(out_dir), Path(review_dir)
    out_path = out_dir / f"{safe_id(sid)}.json"
    prev = _load_json(out_path, "extracted file") if out_path.exists() else {}

    def stale(field: str, val: dict) -> bool:
        """An earlier value re-read now: on a whole page this result covers, or the same quote."""
        return val.get("page") in whole_pages or _vkey(field, val) in new_keys

    merged, replaced = {}, []
    for key in SECTIONS:
        replaced += [{"section": key, "record": r} for r in (_prune(r, lambda f, v: not stale(f, v))
                                                               for r in prev.get(key, [])) if r is not None]
        kept = [r for r in (_prune(r, stale) for r in prev.get(key, [])) if r is not None]
        have = {_vkey(f, v) for f, v in _walk_values(kept)}
        fresh = [r for r in (_prune(r, lambda f, v: _vkey(f, v) in have) for r in new_sections[key]) if r is not None]
        merged[key] = kept + fresh
    # Compact tables are replaced whole: an earlier table goes when a row of it is on a page this result covers,
    # or when it is the same table (same caption and first row) read again.
    new_sig = {_table_sig(t) for t in new_tables}
    old_tables = [t for t in prev.get(compact.SECTION, [])
                  if not any(row[0] in whole_pages for row in t["rows"]) and _table_sig(t) not in new_sig]
    replaced += [{"section": compact.SECTION, "record": t} for t in prev.get(compact.SECTION, [])
                 if t not in old_tables]
    tables = old_tables + new_tables

    done = [b for b in all_blocks if b in set(prev.get("blocks_done") or []) | set(covered)]
    complete = set(all_blocks) <= set(done)
    history = (prev.get("ingests") or [])[-49:] + [{"at": _now(), "packets": result.get("packets", []),
                                                     "reader": result.get("reader"), **counts,
                                                     "review_items": len(review),
                                                     **({"reread": reread} if reread else {})}]
    out = {
        "source_id": sid,
        **{k: rec.get(k) for k in ("title", "citation", "year", "scale", "publisher", "kind")},
        "schema_version": result["schema_version"],
        "extracted_at": prev.get("extracted_at") or _now(),
        "updated_at": _now(),
        "reader": result.get("reader"),
        "packets": list(dict.fromkeys((prev.get("packets") or []) +
                                      [n for n in result.get("packets", []) if not reread or n not in reread["packets"]])),
        "blocks_done": done,
        "blocks_total": len(all_blocks),
        "complete": complete,
        "notes": _join_notes(prev.get("notes"), result.get("notes")),
        "files": [{k: f.get(k) for k in ("url", "via", "sha256", "pages", "first_page")} for f in doc.get("files", [])],
        "summary": _totals(merged),
        "ingests": history,
        **_history(prev, replaced, result, reread, whole_pages),
        **merged,
        **({compact.SECTION: tables} if tables else {}),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(dumps(out))

    qpath = review_dir / "queue.json"
    old = (_load_json(qpath, "review queue") if qpath.exists() else {}).get("items", [])
    items = [i for i in old if not (i.get("source_id") == sid and
                                    (i.get("page") not in pages or i.get("page") in whole_pages or
                                     (i.get("page"), normalize(i.get("quote") or "")) in
                                     {(k[1], k[2]) for k in new_keys}))] + review
    review_dir.mkdir(parents=True, exist_ok=True)
    qpath.write_text(json.dumps({"about": "Extracted values that need a human look (see review/README.md).",
                                 "count": len(items), "items": items}, indent=1, ensure_ascii=False) + "\n")

    # Human decisions on this document (data/review/decisions.json, review/decide.py) are applied again, so a
    # re-read neither brings a settled item back to the queue nor loses a correction.
    from review import decide
    decided = decide.apply(decisions_path=review_dir / "decisions.json", out_dir=out_dir, review_dir=review_dir,
                           text_dir=text_dir, catalog=catalog, lexicon=lexicon, write=True, source_ids={sid},
                           strict=False, grid=grid or False)
    if decided["files"]:
        out = _load_json(out_path, "extracted file")

    if complete:
        done_dir = Path(done_dir)
        done_dir.mkdir(parents=True, exist_ok=True)
        (done_dir / f"{safe_id(sid)}.json").write_text(json.dumps({"id": sid, "done_at": _now(),
                                                                   "summary": out["summary"]}, indent=1))
    return counts | {"decisions": {k: decided[k] for k in ("applied", "already", "unmatched", "errors", "settled")},
                     "navd88": navd88, "compact_rows": compact_rows, "review_items": len(review), "complete": complete, "blocks_done": len(done),
                     "blocks_total": len(all_blocks)}


SECTIONS = ("units", "observations", "structures", "groundwater", "references") + SUBSURFACE + labtests.TESTS


def _table_sig(t: dict) -> tuple:
    cap = (t.get("source_table") or {}).get("value")
    first = t["rows"][0] if t.get("rows") else [None, ""]
    return cap, first[0], normalize(first[1] or "")


def _one_line(x) -> bool:
    """Written on one line by dumps: a stored value (with what it holds), or a list with no object inside that is
    not a list of lists (a compact table's `rows` get one row per line)."""
    if isinstance(x, dict):
        return "source_id" in x and "extraction_method" in x and ("page" in x or "locator" in x)
    return (not all(isinstance(v, list) for v in x)
            and not any(isinstance(v, dict) or (isinstance(v, list) and not _one_line(v)) for v in x))


def _layout(x, depth: int) -> str:
    text = json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    if not isinstance(x, (dict, list)) or not x or len(text) <= LAYOUT_SHORT or _one_line(x):
        return text
    pad = "\n" + " " * (depth + 1)
    if isinstance(x, dict):
        body = ",".join(pad + json.dumps(k, ensure_ascii=False) + ":" + _layout(v, depth + 1) for k, v in x.items())
        return "{" + body + "\n" + " " * depth + "}"
    return "[" + ",".join(pad + _layout(v, depth + 1) for v in x) + "\n" + " " * depth + "]"


LAYOUT_SHORT = 120  # containers up to this many characters stay on one line


def dumps(doc: dict) -> str:
    """The data/extracted file layout: plain JSON, one stored value per line (compact inside), records and sections
    opened one field per line with a one-space indent per level; non-ASCII kept as text. Any JSON reader reads it;
    it is about a quarter smaller than `indent=1` and still diffs value by value (extract/README.md)."""
    return _layout(doc, 0) + "\n"


def _is_stored(x) -> bool:
    return isinstance(x, dict) and "source_id" in x and "quote" in x and "page" in x


def _walk_values(node, field: str = ""):
    """(field name, stored value) for every stored value under node."""
    if _is_stored(node):
        yield field, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _walk_values(v, k)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_values(v, field)


def _vkey(field: str, val: dict) -> tuple:
    return (field, val.get("page"), normalize(val.get("quote") or ""))


def _prune(node, drop):
    """Copy of a stored record without the values drop(field, value) rejects; None when no value is left."""
    def walk(n, field):
        if _is_stored(n):
            return None if drop(field, n) else n
        if isinstance(n, dict):
            out = {}
            for k, v in n.items():
                if isinstance(v, (dict, list)):
                    w = walk(v, k)
                    if w not in (None, [], {}):
                        out[k] = w
                else:
                    out[k] = v
            return out if any(isinstance(v, (dict, list)) for v in out.values()) else None
        if isinstance(n, list):
            items = [walk(x, field) for x in n]
            return [x for x in items if x not in (None, [], {})]
        return n
    return walk(node, "")


def _reread_info(result: dict, rereads: dict[str, dict]) -> dict | None:
    """What a re-read result covers (extract/reread.py): its packets, pages, reason, re-read queue ids and the
    chosen pages left out as blank."""
    names = [n for n in result.get("packets", []) if n in rereads]
    if not names:
        return None
    entries = [rereads[n] for n in names]
    return {"packets": names, "pages": sorted({pg for e in entries for pg in e["pages"]}),
            "reason": "; ".join(dict.fromkeys(e.get("reason") or "re-read" for e in entries)),
            "queue_ids": list(dict.fromkeys(q for e in entries for q in e.get("queue_ids", []))),
            **({"blank": blank} if (blank := sorted({pg for e in entries for pg in e.get("blank", [])})) else {})}


def _history(prev: dict, replaced: list[dict], result: dict, reread: dict | None, pages: set[int]) -> dict:
    """{"history": [...]}: the earlier values this ingest replaced, with the date and the reason; {} when none ever."""
    history = list(prev.get("history") or [])
    if replaced:
        names = result.get("packets", [])
        reason = reread["reason"] if reread else (f"re-ingest of {', '.join(names)}" if names else "re-ingest")
        history.append({"at": _now(), "reason": reason, "packets": names,
                        "pages": sorted(pages), "replaced": replaced})
    return {"history": history} if history else {}


def _join_notes(*notes: str | None) -> str | None:
    """Notes of all ingests, each line once."""
    lines = [ln for n in notes if n for ln in n.splitlines()]
    return "\n".join(dict.fromkeys(lines)) or None


def _totals(sections: dict) -> dict:
    vals = [v for _, v in _walk_values(sections)]
    tally = lambda key: {k: sum(v.get(key) == k for v in vals) for k in {v.get(key) for v in vals} if k}
    return {"stored": len(vals), "quote_match": tally("quote_match"), "verification": tally("verification"),
            "inferred": sum(bool(v.get("inferred")) for v in vals)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify and store a reading model's extraction for one document.")
    ap.add_argument("results", nargs="+", type=Path, help="result JSON file(s) for ONE document")
    ap.add_argument("--verify", type=Path, help="second-pass verify JSON")
    ap.add_argument("--plan-verify", action="store_true",
                    help="print the values the second pass must re-read (JSON) and exit")
    args = ap.parse_args(argv)
    try:
        if args.plan_verify:
            results = [_load_json(p, "result") for p in args.results]
            result = _combine(results)
            paths = verify_sample(result)
            checks = [{"path": p, **{k: schema.get_path(result, p)[k] for k in ("value", "page", "quote")}}
                      for p in paths]
            print(json.dumps({"source_id": result["source_id"], "checks": checks}, indent=1, ensure_ascii=False))
            return 0
        summary = ingest(args.results, verify_path=args.verify)
    except IngestError as err:
        print(f"ingest refused: {err}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
