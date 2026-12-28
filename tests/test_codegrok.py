import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

import main as codegrok


def _client(tmp_path: Path, monkeypatch) -> tuple[TestClient, Path, Path]:
    src = tmp_path / "src"
    idx = tmp_path / "index"
    src.mkdir()
    monkeypatch.setattr(codegrok, "SRC_ROOT", str(src))
    monkeypatch.setattr(codegrok, "INDEX_DIR", str(idx))
    return TestClient(codegrok.app), src, idx


def test_root_endpoint(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    res = client.get("/")
    assert res.status_code == 200
    assert "CodeGrok" in res.json()["message"]


def test_index_and_search_end_to_end(tmp_path, monkeypatch):
    client, src, _ = _client(tmp_path, monkeypatch)
    (src / "hello.py").write_text("def greet_world():\n    return 'hello_codegrok'\n", encoding="utf-8")
    (src / "ignored.bin").write_bytes(b"\x00\x01\x02")
    git_dir = src / ".git"
    git_dir.mkdir()
    (git_dir / "hidden.py").write_text("def greet_world(): pass\n", encoding="utf-8")

    idx_res = client.post("/index")
    assert idx_res.status_code == 200
    assert idx_res.json()["indexed_files"] == 1

    search_res = client.post("/search", json={"query": "greet_world", "limit": 5})
    assert search_res.status_code == 200
    hits = search_res.json()
    assert len(hits) == 1
    assert hits[0]["language"] == "python"
    assert hits[0]["path"].endswith("hello.py")


def test_search_validation(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.post("/search", json={"query": "", "limit": 5}).status_code == 422
    assert client.post("/search", json={"query": "   ", "limit": 5}).status_code == 400
    assert client.post("/search", json={"query": "foo", "limit": 0}).status_code == 422
    assert client.post("/search", json={"query": "foo", "limit": 500}).status_code == 422


def test_generate_react_flask_and_vue_express(tmp_path, monkeypatch):
    client, src, _ = _client(tmp_path, monkeypatch)

    res_rf = client.post("/generate", json={"project_type": "react-flask", "name": "demo-app"})
    assert res_rf.status_code == 200
    app_js = src / "demo-app" / "frontend" / "src" / "App.js"
    app_py = src / "demo-app" / "backend" / "app.py"
    assert app_js.is_file()
    assert app_py.is_file()
    assert "Welcome to demo-app!" in app_js.read_text(encoding="utf-8")
    assert "Hello from demo-app!" in app_py.read_text(encoding="utf-8")
    assert "debug=True" not in app_py.read_text(encoding="utf-8")

    res_ve = client.post("/generate", json={"project_type": "vue-express", "name": "vue_demo"})
    assert res_ve.status_code == 200
    assert (src / "vue_demo" / "frontend" / "src" / "App.vue").is_file()
    assert (src / "vue_demo" / "backend" / "server.js").is_file()


def test_generate_blocks_path_traversal_and_invalid_names(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)

    for bad_name in ("../src_evil", "../../etc", "foo/bar", ".hidden", "bad name", "<script>"):
        res = client.post("/generate", json={"project_type": "react-flask", "name": bad_name})
        assert res.status_code == 400, f"Expected 400 for {bad_name!r}, got {res.status_code}"

    res_type = client.post("/generate", json={"project_type": "unknown-stack", "name": "goodapp"})
    assert res_type.status_code == 400


def test_crossref_success_and_missing_ctags(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)

    fake_proc = MagicMock(returncode=0, stdout='{"name":"myFunc","line":10}\n{"name":"other","line":20}\n')
    with patch("main.subprocess.run", return_value=fake_proc):
        res = client.post("/crossref", json={"symbol": "myFunc"})
        assert res.status_code == 200
        assert res.json()["symbol"] == "myFunc"
        assert len(res.json()["references"]) == 1

    with patch("main.subprocess.run", side_effect=FileNotFoundError("ctags")):
        res_missing = client.post("/crossref", json={"symbol": "myFunc"})
        assert res_missing.status_code == 503

    with patch("main.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="ctags", timeout=30)):
        res_timeout = client.post("/crossref", json={"symbol": "myFunc"})
        assert res_timeout.status_code == 504
