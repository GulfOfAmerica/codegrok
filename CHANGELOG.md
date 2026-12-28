# Changelog

All notable changes to CodeGrok are documented here.

## [Unreleased]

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
