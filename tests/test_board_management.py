"""Exercise board discovery and atomic registry changes without a device or live server."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xml2cli import board_registry as registry
from xml2cli.api import create_app
from xml2cli.netconf_ports import resolve_legacy_profile_name
from xml2cli.yang import update
from xml2cli.yang.catalog import discover
from xml2cli.yang.schema_store import load_schema

AUTH = {"X-Yang-Update": "1", "Authorization": "Bearer test-admin"}


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "RELEASES", tmp_path / "releases")
    monkeypatch.setenv("XML2CLI_YANG_UPDATE_TOKEN", "test-admin")
    pages = {path.name: path.read_bytes() for path in update._tree_paths()}
    for suffix in ("_yang_tree.txt", "_yang_tree_all.txt"):
        pages["LS-MF-LGLT-E" + suffix] = pages["LS-MF-LGLT-D" + suffix]
        pages["LS-FX-FANT-G" + suffix] = pages["LS-MF-LANT-A" + suffix]
        pages["LS-DF-CFXR-A" + suffix] = pages["LS-MF-LGLT-D" + suffix]
    pages["LS-FX-IHUB-FANT-G-FX16_yang_tree.txt"] = pages["LS-MF-IHUB-LANT-A_yang_tree.txt"]
    pages["LS-MF-LLLT-P_yang_tree.txt"] = pages["LS-MF-LGLT-D_yang_tree.txt"]
    pages["yang_trees"] = "".join(
        f'<a href="{name}">{name}</a>   12:00 {len(data)}\n' for name, data in pages.items()
    ).encode()
    pages["yang_model"] = b"""<pre>summary: ls2703.001</pre><table>
    <tr><td>NCY-SHELF</td><td><a href="yang_trees/LS-FX-FANT-G_yang_tree.txt">txt</a></td></tr>
    <tr><td>NCY-LT</td><td><a href="yang_trees/LS-MF-LGLT-E_yang_tree.txt">txt</a></td></tr>
    <tr><td>NCY-LT</td><td><a href="yang_trees/LS-MF-LLLT-P_yang_tree.txt">txt</a></td></tr>
    <tr><td>NCY</td><td><a href="yang_trees/LS-DF-CFXR-A_yang_tree.txt">txt</a></td></tr>
    </table>"""
    calls = []

    def fetch(url, *args, **kwargs):
        name = Path(url).name
        calls.append(name)
        return pages[name], None

    monkeypatch.setattr(update, "_fetch", fetch)
    return TestClient(create_app()), pages, calls


def selection(client):
    response = client.get("/api/yang/boards")
    assert response.status_code == 200, response.text
    data = response.json()
    entries = {b["id"]: b for b in data["boards"]}
    ids = [name for name, b in entries.items() if b["selected"]]
    return entries, {"revision": data["revision"], "boards": ids}


def test_archived_directory_and_legacy_snapshot(tmp_path):
    archive = registry.PROJECT_ROOT / ".superpowers"
    page = (archive / "docserver_sample.html").read_bytes()[:1024 * 1024]
    files = set(dict(update._INDEX_ENTRY.findall((archive / "yang_trees_index.html").read_text())))
    entries = discover(tmp_path, page, files)
    assert entries["LGLT-E"].available and not entries["LGLT-E"].selected
    assert entries["NT-FANT-G"].board.family == "NT"
    assert entries["IHUB-FANT-G-FX16"].board.tree_all_path is None
    assert all(item.available for item in entries.values() if item.selected)
    before = registry.boards_at(tmp_path)
    registry.write_boards(tmp_path, [*before, entries["LGLT-E"].board])
    assert len(registry.boards_at(tmp_path)) == len(before) + 1
    assert len(registry.boards_at(registry.PROJECT_ROOT)) == len(before)


def test_catalog_filters_by_management_type_and_requires_auth(catalog):
    client, _, calls = catalog
    entries, body = selection(client)
    assert entries["LGLT-E"]["family"] == "LT"
    assert entries["NT-FANT-G"]["family"] == "NT"
    assert entries["IHUB-FANT-G-FX16"]["available"]
    assert "CFXR-A" not in str(entries)
    assert not entries["LLLT-P"]["available"]
    assert all(not name.endswith(".txt") for name in calls)
    assert client.put("/api/yang/boards", json=body).status_code == 403
    assert client.put("/api/yang/boards", json=body, headers={"X-Yang-Update": "1"}).status_code == 401
    assert not registry.RELEASES.exists()


def test_catalog_offline_leaves_local_conversions_available(catalog, monkeypatch):
    client, _, _ = catalog

    def offline(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(update, "_fetch", offline)
    assert client.get("/api/yang/boards").status_code == 502
    result = client.post("/api/cli2xml", json={"content": "show hardware-state"}).json()
    assert result["xml"] and not result["errors"]


def test_board_change_replaces_defaults_and_survives_reload(catalog):
    client, pages, calls = catalog
    _, body = selection(client)
    body["boards"] = ["NT-FANT-G", "IHUB-FANT-G-FX16", "LGLT-E"]
    assert client.put("/api/yang/boards", json=body, headers=AUTH).status_code == 202
    status = client.get("/api/yang/version").json()
    assert status["status"] == "success", status
    root = registry.active_root()
    assert (root / "yang_model/boards.json").is_file()
    assert len(json.loads((root / "yang_model/version.json").read_text())["files"]) == 5
    assert resolve_legacy_profile_name("833-LT-1") == "LGLT-E"
    assert resolve_legacy_profile_name("832-nt") == "NT-FANT-G"
    assert load_schema("LGLT-E", "all").config_roots
    client = TestClient(create_app())
    assert {b["id"] for b in client.get("/api/boards").json()["boards"]} == set(body["boards"])
    result = client.post("/api/cli2xml", json={"content": "show xpongemtcont-state"}).json()
    assert result["board"] == "LGLT-E" and not result["errors"]
    assert client.post("/api/cli2xml", json={"content": "show system", "board": "LWLT-C"}).status_code == 400
    assert client.put("/api/yang/boards", json=body, headers=AUTH).status_code == 409
    with pytest.raises(ValueError, match="清单已变化"):
        update.update_models(lambda msg: None, body["boards"], body["revision"])

    # The same build must not short-circuit a board change.
    _, body = selection(client)
    body["boards"].append("LWLT-C")
    calls.clear()
    client.put("/api/yang/boards", json=body, headers=AUTH)
    assert client.get("/api/yang/version").json()["status"] == "success"
    assert len([c for c in calls if c.endswith(".txt")]) == 2
    assert registry.get_board("LWLT-C").lt_slot == 1
    with registry.use_root(root):
        assert "LWLT-C" not in {b.board_id for b in registry.list_boards()}
    pages["yang_model"] = pages["yang_model"].replace(b"2703.001", b"2703.002")
    assert client.post("/api/yang/update", headers=AUTH).status_code == 202
    assert update.local_version()["build"] == "ls2703.002"
    assert {b.board_id for b in registry.list_boards()} == set(body["boards"])


def test_invalid_selection_and_corrupt_tree_leave_registry_unchanged(catalog):
    client, pages, _ = catalog
    _, body = selection(client)
    for ids in ([], ["LGLT-E"], [*body["boards"], "../../file"], [*body["boards"], "LWLT-C"]):
        bad = dict(body, boards=ids)
        assert client.put("/api/yang/boards", json=bad, headers=AUTH).status_code in (400, 422)
    pages["LS-MF-LGLT-E_yang_tree.txt"] = b"incomplete"
    body["boards"] = ["IHUB-LANT-A", "LGLT-E", "NT-LANT-A"]
    client.put("/api/yang/boards", json=body, headers=AUTH)
    assert client.get("/api/yang/version").json()["status"] == "error"
    assert registry.active_root() == registry.PROJECT_ROOT
    assert "LGLT-E" not in {b.board_id for b in registry.list_boards()}
