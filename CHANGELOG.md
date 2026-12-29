# Changelog

All notable changes to CodeGrok are documented here.

## [Unreleased]

## [1.2.0] - 2026-12-28

### Added
- `POST /crossref` responses include a `count` field with the number of matching tags.
- Tests for exact cross-reference matching, BOM stripping, and the new error paths.
- CI now runs on Python 3.11, 3.12, and 3.13 and caches pip downloads.

### Fixed
- `POST /index` strips a leading UTF-8 byte-order mark, so search excerpts from BOM-prefixed files no longer start with an invisible U+FEFF character. Re-run `/index` to refresh an existing index.
- `POST /index` and `POST /search` return a clear error when `INDEX_DIR` points at a file instead of a directory, rather than a raw "File exists" message.
- `POST /generate` returns 409 when the project path exists as a file (previously 409 without `overwrite`, but a bare 500 with `"overwrite": true`).
- `POST /generate` returns a clear error when `SRC_ROOT` is a file, and filesystem failures while writing (permission denied, a file where a directory is needed) now return a JSON `detail` instead of a bare "Internal Server Error".

### Behavior changes
- `POST /crossref` now returns only ctags entries whose tag name exactly equals the requested symbol. Previously any tag line containing the symbol as a substring matched, so `foo` also returned `foobar` and tags in files whose path contained `foo`. Matching is case-sensitive.

## [1.1.0] - 2026-12-28

### Added
- `GET /stats`: indexed document count with breakdowns by language and extension.
- `offset` pagination parameter on `POST /search`.
- `X-Request-ID` response header (echoing a valid incoming value) and structured JSON request logging.
- `version` field in `GET /health`.
- `CHANGELOG.md`.

### Changed
- `POST /generate` now returns 409 Conflict when the target project directory already exists, unless `"overwrite": true` is passed. This prevents silently overwriting user edits.

## [1.0.0]

- `/health` endpoint, `/search` extension filter and line excerpts, `/generate` `dry_run`.
