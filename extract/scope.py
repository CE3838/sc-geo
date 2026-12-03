"""Page scope of catalog records that are one chapter or note of a multi-paper volume.

Some catalog records are one paper of a USGS volume whose only PDF is the
whole volume. config/catalog_scope.json lists, per catalog id, the PDF pages
that belong to the record:

    {"ngmdb:74347": {"url": "https://pubs.usgs.gov/pp/1367/report.pdf",
                     "pdf_pages": [163, 237], "extra_pages": [], "note": "Chapter D ..."}}

`pdf_pages` is an inclusive range of pages of the file at `url`;
`extra_pages` adds single pages (for example the record's cited references
printed after the next paper starts). The scope applies only when the
record's text came from that file, so a record later resolved to its own
chapter PDF is read whole. Packets hold only the scoped pages, progress
counts only them, and ingest refuses values citing any other page.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "catalog_scope.json"


def load(path: Path = CONFIG_PATH) -> dict[str, dict]:
    """{catalog id: scope entry}; keys starting with '_' are comments."""
    try:
        data = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}
    return {k: v for k, v in data.items() if not k.startswith("_")}


def _bare(url: str | None) -> str:
    return re.sub(r"^[a-z]+://", "", (url or "").strip().lower()).rstrip("/")


def pages(entry: dict, doc: dict) -> set[int] | None:
    """Document page numbers in the entry's scope, or None when the document is not the scoped file."""
    offset = 0
    if entry.get("url"):
        match = [f for f in doc.get("files", []) if _bare(f.get("url")) == _bare(entry["url"])]
        if not match:
            return None
        offset = match[0]["first_page"] - 1
    first, last = entry["pdf_pages"]
    wanted = set(range(first, last + 1)) | set(entry.get("extra_pages") or [])
    return {p + offset for p in wanted}


def for_record(record_id: str, doc: dict, scopes: dict[str, dict] | None = None) -> dict | None:
    """The record's scope as stored in a packet index ({"pages": [...], **entry}), or None."""
    scopes = load() if scopes is None else scopes
    entry = scopes.get(record_id)
    if not entry:
        return None
    allowed = pages(entry, doc)
    if allowed is None:
        return None
    return {"pages": sorted(allowed), **entry}


def describe(page_list: list[int]) -> str:
    """'3-5, 7' for [3, 4, 5, 7]."""
    runs: list[list[int]] = []
    for p in sorted(page_list):
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    return ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in runs)


CATALOG_PATH = ROOT / "data" / "catalog" / "sc_catalog.json"
_PAGE_RANGE = re.compile(r"\[p\.\s*([^\]]+)\]")
_CHAPTER_TITLE = re.compile(r"\bchapter\b", re.I)
# A chapter letter after a report number ("Bulletin 1422-A"); map sheets ("Map I-1251-A", "MF-1287-A") are not chapters.
_REPORT_SERIES = re.compile(r"^(Bulletin|Professional Paper|Water-Supply Paper|Circular)\s+\d+-[A-Z]\b")


def unscoped_chapters(catalog: list[dict], scopes: dict[str, dict] | None = None) -> list[tuple[str, list[str]]]:
    """Online catalog records that look like one chapter or note of a volume but have no scope entry.

    Signals: the title says "chapter"; the citation gives a page range ("[p. A68]");
    several records share one series key or one PDF URL. A chapter letter in a
    report series ("Bulletin 1422-A") is shown as a reason but does not list a
    record alone, since most lettered chapters have their own PDF.
    Returns [(record id, [reasons])] in catalog order.
    """
    scopes = load() if scopes is None else scopes
    keys: dict[str, int] = {}
    pdfs: dict[str, int] = {}
    for r in catalog:
        if r.get("series_key"):
            keys[r["series_key"]] = keys.get(r["series_key"], 0) + 1
        for u in set((r.get("availability") or {}).get("pdf") or []):
            pdfs[_bare(u)] = pdfs.get(_bare(u), 0) + 1
    out = []
    for r in catalog:
        avail = r.get("availability") or {}
        if r["id"] in scopes or not avail.get("online"):
            continue
        reasons = []
        if _CHAPTER_TITLE.search(r.get("title") or ""):
            reasons.append("title says chapter")
        m = _PAGE_RANGE.search(r.get("citation") or "")
        if m:
            reasons.append(f"page range in citation (p. {m.group(1).strip()})")
        if keys.get(r.get("series_key") or "", 0) > 1:
            reasons.append(f"volume shared by {keys[r['series_key']]} records ({r['series_key']})")
        for u in sorted(set(avail.get("pdf") or [])):
            if pdfs[_bare(u)] > 1:
                reasons.append(f"PDF shared by {pdfs[_bare(u)]} records ({u})")
        if reasons and _REPORT_SERIES.search(r.get("series") or ""):
            reasons.append("chapter letter in series")
        if reasons:
            out.append((r["id"], reasons))
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m extract.scope", description=__doc__.splitlines()[0])
    ap.add_argument("--unscoped", action="store_true",
                    help="list online catalog records that look like one chapter of a volume but have no scope entry")
    args = ap.parse_args(argv)
    if not args.unscoped:
        ap.print_help()
        return 0
    catalog = json.loads(CATALOG_PATH.read_text())
    by_id = {r["id"]: r for r in catalog}
    found = unscoped_chapters(catalog)
    for rid, reasons in found:
        r = by_id[rid]
        print(f"{rid}  {r.get('series') or '-'}  {(r.get('title') or '')[:70]}")
        for why in reasons:
            print(f"    {why}")
    print(f"{len(found)} unscoped record(s); check each against the volume's page text before adding it to "
          f"config/catalog_scope.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
