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
