import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from whoosh.fields import ID, TEXT, Schema
from whoosh.index import create_in, exists_in, open_dir
from whoosh.qparser import QueryParser

__version__ = "1.1.0"

app = FastAPI(
    title="CodeGrok API",
    description="Source code search and generation engine",
    version=__version__,
)

logger = logging.getLogger("codegrok")

# Configuration (resolved dynamically via helpers so env overrides work cleanly)
SRC_ROOT = os.getenv("SRC_ROOT", "/codegrok/src")
INDEX_DIR = os.getenv("INDEX_DIR", "/codegrok/index")
CTAGS_PATH = shutil.which("ctags") or shutil.which("universal-ctags") or "ctags"

MAX_INDEX_FILE_BYTES = 1_048_576  # 1 MiB cap per source file
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
EXT_FILTER_RE = re.compile(r"^\.?[A-Za-z0-9]{1,15}$")

LANGUAGE_BY_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".java": "java",
    ".html": "html",
    ".css": "css",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
}

# Whoosh schema for search
schema = Schema(
    path=ID(stored=True, unique=True),
    content=TEXT(stored=True),
    language=TEXT(stored=True),
)


def _get_src_root() -> Path:
    return Path(SRC_ROOT).resolve()


def _get_index_dir() -> Path:
    return Path(INDEX_DIR).resolve()


def _is_ctags_installed() -> bool:
    if os.path.isabs(CTAGS_PATH):
        return Path(CTAGS_PATH).is_file() and os.access(CTAGS_PATH, os.X_OK)
    return shutil.which(CTAGS_PATH) is not None


def _normalize_ext(ext: str | None) -> str | None:
    if ext is None:
        return None
    cleaned = ext.strip().lower()
    if not cleaned:
        return None
    if not EXT_FILTER_RE.match(cleaned):
        raise HTTPException(
            status_code=400,
            detail="Invalid file extension filter (use alphanumeric extension such as 'py' or '.py')",
        )
    return cleaned if cleaned.startswith(".") else f".{cleaned}"


def _extract_line_matches(content: str, query_text: str, max_matches: int = 5) -> list[dict[str, Any]]:
    """Return up to max_matches line excerpts matching any query token."""
    tokens = [tok.lower() for tok in re.findall(r"[A-Za-z0-9_]+", query_text) if tok]
    if not tokens:
        return []
    matches: list[dict[str, Any]] = []
    for line_no, line in enumerate(content.splitlines(), start=1):
        lower_line = line.lower()
        if any(tok in lower_line for tok in tokens):
            matches.append({"line": line_no, "text": line.strip()[:240]})
            if len(matches) >= max_matches:
                break
    return matches


def _check_index_dir(idx_dir: Path) -> None:
    """Reject an INDEX_DIR that exists but is not a directory."""
    if idx_dir.exists() and not idx_dir.is_dir():
        raise HTTPException(
            status_code=500,
            detail=f"Index path is not a directory: {idx_dir}. Point INDEX_DIR at a directory.",
        )


def ensure_index():
    """Lazily create or open the Whoosh search index."""
    idx_dir = _get_index_dir()
    _check_index_dir(idx_dir)
    idx_dir.mkdir(parents=True, exist_ok=True)
    if exists_in(str(idx_dir)):
        return open_dir(str(idx_dir))
    return create_in(str(idx_dir), schema)


def _resolve_within(base_dir: Path, *parts: str) -> Path:
    """Resolve a path and enforce strict containment inside base_dir."""
    resolved_base = base_dir.resolve()
    candidate = resolved_base.joinpath(*parts).resolve()
    if candidate == resolved_base or not candidate.is_relative_to(resolved_base):
        raise HTTPException(status_code=400, detail="Invalid path: escapes target directory")
    return candidate


class SearchQuery(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    limit: int = Field(default=10, ge=1, le=100)
    ext: str | None = Field(default=None, max_length=16)
    offset: int = Field(default=0, ge=0, le=10_000)


class CrossRefRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=256)


class ProjectGenerate(BaseModel):
    project_type: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=64)
    dry_run: bool = Field(default=False)
    overwrite: bool = Field(default=False)


TEMPLATES: dict[str, dict[str, dict[str, Any]]] = {
    "react-flask": {
        "frontend": {
            "path": "frontend",
            "files": {
                "src/App.js": (
                    "import React from 'react';\n"
                    "function App() {\n"
                    "  return <div>Welcome to __PROJECT_NAME__!</div>;\n"
                    "}\n"
                    "export default App;\n"
                ),
            },
        },
        "backend": {
            "path": "backend",
            "files": {
                "app.py": (
                    "import os\n"
                    "from flask import Flask\n\n"
                    "app = Flask(__name__)\n\n"
                    "@app.route('/')\n"
                    "def hello():\n"
                    "    return 'Hello from __PROJECT_NAME__!'\n\n"
                    "if __name__ == '__main__':\n"
                    "    app.run(debug=os.getenv('FLASK_DEBUG') == '1')\n"
                ),
            },
        },
    },
    "vue-express": {
        "frontend": {
            "path": "frontend",
            "files": {
                "src/App.vue": (
                    "<template>\n"
                    "  <div>Welcome to __PROJECT_NAME__!</div>\n"
                    "</template>\n"
                ),
            },
        },
        "backend": {
            "path": "backend",
            "files": {
                "server.js": (
                    "const express = require('express');\n"
                    "const app = express();\n"
                    "app.get('/', (_req, res) => res.send('Hello from __PROJECT_NAME__!'));\n"
                    "module.exports = app;\n"
                ),
            },
        },
    },
}


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """Attach a request id and emit a structured JSON access log line."""
    incoming = request.headers.get("x-request-id", "").strip()
    request_id = incoming if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", incoming) else uuid.uuid4().hex
    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        json.dumps(
            {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
            }
        )
    )
    return response


@app.get("/")
async def root():
    return {"message": "Welcome to CodeGrok! Use /search or /generate to get started."}


@app.get("/health")
def health_check() -> dict[str, Any]:
    """Report service status, indexed document count, and ctags availability."""
    idx_dir = _get_index_dir()
    indexed_documents = 0
    if idx_dir.is_dir() and exists_in(str(idx_dir)):
        ix = open_dir(str(idx_dir))
        with ix.searcher() as searcher:
            indexed_documents = searcher.doc_count()

    return {
        "status": "ok",
        "version": __version__,
        "indexed_documents": indexed_documents,
        "ctags_installed": _is_ctags_installed(),
        "supported_project_types": sorted(TEMPLATES.keys()),
    }


@app.post("/search")
def search_code(query: SearchQuery) -> list[dict[str, Any]]:
    """Search indexed code files with optional extension filter and line excerpts."""
    cleaned = query.query.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Search query must not be blank")
    ext_filter = _normalize_ext(query.ext)

    try:
        ix = ensure_index()
        with ix.searcher() as searcher:
            q = QueryParser("content", ix.schema).parse(cleaned)
            fetch_limit = None if (ext_filter or query.offset) else query.limit
            skipped = 0
            results = searcher.search(q, limit=fetch_limit)
            hits: list[dict[str, Any]] = []
            for hit in results:
                hit_path = hit["path"]
                if ext_filter and Path(hit_path).suffix.lower() != ext_filter:
                    continue
                if skipped < query.offset:
                    skipped += 1
                    continue
                content = hit.get("content", "")
                hits.append(
                    {
                        "path": hit_path,
                        "language": hit["language"],
                        "score": round(float(hit.score or 0.0), 4),
                        "snippet": hit.highlights("content"),
                        "matches": _extract_line_matches(content, cleaned),
                    }
                )
                if len(hits) >= query.limit:
                    break
            return hits
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Search failed: {exc}") from exc


@app.get("/stats")
def index_stats() -> dict[str, Any]:
    """Summarize the index: document count and a breakdown by language and extension."""
    idx_dir = _get_index_dir()
    by_language: dict[str, int] = {}
    by_extension: dict[str, int] = {}
    total = 0
    if idx_dir.is_dir() and exists_in(str(idx_dir)):
        ix = open_dir(str(idx_dir))
        with ix.searcher() as searcher:
            for fields in searcher.all_stored_fields():
                total += 1
                lang = fields.get("language", "unknown")
                by_language[lang] = by_language.get(lang, 0) + 1
                ext = Path(fields.get("path", "")).suffix.lower() or "(none)"
                by_extension[ext] = by_extension.get(ext, 0) + 1
    return {
        "indexed_documents": total,
        "by_language": dict(sorted(by_language.items())),
        "by_extension": dict(sorted(by_extension.items())),
    }


@app.post("/index")
def index_project():
    """Index all supported source files in SRC_ROOT."""
    src_root = _get_src_root()
    if not src_root.is_dir():
        raise HTTPException(status_code=404, detail=f"Source root not found: {src_root}")

    try:
        idx_dir = _get_index_dir()
        _check_index_dir(idx_dir)
        idx_dir.mkdir(parents=True, exist_ok=True)
        ix = create_in(str(idx_dir), schema)
        writer = ix.writer()
        indexed_count = 0

        for root, dirs, files in os.walk(src_root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for file in files:
                file_path = Path(root) / file
                language = LANGUAGE_BY_EXT.get(file_path.suffix.lower())
                if not language:
                    continue
                try:
                    if file_path.stat().st_size > MAX_INDEX_FILE_BYTES:
                        continue
                    content = file_path.read_text(encoding="utf-8-sig", errors="ignore")
                except OSError:
                    continue
                writer.add_document(
                    path=str(file_path),
                    content=content,
                    language=language,
                )
                indexed_count += 1

        writer.commit()
        return {
            "message": f"Indexed {src_root} successfully",
            "indexed_files": indexed_count,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Indexing failed: {exc}") from exc


@app.post("/crossref")
def cross_reference(req: CrossRefRequest):
    """Find references to a symbol using Universal Ctags."""
    symbol = req.symbol.strip()
    if not symbol:
        raise HTTPException(status_code=400, detail="Symbol must not be blank")

    src_root = _get_src_root()
    if not src_root.is_dir():
        raise HTTPException(status_code=404, detail=f"Source root not found: {src_root}")

    cmd = [CTAGS_PATH, "-R", "--fields=+n", "--output-format=json", str(src_root)]
    try:
        result = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"ctags binary not found ({CTAGS_PATH})",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="Cross-reference timed out") from exc

    if result.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail=f"ctags failed with exit code {result.returncode}",
        )

    tags: list[str] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            tag = json.loads(line)
        except ValueError:
            continue
        if isinstance(tag, dict) and tag.get("name") == symbol:
            tags.append(line)
    return {"symbol": symbol, "references": tags, "count": len(tags)}


@app.post("/generate")
async def generate_project(project: ProjectGenerate):
    """Generate a new full-stack project scaffold under SRC_ROOT (or preview with dry_run=True)."""
    template = TEMPLATES.get(project.project_type)
    if not template:
        raise HTTPException(status_code=400, detail="Unsupported project type")

    if not PROJECT_NAME_RE.match(project.name):
        raise HTTPException(
            status_code=400,
            detail="Invalid project name (use 1-64 alphanumeric, dot, underscore, or hyphen characters)",
        )

    src_root = _get_src_root()
    if src_root.exists() and not src_root.is_dir():
        raise HTTPException(
            status_code=500,
            detail=f"Source root is not a directory: {src_root}. Point SRC_ROOT at a directory.",
        )
    project_dir = _resolve_within(src_root, project.name)

    planned: list[tuple[str, Path, str]] = []
    for component in (template["frontend"], template["backend"]):
        comp_dir = _resolve_within(project_dir, component["path"])
        for rel_file_path, content in component["files"].items():
            full_file_path = _resolve_within(comp_dir, rel_file_path)
            rendered = content.replace("__PROJECT_NAME__", project.name)
            rel_to_project = f"{component['path']}/{rel_file_path}"
            planned.append((rel_to_project, full_file_path, rendered))

    if project.dry_run:
        return {
            "dry_run": True,
            "message": f"Dry run: planned {len(planned)} files for {project.name} ({project.project_type})",
            "project_dir": str(project_dir),
            "files": [rel for rel, _, _ in planned],
            "previews": {rel: rendered for rel, _, rendered in planned},
        }

    if project_dir.exists() and not project_dir.is_dir():
        raise HTTPException(
            status_code=409,
            detail=f"Project path exists and is not a directory: {project_dir}. Choose a different name.",
        )

    if project_dir.exists() and not project.overwrite:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Project directory already exists: {project_dir}. "
                "Pass overwrite=true to replace generated files, or use dry_run=true to preview."
            ),
        )

    created_files: list[str] = []
    try:
        src_root.mkdir(parents=True, exist_ok=True)
        project_dir.mkdir(parents=True, exist_ok=True)
        for _, full_file_path, rendered in planned:
            full_file_path.parent.mkdir(parents=True, exist_ok=True)
            full_file_path.write_text(rendered, encoding="utf-8")
            created_files.append(str(full_file_path))
    except OSError as exc:
        reason = exc.strerror or str(exc)
        where = f" ({exc.filename})" if exc.filename else ""
        raise HTTPException(
            status_code=500,
            detail=f"Could not write generated project {project.name}: {reason}{where}",
        ) from exc

    return {
        "dry_run": False,
        "message": f"Generated {project.name} at {project_dir}",
        "files": created_files,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
