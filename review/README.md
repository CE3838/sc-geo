# review

Tools for human review of extracted values, especially those flagged
`inferred=True` or with low confidence.

## Files to review

- `data/review/queue.json` -- values from document extraction (`extract/ingest.py`)
  that need a person. Each item gives `source_id`, `path` (where the value sits
  in the model's result, e.g. `observations[2].intervals[1].bottom`), the
  `value`, cited `page` and `quote`, and the `problem`:
  - `quote_not_found`: the quote is not on the cited page (value not stored);
  - `wrong_page`: the quote is on `found_page` instead (value not stored);
  - `inexact_quote`: the quote matched only loosely on a page with a real text
    layer (value stored);
  - `verify_disagree` / `verify_unclear`: the second reading pass disagreed or
    could not tell (value stored with lower confidence; `verify` holds the
    second pass's value and note).
  Re-ingesting a document replaces its items.
- `data/review/decisions.json` -- a person's decisions on queue items (below).
- `data/review/needs_access.json` -- catalog records with no legal open full
  text (metadata only), for library or interlibrary access. Written by
  `harvest/pdfs.py`.

## Decisions on queue items

`data/review/decisions.json` holds `{"about", "version", "items"}`; each
item is one decision on one value:

| Field | Meaning |
| --- | --- |
| `id` | assigned by `add` when not given |
| `source_id`, `problem`, `page`, `quote` | the queue item(s) it settles (all with this problem, page, quote and `value`) |
| `path` | the queue item's `path`; picks one value when several share page and quote |
| `extracted_path` | where the value sits in `data/extracted/<id>.json` (queue paths of test, unit, section and observation records count the reading result's records, which can differ); for `store`, where to put it (`rock_tests[3].rock_type`, or `rock_tests[+].rock_type` for a new record of `kind`) |
| `value` | the value as queued (filled in by `add`) |
| `action` | `keep` (accept the stored value), `correct` (`new_value`, optional `units`), `set_units` (`units`), `drop` (remove the stored value), `store` (`new_value`, `new_page`, `new_quote`; default the item's value, page and quote) |
| `inferred` | true when the person's value is an inference, not printed (default false) |
| `confidence` | optional; `correct`/`set_units` keep the stored confidence, `store` gets ingest's |
| `note` | the evidence (required) |
| `decided_by`, `decided_at` | `"user"` and the time, by default |

```sh
python -m review.decide list [--source ID] [--problem P] [--items]  # pending items, grouped by source, problem, field
python -m review.decide add batch.json                              # check decisions and append them (all or none)
python -m review.decide apply                                       # dry run: what would change
python -m review.decide apply --write                               # change data/extracted, take settled items off the queue
```

`add` refuses a decision with an unknown field, a missing note, no matching
queue item or stored value, or a match on more than one value (give `path`
or `extracted_path`). A `store` quote is checked against the cached page text
as ingest checks it; without cached text it is refused unless
`--no-quote-check` is given, and the value is then stored with `quote_match`
`not_checked`. `apply --write` writes nothing when any decision fails.

Applying keeps the provenance rules: a corrected, unit-added or stored value
is a StoredValue with `extraction_method` `"review"`, the person's `inferred`
flag, the decision in its `review` list (with the old value) and the earlier
value in the file's `history`; a kept value only gets the `review` note;
derived fields are recomputed (extract/renormalize.py). Applying twice
changes nothing. Every `python -m extract.ingest` applies the document's
decisions again, so a re-read never brings a settled item back to the queue
and never loses a correction. Compact water-test table cells take `keep` and
`drop` only.
