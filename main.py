import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from whoosh.fields import ID, TEXT, Schema
from whoosh.index import create_in, exists_in, open_dir
from whoosh.qparser import QueryParser

app = FastAPI(title="CodeGrok API", description="Source code search and generation engine")

# Configuration (resolved dynamically via helpers so env overrides work cleanly)
SRC_ROOT = os.getenv("SRC_ROOT", "/codegrok/src")
INDEX_DIR = os.getenv("INDEX_DIR", "/codegrok/index")
CTAGS_PATH = shutil.which("ctags") or shutil.which("universal-ctags") or "ctags"

MAX_INDEX_FILE_BYTES = 1_048_576  # 1 MiB cap per source file
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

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


def ensure_index():
    """Lazily create or open the Whoosh search index."""
    idx_dir = _get_index_dir()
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


class CrossRefRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=256)


class ProjectGenerate(BaseModel):
    project_type: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=64)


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


@app.get("/")
async def root():
    return {"message": "Welcome to CodeGrok! Use /search or /generate to get started."}


@app.post("/search")
def search_code(query: SearchQuery) -> list[dict[str, str]]:
    """Search indexed code files for a query string."""
    cleaned = query.query.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Search query must not be blank")
    try:
        ix = ensure_index()
        with ix.searcher() as searcher:
            q = QueryParser("content", ix.schema).parse(cleaned)
            results = searcher.search(q, limit=query.limit)
            return [
                {
                    "path": hit["path"],
                    "language": hit["language"],
                    "snippet": hit.highlights("content"),
                }
                for hit in results
            ]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Search failed: {exc}") from exc


@app.post("/index")
def index_project():
    """Index all supported source files in SRC_ROOT."""
    src_root = _get_src_root()
    if not src_root.is_dir():
        raise HTTPException(status_code=404, detail=f"Source root not found: {src_root}")

    try:
        idx_dir = _get_index_dir()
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
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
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

    tags = [line for line in result.stdout.splitlines() if symbol in line]
    return {"symbol": symbol, "references": tags}


@app.post("/generate")
async def generate_project(project: ProjectGenerate):
    """Generate a new full-stack project scaffold under SRC_ROOT."""
    template = TEMPLATES.get(project.project_type)
    if not template:
        raise HTTPException(status_code=400, detail="Unsupported project type")

    if not PROJECT_NAME_RE.match(project.name):
        raise HTTPException(
            status_code=400,
            detail="Invalid project name (use 1-64 alphanumeric, dot, underscore, or hyphen characters)",
        )

    src_root = _get_src_root()
    src_root.mkdir(parents=True, exist_ok=True)
    project_dir = _resolve_within(src_root, project.name)
    project_dir.mkdir(parents=True, exist_ok=True)

    created_files: list[str] = []
    for component in (template["frontend"], template["backend"]):
        comp_dir = _resolve_within(project_dir, component["path"])
        comp_dir.mkdir(parents=True, exist_ok=True)
        for rel_file_path, content in component["files"].items():
            full_file_path = _resolve_within(comp_dir, rel_file_path)
            full_file_path.parent.mkdir(parents=True, exist_ok=True)
            rendered = content.replace("__PROJECT_NAME__", project.name)
            full_file_path.write_text(rendered, encoding="utf-8")
            created_files.append(str(full_file_path))

    return {
        "message": f"Generated {project.name} at {project_dir}",
        "files": created_files,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
