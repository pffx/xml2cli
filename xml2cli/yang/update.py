"""Download Nokia tree snapshots and publish only fully validated releases."""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from xml2cli import board_registry as registry
from xml2cli.yang import catalog
from xml2cli.yang.read_schema import read_tree
from xml2cli.yang.schema_builder import build_board_schema
from xml2cli.yang.schema_store import load_schema, save_schema

_BUILD = re.compile(r"ls(\d{4})\.(\d+)", re.I)
_INDEX_ENTRY = re.compile(r'href="([^"/]+\.txt)"[^\n]*?\s+(\d+)\s*$', re.M)
_MAX_TREE = 8 * 1024 * 1024
Progress = Callable[[str], None]


def _tree_paths() -> list[Path]:
    return [
        path for board in registry.list_boards()
        for path in (board.tree_path, board.tree_all_path) if path is not None
    ]


def _digest(hashes: dict[str, str]) -> str:
    manifest = "".join(f"{name}:{hashes[name]}\n" for name in sorted(hashes))
    return hashlib.sha256(manifest.encode()).hexdigest()


@lru_cache(maxsize=512)
def _file_hash(path: Path, modified: int, size: int) -> str:
    # Progress polling should not reread all trees on every request.
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_version() -> dict:
    """Do not report the bundled version for manually replaced files."""
    root = registry.active_root()
    try:
        metadata = json.loads((root / "yang_model/version.json").read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or not _BUILD.fullmatch(str(metadata.get("build"))):
            return {}
        hashes = {}
        with registry.use_root(root):
            for path in _tree_paths():
                stat = path.stat()
                hashes[path.name] = _file_hash(path, stat.st_mtime_ns, stat.st_size)
        if metadata.get("digest") == _digest(hashes):
            return metadata
    except (ValueError, OSError):
        pass
    return {}


def major_version(metadata: dict) -> str | None:
    match = _BUILD.fullmatch(metadata.get("build", ""))
    return match[1] if match else None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _fetch(
    url: str, limit: int, etag: str | None = None, *, prefix_only: bool = False
) -> tuple[bytes | None, str | None]:
    request = Request(url, headers={"If-None-Match": etag} if etag else {})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=20) as response:
            data = response.read(limit if prefix_only else limit + 1)
            if len(data) > limit:
                raise ValueError("模型服务器返回的文件过大")
            return data, response.headers.get("ETag")
    except HTTPError as exc:
        if exc.code == 304 and etag:
            exc.close()
            return None, etag
        raise


def _source() -> str:
    link = registry.YANG_MODEL_ROOT / "yang_model_link.txt"
    url = link.read_text(encoding="utf-8-sig").strip().rstrip("/") + "/"
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username
            or parts.query or parts.fragment or any(c.isspace() for c in url)):
        raise ValueError("请检查 yang_model_link.txt 中的模型主页地址")
    return url


def _parse_build(page: bytes | None) -> str:
    if not page:
        raise ValueError("模型主页无内容")
    match = re.search(r"\bsummary:\s*(ls\d{4}\.\d+)\b", page.decode("utf-8", "replace"), re.I)
    if not match:
        raise ValueError("模型主页缺少有效的版本号")
    return match[1].lower()


def _remote_build(source: str) -> str:
    # Nokia puts the changeset near the top of a multi-megabyte HTML page.
    page, _ = _fetch(source, 64 * 1024, prefix_only=True)
    return _parse_build(page)


def _index(source: str) -> dict[str, int]:
    index, _ = _fetch(source + "yang_trees/", 2 * 1024 * 1024)
    if not index:
        raise ValueError("模型目录无内容")
    sizes = {name: int(size) for name, size in _INDEX_ENTRY.findall(index.decode("utf-8"))
             if 0 < int(size) <= _MAX_TREE}
    if not sizes:
        raise ValueError("模型目录没有有效的板卡文件")
    return sizes


def _catalog(source: str, root: Path):
    page, _ = _fetch(source, 1024 * 1024, prefix_only=True)
    build = _parse_build(page)
    sizes = _index(source)
    return build, sizes, catalog.discover(root, page, set(sizes))


def revision(root: Path) -> str:
    return "bundled" if root == registry.PROJECT_ROOT else root.name


def board_catalog() -> dict:
    root = registry.active_root()
    build, _, candidates = _catalog(_source(), root)
    return {
        "revision": revision(root), "version": build[2:6],
        "boards": [item.public() for item in candidates.values()],
    }


def _download(source: str, old: dict, stage: Path, progress: Progress,
              sizes: dict[str, int], reuse: bool) -> dict:
    directory = source + "yang_trees/"
    with registry.use_root(stage):
        paths = _tree_paths()
    previous = registry.active_root()
    etags = old.get("etags", {}) if old.get("source") == source else {}
    hashes, validators = {}, {}
    for i, path in enumerate(paths, 1):
        name = path.name
        cached = reuse and name in old.get("files", {})
        progress(f"正在{'复用' if cached else '下载'}模型（{i}/{len(paths)}）")
        if not 0 < sizes.get(name, 0) <= _MAX_TREE:
            raise ValueError(f"模型目录缺少有效文件：{name}")
        data, tag = None, etags.get(name)
        if not cached:
            data, tag = _fetch(directory + name, sizes[name], tag)
        if data is None:
            data = (previous / path.relative_to(stage)).read_bytes()
            if hashlib.sha256(data).hexdigest() != old["files"][name]:
                raise ValueError(f"本地文件已更改：{name}")
        if len(data) != sizes[name] or not data.lstrip().startswith(b"module:") or b"\0" in data:
            raise ValueError(f"模型文件不完整或格式错误：{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
        if tag:
            validators[name] = tag
    return {"files": hashes, "digest": _digest(hashes), "etags": validators}


def _compile(progress: Progress) -> None:
    boards = registry.list_boards()
    for i, board in enumerate(boards, 1):
        progress(f"正在编译并校验 {board.board_id}（{i}/{len(boards)}）")
        pon = False
        for mode in ("standard", "all"):
            schema = build_board_schema(board.board_id, mode)
            tree = read_tree(board.board_id, mode)
            if board.family == registry.FAMILY_IHUB:
                config, state = "configure", "state"
            elif board.family == registry.FAMILY_NT:
                config, state = "system", "hardware-state"
            else:
                # Ethernet LT cards don't have T-CONTs. For PON keep checking
                # both roots, even when only one of the two trees is damaged.
                pon = pon or "onus" in schema.roots or any("xpongemtcont" in m for m in schema.modules)
                config, state = ("xpongemtcont", "xpongemtcont-state") if pon else (
                    "interfaces", "hardware-state"
                )
            if (config not in schema.config_roots or state not in tree.children
                    or not tree.children[state].state or not tree.children[state].children):
                raise ValueError(f"{board.board_id} 的 {mode} 模型缺少必要的配置或状态节点")
            save_schema(schema, mode=mode)
            if load_schema(board.board_id, mode).config_roots != schema.config_roots:
                raise ValueError(f"{board.board_id} 的编译结果校验失败")


def update_models(progress: Progress, boards: list[str] | None = None,
                  expected_revision: str | None = None) -> str:
    releases = registry.RELEASES
    releases.mkdir(exist_ok=True)
    with (releases / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("已有其他进程正在更新模型") from None
        previous = registry.active_root()
        if boards is not None and expected_revision != revision(previous):
            raise ValueError("板卡清单已变化，请重新打开板卡管理")
        with registry.use_root(previous):
            return _install(previous, progress, boards)


def _install(previous: Path, progress: Progress, boards: list[str] | None) -> str:
    source = _source()
    old = local_version()
    if boards is None:
        build = _remote_build(source)
        selected = registry.list_boards()
    else:
        build, sizes, candidates = _catalog(source, previous)
        selected = catalog.select(candidates, boards)
    reuse = build == old.get("build") and not old.get("estimated") and source == old.get("source")
    if old:
        current = old["build"]
        if reuse and selected == registry.list_boards():
            return "当前已是最新版本"
        if tuple(map(int, build[2:].split("."))) < tuple(map(int, current[2:].split("."))):
            raise ValueError("服务器版本低于本地版本，已取消更新")

    if boards is None:
        sizes = _index(source)
    releases = registry.RELEASES
    stage = releases / uuid4().hex
    stage.mkdir()
    pointer = releases / "current.tmp"
    try:
        registry.write_boards(stage, selected)
        metadata = _download(source, old, stage, progress, sizes, reuse)
        if _remote_build(source) != build:
            raise ValueError("下载期间服务器版本发生变化，请重试")
        with registry.use_root(stage):
            _compile(progress)
        metadata.update(
            build=build, source=source, updated_at=datetime.now(timezone.utc).isoformat(),
            previous=previous.name if previous.parent == releases else None,
        )
        (stage / "yang_model/version.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        pointer.write_text(stage.name, encoding="ascii")
        pointer.replace(releases / "current")
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise

    # Retain the immediately preceding snapshot as well as the bundled trees.
    older = old.get("previous")
    if (isinstance(older, str) and re.fullmatch(r"[a-f0-9]{32}", older)
            and older not in {previous.name, stage.name}):
        shutil.rmtree(releases / older, ignore_errors=True)
    return "YANG 模型已更新" if boards is None else f"板卡已更新，共 {len(selected)} 种型号"
