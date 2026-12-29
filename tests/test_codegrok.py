import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import main


def _client(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    idx_dir = tmp_path / "index"
    src_dir.mkdir()
    monkeypatch.setattr(main, "SRC_ROOT", str(src_dir))
    monkeypatch.setattr(main, "INDEX_DIR", str(idx_dir))
    return TestClient(main.app), src_dir, idx_dir


def test_root_endpoint(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    res = client.get("/")
    assert res.status_code == 200
    assert "CodeGrok" in res.json()["message"]


def test_health_before_and_after_index(tmp_path, monkeypatch):
    client, src_dir, idx_dir = _client(tmp_path, monkeypatch)

    with patch("main._is_ctags_installed", return_value=False):
        res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["indexed_documents"] == 0
    assert body["ctags_installed"] is False
    assert "react-flask" in body["supported_project_types"]
    assert "vue-express" in body["supported_project_types"]
    assert not idx_dir.exists()

    (src_dir / "alpha.py").write_text("def alpha(): return 1\n", encoding="utf-8")
    (src_dir / "beta.js").write_text("function beta() { return 2; }\n", encoding="utf-8")
    assert client.post("/index").status_code == 200

    with patch("main._is_ctags_installed", return_value=True):
        res_after = client.get("/health")
    assert res_after.status_code == 200
    assert res_after.json()["indexed_documents"] == 2
    assert res_after.json()["ctags_installed"] is True


def test_index_skips_ignored_dirs_and_unsupported_extensions(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "good.py").write_text("def keep_me(): pass\n", encoding="utf-8")
    (src_dir / "notes.txt").write_text("keep_me in txt\n", encoding="utf-8")
    ignored = src_dir / "node_modules"
    ignored.mkdir()
    (ignored / "dep.js").write_text("function keep_me() {}\n", encoding="utf-8")

    res = client.post("/index")
    assert res.status_code == 200
    assert res.json()["indexed_files"] == 1


def test_index_missing_src_root_returns_404(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    src_dir.rmdir()
    res = client.post("/index")
    assert res.status_code == 404


def test_index_and_search_with_scores_and_line_matches(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "hello.py").write_text(
        "# header\ndef greet_world():\n    return 'hello codegrok'\n",
        encoding="utf-8",
    )

    idx_res = client.post("/index")
    assert idx_res.status_code == 200
    assert idx_res.json()["indexed_files"] == 1

    search_res = client.post("/search", json={"query": "greet_world", "limit": 5})
    assert search_res.status_code == 200
    hits = search_res.json()
    assert len(hits) == 1
    assert hits[0]["language"] == "python"
    assert hits[0]["path"].endswith("hello.py")
    assert isinstance(hits[0]["score"], float) and hits[0]["score"] > 0
    assert hits[0]["matches"] == [{"line": 2, "text": "def greet_world():"}]


def test_search_ext_filter_with_and_without_dot(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "mod.py").write_text("def shared_token(): pass\n", encoding="utf-8")
    (src_dir / "mod.js").write_text("function shared_token() {}\n", encoding="utf-8")
    (src_dir / "mod.go").write_text("func shared_token() {}\n", encoding="utf-8")
    assert client.post("/index").status_code == 200

    res_py = client.post("/search", json={"query": "shared_token", "ext": "py", "limit": 10})
    assert res_py.status_code == 200
    assert [Path(h["path"]).name for h in res_py.json()] == ["mod.py"]

    res_js = client.post("/search", json={"query": "shared_token", "ext": ".JS", "limit": 10})
    assert res_js.status_code == 200
    assert [Path(h["path"]).name for h in res_js.json()] == ["mod.js"]

    res_none = client.post("/search", json={"query": "shared_token", "ext": ".rs", "limit": 10})
    assert res_none.status_code == 200
    assert res_none.json() == []


def test_search_rejects_invalid_ext_blank_query_and_limit_bounds(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)

    assert client.post("/search", json={"query": "   "}).status_code == 400
    assert client.post("/search", json={"query": "foo", "ext": "../py"}).status_code == 400
    assert client.post("/search", json={"query": "foo", "ext": "..py"}).status_code == 400
    assert client.post("/search", json={"query": "foo", "limit": 0}).status_code == 422
    assert client.post("/search", json={"query": "foo", "limit": 101}).status_code == 422


def test_search_respects_limit(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    for i in range(4):
        (src_dir / f"file_{i}.py").write_text("def common_symbol(): return 1\n", encoding="utf-8")
    assert client.post("/index").status_code == 200

    res = client.post("/search", json={"query": "common_symbol", "limit": 2})
    assert res.status_code == 200
    assert len(res.json()) == 2


def test_generate_react_flask_creates_nested_files(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    res = client.post("/generate", json={"project_type": "react-flask", "name": "demo-app"})
    assert res.status_code == 200
    data = res.json()
    assert data["dry_run"] is False
    assert len(data["files"]) == 2

    app_js = (src_dir / "demo-app" / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    app_py = (src_dir / "demo-app" / "backend" / "app.py").read_text(encoding="utf-8")
    assert "Welcome to demo-app!" in app_js
    assert "Hello from demo-app!" in app_py
    assert "debug=True" not in app_py


def test_generate_vue_express_template(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    res = client.post("/generate", json={"project_type": "vue-express", "name": "vue_demo"})
    assert res.status_code == 200
    assert res.json()["dry_run"] is False

    app_vue = (src_dir / "vue_demo" / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    server_js = (src_dir / "vue_demo" / "backend" / "server.js").read_text(encoding="utf-8")
    assert "Welcome to vue_demo!" in app_vue
    assert "Hello from vue_demo!" in server_js


def test_generate_dry_run_react_flask_writes_nothing(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    res = client.post(
        "/generate",
        json={"project_type": "react-flask", "name": "preview-app", "dry_run": True},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["dry_run"] is True
    assert data["files"] == ["frontend/src/App.js", "backend/app.py"]
    assert "Welcome to preview-app!" in data["previews"]["frontend/src/App.js"]
    assert "Hello from preview-app!" in data["previews"]["backend/app.py"]
    assert not (src_dir / "preview-app").exists()


def test_generate_dry_run_vue_express_writes_nothing(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    res = client.post(
        "/generate",
        json={"project_type": "vue-express", "name": "preview-vue", "dry_run": True},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["dry_run"] is True
    assert data["files"] == ["frontend/src/App.vue", "backend/server.js"]
    assert "Welcome to preview-vue!" in data["previews"]["frontend/src/App.vue"]
    assert not (src_dir / "preview-vue").exists()


def test_generate_rejects_traversal_and_invalid_type_even_in_dry_run(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    for bad_name in ("../escape", "..", "a/b", ".hidden", "bad name"):
        for dry_run in (False, True):
            res = client.post(
                "/generate",
                json={"project_type": "react-flask", "name": bad_name, "dry_run": dry_run},
            )
            assert res.status_code == 400, f"Expected 400 for {bad_name!r} (dry_run={dry_run})"

    res_type = client.post(
        "/generate",
        json={"project_type": "unknown-stack", "name": "goodapp", "dry_run": True},
    )
    assert res_type.status_code == 400


def test_crossref_success(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    fake_proc = MagicMock(returncode=0, stdout='{"name":"myFunc","line":10}\n{"name":"other","line":20}\n')
    with patch("main.subprocess.run", return_value=fake_proc):
        res = client.post("/crossref", json={"symbol": "myFunc"})
    assert res.status_code == 200
    assert res.json()["symbol"] == "myFunc"
    assert len(res.json()["references"]) == 1


def test_crossref_error_conditions(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)

    assert client.post("/crossref", json={"symbol": "   "}).status_code == 400

    with patch("main.subprocess.run", side_effect=FileNotFoundError("ctags")):
        assert client.post("/crossref", json={"symbol": "myFunc"}).status_code == 503

    with patch("main.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="ctags", timeout=30)):
        assert client.post("/crossref", json={"symbol": "myFunc"}).status_code == 504

    with patch("main.subprocess.run", return_value=MagicMock(returncode=2, stdout="")):
        assert client.post("/crossref", json={"symbol": "myFunc"}).status_code == 500

    src_dir.rmdir()
    assert client.post("/crossref", json={"symbol": "myFunc"}).status_code == 404


def test_generate_refuses_existing_project_unless_overwrite(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    payload = {"project_type": "react-flask", "name": "dup"}
    assert client.post("/generate", json=payload).status_code == 200
    target = src_dir / "dup" / "backend" / "app.py"
    target.write_text("# user edits\n", encoding="utf-8")

    res = client.post("/generate", json=payload)
    assert res.status_code == 409
    assert "overwrite=true" in res.json()["detail"]
    assert target.read_text(encoding="utf-8") == "# user edits\n"

    # dry_run still previews an existing project without writing
    res = client.post("/generate", json={**payload, "dry_run": True})
    assert res.status_code == 200
    assert target.read_text(encoding="utf-8") == "# user edits\n"

    res = client.post("/generate", json={**payload, "overwrite": True})
    assert res.status_code == 200
    assert "Hello from dup!" in target.read_text(encoding="utf-8")


def _seed_and_index(client, src_dir):
    (src_dir / "a.py").write_text("needle one\n", encoding="utf-8")
    (src_dir / "b.py").write_text("needle two\n", encoding="utf-8")
    (src_dir / "c.js").write_text("needle three\n", encoding="utf-8")
    (src_dir / "d.go").write_text("package main\n", encoding="utf-8")
    assert client.post("/index").status_code == 200


def test_search_offset_pagination(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    _seed_and_index(client, src_dir)
    everything = client.post("/search", json={"query": "needle", "limit": 10}).json()
    assert len(everything) == 3
    page = client.post("/search", json={"query": "needle", "limit": 10, "offset": 1}).json()
    assert [h["path"] for h in page] == [h["path"] for h in everything[1:]]
    beyond = client.post("/search", json={"query": "needle", "limit": 10, "offset": 50}).json()
    assert beyond == []
    filtered = client.post(
        "/search", json={"query": "needle", "ext": "py", "limit": 10, "offset": 1}
    ).json()
    assert len(filtered) == 1 and filtered[0]["path"].endswith(".py")
    assert client.post("/search", json={"query": "needle", "offset": -1}).status_code == 422


def test_stats_breakdown_before_and_after_index(tmp_path, monkeypatch):
    client, src_dir, idx_dir = _client(tmp_path, monkeypatch)
    res = client.get("/stats")
    assert res.status_code == 200
    assert res.json() == {"indexed_documents": 0, "by_language": {}, "by_extension": {}}
    assert not idx_dir.exists()

    _seed_and_index(client, src_dir)
    body = client.get("/stats").json()
    assert body["indexed_documents"] == 4
    assert body["by_language"] == {"go": 1, "javascript": 1, "python": 2}
    assert body["by_extension"] == {".go": 1, ".js": 1, ".py": 2}


def test_request_id_header_and_health_version(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    res = client.get("/health")
    assert res.json()["version"] == main.__version__
    generated = res.headers.get("x-request-id")
    assert generated and len(generated) == 32

    res = client.get("/health", headers={"X-Request-ID": "trace-123"})
    assert res.headers["x-request-id"] == "trace-123"

    res = client.get("/health", headers={"X-Request-ID": "bad id with spaces"})
    assert res.headers["x-request-id"] != "bad id with spaces"
    assert len(res.headers["x-request-id"]) == 32


def test_request_log_is_json(tmp_path, monkeypatch, caplog):
    import json as _json

    client, _, _ = _client(tmp_path, monkeypatch)
    with caplog.at_level("INFO", logger="codegrok"):
        client.get("/stats")
    records = [r for r in caplog.records if r.name == "codegrok"]
    assert records
    entry = _json.loads(records[-1].getMessage())
    assert entry["path"] == "/stats"
    assert entry["status"] == 200
    assert entry["method"] == "GET"
    assert "request_id" in entry and "duration_ms" in entry


CTAGS_JSON = (
    '{"_type": "tag", "name": "foo", "path": "/src/a.py", "line": 1}\n'
    '{"_type": "tag", "name": "foobar", "path": "/src/a.py", "line": 2}\n'
    '{"_type": "tag", "name": "unrelated", "path": "/src/foo_helpers.py", "line": 1}\n'
    "not json foo\n"
    '["foo"]\n'
)


def test_crossref_matches_exact_tag_name_only(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    fake_proc = MagicMock(returncode=0, stdout=CTAGS_JSON + "\n")
    with patch("main.subprocess.run", return_value=fake_proc):
        res = client.post("/crossref", json={"symbol": "foo"})
    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 1
    assert len(body["references"]) == 1
    assert '"name": "foo"' in body["references"][0]

    with patch("main.subprocess.run", return_value=fake_proc):
        res = client.post("/crossref", json={"symbol": "missing"})
    assert res.json()["references"] == []
    assert res.json()["count"] == 0


def test_index_strips_utf8_bom_from_excerpts(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "bom.py").write_bytes(b"\xef\xbb\xbfbom_needle = 1\n")
    assert client.post("/index").status_code == 200
    hits = client.post("/search", json={"query": "bom_needle"}).json()
    assert len(hits) == 1
    assert hits[0]["matches"] == [{"line": 1, "text": "bom_needle = 1"}]


def test_index_dir_that_is_a_file_returns_clear_error(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    blocker = tmp_path / "index-file"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(main, "INDEX_DIR", str(blocker))

    res = client.post("/index")
    assert res.status_code == 500
    assert "not a directory" in res.json()["detail"]

    res = client.post("/search", json={"query": "x"})
    assert res.status_code == 500
    assert "not a directory" in res.json()["detail"]
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_generate_target_that_is_a_file_returns_409(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    target = src_dir / "asfile"
    target.write_text("keep me", encoding="utf-8")
    for overwrite in (False, True):
        res = client.post(
            "/generate",
            json={"project_type": "react-flask", "name": "asfile", "overwrite": overwrite},
        )
        assert res.status_code == 409
        assert "not a directory" in res.json()["detail"]
    assert target.read_text(encoding="utf-8") == "keep me"


def test_generate_src_root_that_is_a_file_returns_clear_error(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    src_file = tmp_path / "src-file"
    src_file.write_text("x", encoding="utf-8")
    monkeypatch.setattr(main, "SRC_ROOT", str(src_file))
    for dry_run in (False, True):
        res = client.post(
            "/generate",
            json={"project_type": "react-flask", "name": "abc", "dry_run": dry_run},
        )
        assert res.status_code == 500
        assert "Source root is not a directory" in res.json()["detail"]


def test_generate_write_failure_returns_clear_error(tmp_path, monkeypatch):
    client, src_dir, _ = _client(tmp_path, monkeypatch)
    (src_dir / "blocked").mkdir()
    (src_dir / "blocked" / "frontend").write_text("file where a directory is needed", encoding="utf-8")
    res = client.post(
        "/generate",
        json={"project_type": "react-flask", "name": "blocked", "overwrite": True},
    )
    assert res.status_code == 500
    detail = res.json()["detail"]
    assert detail.startswith("Could not write generated project blocked:")
    assert "frontend" in detail
