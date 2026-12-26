"""A derived NAVD88 value next to every stored elevation whose datum can be resolved.

Elevations are: observation `elevation`, interval `top`/`bottom` when the
observation's `depth_reference` is "elevation", surface `elevation`,
groundwater `head` (unless given relative to land surface), and a section's
`units_along` `top_elevation`/`base_elevation`. The datum comes from the
record's `datum` value (a section's for its units), else from the elevation's
own text ("42 ft above NAVD 88"), for a head also from its units ("ft above msl"), else it is not stated.
A groundwater head is converted only when it is an elevation with a stated datum: one whose text or units
give it as a depth (below or above land surface, below a measuring point, depth to water) is not an
elevation and gets no `navd88`, and neither does one with no datum stated. The location for the
NGVD29 grid is the record's `location` (or `coordinates`) as converted by
model/coords.py; for a section, the midpoint of its two ends. A surface or groundwater head with no location
of its own that names a well or boring by its `observation` label takes the location of the one observation of
the same result with that label (compared without case, spaces or dashes, as merge.site_tests.site_key does);
its conversion says so (`location_from` "observation <label> (linked by label)", `location_inferred`, and an
assumption). A label that matches no observation, or more than one, gives no location: nothing is guessed.

Each conversion is its own StoredValue under `navd88` (extraction_method
"datum_conversion", inferred=True, the elevation's page, confidence times the
inference factor and, when approximate, `approximate_factor`). The value as read
is never changed. Contour labels have no location and are not converted.
"""

from __future__ import annotations

import re
from collections import Counter

from extract import patterns
from merge.site_tests import site_key
from model import vdatum
from model.provenance import ExtractionMethod, StoredValue

KEY = "navd88"
DEPTH = "depth, not an elevation"
NO_DATUM = "head with no datum stated; not converted"
_DEPTH_WORDS = re.compile(
    r"(?i)\b(?:land|ground)[-\s]*(?:surface|level)\b|\bl\.?s\.?d\.?(?!\w)|\bb\.?l\.?s\.?(?!\w)"
    r"|\bmeasuring[-\s]*point\b|\bm\.?p\.?(?!\w)|\btop\s+of\s+casing\b|\btoc\b|\bdepth\b|\bto\s+water\b")


def is_depth(entry: dict) -> bool:
    """True when a reading's text or units give it relative to land surface or a measuring point, or as a depth."""
    return any(isinstance(x, str) and _DEPTH_WORDS.search(x) for x in (entry.get("value"), entry.get("units")))


def _coords(node) -> tuple[float, float] | None:
    for key in ("coordinates", "location"):
        v = (node or {}).get(key)
        d = v.get("derived_coordinates") if isinstance(v, dict) else None
        if d:
            return d["value"]["lat"], d["value"]["lon"]
    return None


def _linked(sections: dict, stats: dict):
    """A function rec -> (location, label) from the observation that rec's `observation` label names, or None."""
    by_label: dict[str, list[dict]] = {}
    for o in sections.get("observations", []):
        key = site_key((o.get("label") or {}).get("value"))
        if key:
            by_label.setdefault(key, []).append(o)

    def find(rec):
        label = (rec.get("observation") or {}).get("value") if isinstance(rec.get("observation"), dict) else None
        key = site_key(label)
        if not key:
            return None
        matches = by_label.get(key, [])
        why = None
        if not matches:
            why = "no observation with this label"
        elif len(matches) > 1:
            why = f"label shared by {len(matches)} observations; not guessed"
        elif _coords(matches[0]) is None:
            why = "linked observation has no location"
        if why:
            stats["skipped_links"][why] += 1
            return None
        return _coords(matches[0]), matches[0]["label"]["value"]
    return find


def _datum(record: dict, entry: dict, parent_datum: dict | None = None,
           use_units: bool = False) -> tuple[str | None, str, int | None]:
    """(datum key, where it came from, page of the datum value); use_units also reads the units (heads)."""
    for d, where in ((record.get("datum"), "datum field"), (parent_datum, "section datum")):
        if isinstance(d, dict) and "value" in d:
            return d.get("normalized") or patterns.vertical_datum(d["value"]) or "unrecognized", where, d.get("page")
    for key, where in (("value", "value text"), ("units", "units"))[:2 if use_units else 1]:
        found = patterns.vertical_datum(entry.get(key)) if isinstance(entry.get(key), str) else None
        if found:
            return found, where, entry.get("page")
    return None, "not stated", None


def _clear(node) -> None:
    if isinstance(node, dict):
        node.pop(KEY, None)
        for v in node.values():
            _clear(v)
    elif isinstance(node, list):
        for v in node:
            _clear(v)


def attach_navd88(sections: dict, year: int | None, grid, cfg: dict, inferred_factor: float = 0.8) -> dict:
    """Add (or refresh) `navd88` on every elevation in the stored sections; returns counts."""
    _clear(sections)
    stats = {"converted": 0, "skipped": Counter(), "location_from_observation": 0, "skipped_links": Counter()}
    link = _linked(sections, stats)

    def convert(entry, record, location, location_from, parent_datum=None, linked_label=None, head=False):
        if not isinstance(entry, dict) or "value" not in entry:
            return
        if isinstance(entry.get("normalized"), dict) and entry["normalized"].get("relative_to"):
            stats["skipped"]["relative to land surface; no elevation datum"] += 1
            return
        if head and is_depth(entry):
            stats["skipped"][DEPTH] += 1
            return
        ft = patterns.elevation_ft(entry["value"], default_unit=entry.get("units"))
        if ft is None:
            stats["skipped"]["elevation not readable as a number with units"] += 1
            return
        datum, datum_from, datum_page = _datum(record, entry, parent_datum, use_units=head)
        if head and datum in (None, "unknown"):
            stats["skipped"][NO_DATUM] += 1
            return
        lat, lon = location if location else (None, None)
        res, why = vdatum.to_navd88(ft, datum, lat, lon, year, grid, cfg)
        if res is None:
            stats["skipped"][why] += 1
            return
        used_location = bool(location) and res["from_datum"] == "NGVD29" and grid is not None
        if used_location and linked_label is not None:
            res["assumptions"].append(f"location of observation {linked_label} (linked by label) used; inferred")
            stats["location_from_observation"] += 1
        base = (entry.get("agreement") or {}).get("confidence_before", entry["confidence"])  # not a boosted value
        conf = base * inferred_factor * (cfg.get("approximate_factor", 0.9) if res["approximate"] else 1)
        sv = StoredValue(value={"min_ft": res["min_ft"], "max_ft": res["max_ft"]}, source_id=entry["source_id"],
                         page=entry["page"], extraction_method=ExtractionMethod.DATUM_CONVERSION,
                         confidence=round(min(1.0, conf), 3), inferred=True, locator=entry.get("locator"))
        entry[KEY] = sv.to_dict() | {k: res[k] for k in ("from_datum", "shift_ft", "conversion", "approximate",
                                                          "assumptions")} | {
            "datum_from": datum_from, "datum_page": datum_page,
            "location_from": location_from if used_location else None}
        if used_location and linked_label is not None:
            entry[KEY]["location_inferred"] = True
        stats["converted"] += 1

    def convert_linked(entry, rec, head=False):
        here = _coords(rec)
        if here or not isinstance(entry, dict) or "value" not in entry or (head and is_depth(entry)):
            convert(entry, rec, here, "location", head=head)
            return
        found = link(rec)
        if found is None:
            convert(entry, rec, None, "location", head=head)
        else:
            convert(entry, rec, found[0], f"observation {found[1]} (linked by label)", linked_label=found[1],
                    head=head)

    for rec in sections.get("observations", []):
        here = _coords(rec)
        convert(rec.get("elevation"), rec, here, "location")
        ref = rec.get("depth_reference")
        if isinstance(ref, dict) and ref.get("value") == "elevation":
            for iv in rec.get("intervals", []):
                for key in ("top", "bottom"):
                    convert(iv.get(key), rec, here, "location")
    for rec in sections.get("surfaces", []):
        convert_linked(rec.get("elevation"), rec)
    for rec in sections.get("groundwater", []):
        convert_linked(rec.get("head"), rec, head=True)
    for rec in sections.get("sections", []):
        ends = [_coords(rec.get(k)) for k in ("start", "end")]
        mid = None
        if all(ends):
            mid = ((ends[0][0] + ends[1][0]) / 2, (ends[0][1] + ends[1][1]) / 2)
        for u in rec.get("units_along", []):
            for key in ("top_elevation", "base_elevation"):
                convert(u.get(key), {}, mid, "section ends (midpoint)", rec.get("datum"))
    stats["skipped"] = dict(stats["skipped"])
    stats["skipped_links"] = dict(stats["skipped_links"])
    return stats
