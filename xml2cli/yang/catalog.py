"""Map Nokia's product tables to the three supported chassis endpoints."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from lxml import html

from xml2cli import board_registry as registry


@dataclass(frozen=True)
class Candidate:
    board: registry.BoardInfo
    selected: bool
    available: bool

    def public(self) -> dict:
        return {
            "id": self.board.board_id, "family": self.board.family, "model": self.board.model,
            "selected": self.selected, "available": self.available,
        }


def _families(page: bytes) -> dict[str, str]:
    # Only extract identifiers. The remote HTML never supplies a download URL.
    types = {"NCY-SHELF": registry.FAMILY_NT, "NCY-LT": registry.FAMILY_LT}
    families = {}
    for row in html.fromstring(page).xpath("//tr[.//a]"):
        cells = {cell.text_content().strip() for cell in row.xpath("./td")}
        for label in cells.intersection(types):
            for href in row.xpath('.//a/@href'):
                if href.startswith("yang_trees/") and href.endswith("_yang_tree.txt"):
                    model = href.removeprefix("yang_trees/").removesuffix("_yang_tree.txt")
                    families[model] = types[label]
    if not families:
        raise ValueError("无法识别模型主页的板卡分类，请检查 Nokia 目录")
    return families


def discover(root: Path, page: bytes, files: set[str]) -> dict[str, Candidate]:
    installed = registry.boards_at(root)
    bundled = registry.boards_at(registry.PROJECT_ROOT)
    known = {b.model: b for b in (*bundled, *installed)}
    families = _families(page)
    boards = {b.board_id: b for b in installed}
    selected = set(boards)
    for filename in sorted(files):
        if not filename.endswith("_yang_tree.txt"):
            continue
        model = filename.removesuffix("_yang_tree.txt")
        match = registry.MODEL.fullmatch(model)
        if not match or len(model) > 100:
            continue
        # IHUB appears in a separate table, without an NCY management type.
        family = registry.FAMILY_IHUB if match[1].startswith("IHUB-") else families.get(model)
        board = known.get(model)
        if board is None:
            if family is None:
                continue
            board = registry.make_board(root, family, model)
        previous = boards.get(board.board_id)
        if previous and previous.model != model:
            raise ValueError(f"服务器存在同名板卡：{board.board_id}")
        boards[board.board_id] = board
    return {
        key: Candidate(
            board, key in selected,
            board.tree_path.name in files
            and (board.tree_all_path is None or board.tree_all_path.name in files),
        )
        for key, board in boards.items()
    }


def validate_selection(ids: list[str]) -> None:
    if len(set(ids)) != len(ids) or any(
        len(key) > 100 or not registry.BOARD_ID.fullmatch(key) for key in ids
    ):
        raise ValueError("板卡型号无效或重复")
    families = {key.split("-", 1)[0] if key.startswith(("IHUB-", "NT-")) else "LT" for key in ids}
    if families != set(registry.FAMILIES):
        raise ValueError("IHUB、NT、LT 每类至少保留一个型号")


def select(candidates: dict[str, Candidate], ids: list[str]) -> list[registry.BoardInfo]:
    validate_selection(ids)
    for key in ids:
        if key not in candidates or not candidates[key].available:
            raise ValueError(f"服务器缺少有效的板卡模型：{key}，请重新打开板卡管理")
    # Keep the established order and defaults irrespective of UI sorting.
    return [item.board for key, item in candidates.items() if key in ids]
