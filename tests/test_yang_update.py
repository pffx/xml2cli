"""Exercise model updates against a local copy of the Nokia directory layout."""

import json
from pathlib import Path
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from xml2cli import board_registry as registry
from xml2cli.api import create_app
from xml2cli.yang import update
from xml2cli.yang.read_schema import read_tree
from xml2cli.yang.schema_builder import build_board_schema
from xml2cli.yang.schema_store import load_schema


@pytest.fixture
def releases(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "RELEASES", tmp_path / "releases")
    monkeypatch.delenv("XML2CLI_YANG_UPDATE_TOKEN", raising=False)
    monkeypatch.delenv("XML2CLI_YANG_ALLOW_NO_TOKEN", raising=False)
    return registry.RELEASES


def test_offline_version(releases, monkeypatch):
    monkeypatch.setattr(update, "_fetch", lambda *_: pytest.fail("unexpected download"))
    data = TestClient(create_app()).get("/api/yang/version").json()
    assert data["version"] == "2609"
    assert data["estimated"] is True
    assert "421913" not in str(data)
    assert not releases.exists()


@pytest.mark.parametrize("mode", ["standard", "all"])
def test_ihub_2703_module_indentation(tmp_path, mode):
    with registry.use_root(tmp_path):
        board = registry.get_board("IHUB-LANT-A")
        board.tree_path.parent.mkdir(parents=True)
        board.tree_path.write_text(
            "module: action-rpc\n"
            "   +--ro action-rpc\n"
            "module: extension\n"
            "   augment /sr:configure:\n"
            "      +--rw augmented-leaf?   string\n"
            "module: nokia-conf\n"
            "   +--rw configure\n"
            "      +--rw card* [slot-number]\n"
            "         +--rw slot-number   uint32\n"
            "module: nokia-state\n"
            "   +--ro state\n"
            "      +--ro port* [port-id]\n"
            "         +--ro port-id   string\n"
            "         +--ro oper-state?   string\n"
        )
        schema = build_board_schema(board.board_id, mode)
        tree = read_tree(board.board_id, mode)
        assert schema.config_roots == ["configure"]
        assert schema.roots["configure"].children["card"].keys == ["slot-number"]
        assert tree.children["state"].state
        assert tree.children["state"].children["port"].keys == ("port-id",)
        assert "augmented-leaf" not in tree.children


def test_update_permissions(releases, monkeypatch):
    client = TestClient(create_app())
    assert client.post("/api/yang/update", headers={"X-Yang-Update": "1"}).status_code == 403
    monkeypatch.setenv("XML2CLI_YANG_UPDATE_TOKEN", "test-admin")
    assert client.post("/api/yang/update").status_code == 403
    assert client.post("/api/yang/update", headers={"X-Yang-Update": "1"}).status_code == 401
    headers = {"X-Yang-Update": "1", "Authorization": "Bearer invalid"}
    assert client.post("/api/yang/update", headers=headers).status_code == 403
    assert not releases.exists()


def test_tokenless_updates_and_board_management(releases, monkeypatch):
    monkeypatch.setenv("XML2CLI_YANG_ALLOW_NO_TOKEN", "1")
    calls = []

    def fake_update(progress, boards, revision):
        calls.append((boards, revision))
        return "ok"

    monkeypatch.setattr("xml2cli.api.update_models", fake_update)
    client = TestClient(create_app())
    headers = {"X-Yang-Update": "1"}
    selection = {"boards": ["IHUB-LANT-A", "NT-LANT-A", "LWLT-C"], "revision": "bundled"}
    assert client.post("/api/yang/update").status_code == 403
    assert client.put("/api/yang/boards", json=selection).status_code == 403
    assert client.post("/api/yang/update", headers=headers).status_code == 202
    assert client.put("/api/yang/boards", headers=headers, json=selection).status_code == 202
    assert calls == [(None, None), (selection["boards"], "bundled")]
    monkeypatch.setenv("XML2CLI_YANG_UPDATE_TOKEN", "test-admin")
    assert client.post("/api/yang/update", headers=headers).status_code == 401


def test_archived_nokia_format_and_offline_error(releases, monkeypatch):
    archive = registry.PROJECT_ROOT / ".superpowers"
    page = (archive / "docserver_sample.html").read_bytes()[:65536]
    monkeypatch.setattr(update, "_fetch", lambda *args, **kwargs: (page, None))
    assert update._remote_build("example") == "ls2609.421913"
    index = (archive / "yang_trees_index.html").read_text()
    sizes = dict(update._INDEX_ENTRY.findall(index))
    for path in update._tree_paths():
        assert int(sizes[path.name]) == path.stat().st_size

    def timeout(url, *args, **kwargs):
        raise HTTPError(url, 504, "Gateway Timeout", {}, None)

    monkeypatch.setattr(update, "_fetch", timeout)
    monkeypatch.setenv("XML2CLI_YANG_UPDATE_TOKEN", "test-admin")
    client = TestClient(create_app())
    headers = {"X-Yang-Update": "1", "Authorization": "Bearer test-admin"}
    assert client.post("/api/yang/update", headers=headers).status_code == 202
    data = client.get("/api/yang/version").json()
    assert data["status"] == "error" and "504" in data["message"]
    assert data["version"] == "2609"
    assert client.post("/api/yang/update", headers=headers).status_code == 202


@pytest.fixture
def server(monkeypatch, releases):
    files = {}
    for board in registry.list_boards():
        for path in (board.tree_path, board.tree_all_path):
            if path:
                files[path.name] = path.read_bytes()
    assert len(files) == 25
    name = "LS-MF-LMNT-A_yang_tree.txt"
    files[name] += b"\nmodule: nokia-test\n  +--ro synthetic-state?   string\n"
    index = "".join(
        f'<a href="{n}">{n}</a>     22-Dec-2026 12:00       {len(data)}\n'
        for n, data in files.items()
    ).encode()
    pages = {
        "yang_model": b"<pre>\nsummary:     ls2609.421914\n</pre>",
        "yang_trees": index,
        **files,
    }
    def fetch(url, limit, etag=None, **kwargs):
        return pages[Path(url).name], '"test-tag"'

    monkeypatch.setattr(update, "_fetch", fetch)
    return pages


def test_update_same_major_publishes_complete_snapshot(server, releases, monkeypatch):
    before = registry.active_root()
    assert "synthetic-state" not in read_tree("NT-LMNT-A").children
    monkeypatch.setenv("XML2CLI_YANG_UPDATE_TOKEN", "test-admin")
    client = TestClient(create_app())
    headers = {"X-Yang-Update": "1", "Authorization": "Bearer test-admin"}
    result = client.post("/api/yang/update", headers=headers)
    assert result.status_code == 202
    data = client.get("/api/yang/version").json()
    assert data["status"] == "success", data
    assert data["version"] == "2609" and not data["estimated"]
    root = registry.active_root()
    assert root != before
    metadata = json.loads((root / "yang_model/version.json").read_text())
    assert metadata["build"] == "ls2609.421914"
    assert len(metadata["files"]) == 25
    for board in registry.list_boards():
        for mode in ("standard", "all"):
            assert load_schema(board.board_id, mode).config_roots
    assert "synthetic-state" in read_tree("NT-LMNT-A").children
    with registry.use_root(before):
        assert "synthetic-state" not in read_tree("NT-LMNT-A").children
    # A subsequent failed update must preserve the installed version, not
    # silently fall back to the bundled trees.
    server["yang_model"] = b"summary: ls2703.1"
    name = "LS-MF-IHUB-LANT-A_yang_tree.txt"
    server[name] = b""
    client.post("/api/yang/update", headers=headers)
    assert client.get("/api/yang/version").json()["status"] == "error"
    assert registry.active_root() == root
    server["yang_model"] = b"summary: ls2609.421914"
    del server["yang_trees"]  # Up-to-date checks only need the overview.
    client.post("/api/yang/update", headers=headers)
    assert "最新" in client.get("/api/yang/version").json()["message"]
    assert registry.active_root() == root


@pytest.mark.parametrize("failure", ["truncated", "invalid", "offline", "downgrade", "rebuild"])
def test_no_partial_update(server, releases, failure, monkeypatch):
    before = registry.active_root()
    name = "LS-MF-IHUB-LANT-A_yang_tree.txt"
    if failure == "truncated":
        server[name] = server[name][:-1]
    elif failure == "invalid":
        server[name] = b"<html>" + b" " * (len(server[name]) - 6)
    elif failure == "offline":
        def offline(*args, **kwargs):
            raise TimeoutError("test timeout")
        monkeypatch.setattr(update, "_fetch", offline)
    elif failure == "downgrade":
        server["yang_model"] = b"summary: ls2509.999999"
    else:
        def fail(*args, **kwargs):
            raise OSError("disk full")
        monkeypatch.setattr(update, "save_schema", fail)
    with pytest.raises((ValueError, OSError)):
        update.update_models(lambda message: None)
    assert registry.active_root() == before
    assert not (releases / "current").exists()
    assert not any(p.is_dir() for p in releases.iterdir())
