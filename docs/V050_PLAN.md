# v0.5.0 implementation contract

User-approved objective (2026-10-19): MinerU supplies the full first draft;
local layout cleanup and anomaly detection cover the book; only nominated
problems receive targeted visual review; exact source edits precede EPUB
packaging and local integrity checks. Sample unflagged pages and expand review
when a systemic problem is found. Plausible unflagged name, number and similar
glyph errors are an accepted residual risk. No mandatory full-page external
single/double transcription. Any material cost increase with unclear benefit
requires a concrete cost/benefit proposal and user approval first.

## Baselines and boundaries

- v0.3.2: Git commit `f066394`; private archive under
  `runs/v050-20261019/baselines/`.
- v0.4.0: current uncommitted source snapshot in that same private directory;
  original inputs, historical evidence and accepted books remain unchanged.
- New production package: `engine/v050/`. Legacy observation/authorization
  protocols are reference material, not admission requirements for the new path.
- Pilot and book excerpts stay under ignored `runs/v050-20261019/`.
- Initial comparison is offline. A small live pilot may use explicitly bounded
  requests; no full-book model run is implicit in refactoring authorization.

## Shared implementation interfaces

Use plain serializable dictionaries with zero-based physical `page` and
normalized `bbox`. `document.load_document(folder, pdf=None)` returns:
`{document_id, input_digest, pdf, input_folder, assets_root, markdown, blocks,
page_count, warnings}`. Each block has `source_id`, `page`, `order`, `kind`,
`text`, `bbox`, `level`, `continues_prev`, `raw`; `text` is flattened MinerU
content with inline representation preserved. Original dictionaries are immutable
inputs by convention; derived state uses copies and a deterministic operation log.

`local.prepare(document)` returns `{blocks, issues, operations, stats}`. Derived
blocks additionally have `role`, `level`, `join_previous`, `omitted` (always with
a recorded reason); no substantive glyph rewrite is permitted in local cleanup.
Issue shape: `{issue_id, kind, page, source_ids, severity, reason}`. Boundaries
refer to both sources. Unknown structures remain visible and flagged.

`paragraphs.inherit(document, prepared, protected_join_sources=())` retains
eligible source-Markdown paragraph relations through exact full-text pairs,
real Markdown paragraph boundaries and structural barriers. Long sources must
anchor uniquely; a short neighbor must match in full immediately beside a unique
long anchor, without skipping content or conflicting with another location. Explicit reviewed
join/break decisions take precedence; no accepted output is used as ground truth.
The exact whitespace separator is retained so English words are not split or
accidentally concatenated by a new formatting heuristic.

`review` owns explicit request budgets, per-unit checkpoints, a short targeted
prompt, original-image context and strict response validation. Each decision
must name the exact source and original literal; rejected, uncertain and skipped
work stays distinguishable. Never instantiate a network client in offline mode.
Stable cache keys include input, task, model, prompt/schema and local content.
Usage and elapsed time include failed attempts; unknown usage is not zero.

Root agent owns document ingestion, runner/export, CLI and integration. Local
agent owns `local.py` and matching tests. Review agent owns `review.py` and
matching tests. Pilot agent owns private pilot selection and visual comparison.

## Acceptance

- Real sampled originals versus MinerU, local-first output and v0.4.0 baseline;
  report character issues separately from layout, note and navigation issues.
- Include deterministic random unflagged pages and a held-out subset.
- Test actual interruption/resume: completed paid units must not be called again.
- Test precise edits, invalid response rejection, budgets and local-only execution.
- Validate actual Markdown/EPUB content, notes, navigation and image resources.
- No claim of measured savings, unchanged quality or complete v0.5.0 until the
  corresponding measurements and delivered outputs exist.
