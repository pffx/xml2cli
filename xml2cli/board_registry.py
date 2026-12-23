"""Board registry pinned to the same snapshot as its trees and schemas."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

FAMILY_IHUB = "IHUB"
FAMILY_NT = "NT"
FAMILY_LT = "LT"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
YANG_MODEL_ROOT = PROJECT_ROOT / "yang_model"
RELEASES = PROJECT_ROOT / ".yang-releases"
_root: ContextVar[Path | None] = ContextVar("yang_root", default=None)


def active_root() -> Path:
    """One atomic pointer selects both trees and compiled schemas."""
    pinned = _root.get()
    if pinned is not None:
        return pinned
    try:
        release = (RELEASES / "current").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return PROJECT_ROOT
    if not re.fullmatch(r"[0-9a-f]{32}", release):
        raise ValueError("无效的 YANG 模型目录")
    return RELEASES / release


@contextmanager
def use_root(root: Path):
    """Pin a request or an isolated build to a single model snapshot."""
    token = _root.set(root)
    try:
        yield
    finally:
        _root.reset(token)


@dataclass(frozen=True, slots=True)
class BoardInfo:
    board_id: str
    family: str
    tree_path: Path
    tree_all_path: Path | None = None
    lt_slot: int | None = None  # LT chassis slot 1–16 → NETCONF ports 833–848

    @property
    def model(self) -> str:
        return self.tree_path.name.removesuffix("_yang_tree.txt")


FAMILIES = (FAMILY_IHUB, FAMILY_NT, FAMILY_LT)
_PREFERRED = {FAMILY_IHUB: "IHUB-LMNT-A", FAMILY_NT: "NT-LMNT-A", FAMILY_LT: "LWLT-C"}
BOARD_ID = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)+")
MODEL = re.compile(rf"LS-[A-Z0-9]+-({BOARD_ID.pattern})")


def make_board(root: Path, family: str, model: str, lt_slot: int | None = None) -> BoardInfo:
    match = MODEL.fullmatch(model)
    if not match or len(model) > 100 or family not in FAMILIES:
        raise ValueError(f"无效板卡型号：{model}")
    if (family == FAMILY_IHUB) != match[1].startswith("IHUB-"):
        raise ValueError(f"板卡类型不匹配：{model}")
    if lt_slot is not None and (family != FAMILY_LT or not 1 <= lt_slot <= 16):
        raise ValueError(f"无效板卡槽位：{model}")
    name = match[1].removeprefix("IHUB-")
    board_id = name if family == FAMILY_LT else f"{family}-{name}"
    folder = root / "yang_model" / family / name
    full = None if family == FAMILY_IHUB else folder / f"{model}_yang_tree_all.txt"
    return BoardInfo(board_id, family, folder / f"{model}_yang_tree.txt", full, lt_slot)


@lru_cache(maxsize=8)
def boards_at(root: Path) -> tuple[BoardInfo, ...]:
    manifest = root / "yang_model/boards.json"
    if not manifest.exists():  # Snapshots created before board management.
        manifest = YANG_MODEL_ROOT / "boards.json"
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    boards = tuple(make_board(root, **entry) for entry in entries)
    if len({board.board_id for board in boards}) != len(boards):
        raise ValueError("板卡清单包含重复型号")
    if {board.family for board in boards} != set(FAMILIES):
        raise ValueError("IHUB、NT、LT 每类至少保留一个型号")
    return boards


def write_boards(root: Path, boards: list[BoardInfo]) -> None:
    entries: list[dict[str, str | int]] = []
    for board in boards:
        entry: dict[str, str | int] = {"family": board.family, "model": board.model}
        if board.lt_slot is not None:
            entry["lt_slot"] = board.lt_slot
        entries.append(entry)
    manifest = root / "yang_model/boards.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    boards_at.cache_clear()


def list_boards() -> list[BoardInfo]:
    return list(boards_at(active_root()))


def default_board(family: str) -> str:
    ids = [board.board_id for board in boards_at(active_root()) if board.family == family]
    return _PREFERRED[family] if _PREFERRED[family] in ids else ids[0]


def get_board(board_id: str) -> BoardInfo:
    boards = boards_at(active_root())
    for board in boards:
        if board.board_id == board_id:
            return board
    known = ", ".join(board.board_id for board in boards)
    raise KeyError(f"Unknown board_id {board_id!r}; known boards: {known}")


__all__ = [
    "BoardInfo",
    "FAMILY_IHUB",
    "FAMILY_LT",
    "FAMILY_NT",
    "YANG_MODEL_ROOT",
    "get_board",
    "list_boards",
]
