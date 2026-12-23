from xml2cli.board_registry import (
    FAMILY_IHUB, FAMILY_LT, FAMILY_NT, PROJECT_ROOT, boards_at, get_board, use_root,
)


def test_bundled_registry_has_fifteen_entries():
    boards = boards_at(PROJECT_ROOT)
    assert len(boards) == 15
    families = {b.family for b in boards}
    assert families == {FAMILY_IHUB, FAMILY_NT, FAMILY_LT}


def test_get_board_lwlt_c():
    with use_root(PROJECT_ROOT):
        board = get_board("LWLT-C")
    assert board.family == FAMILY_LT
    assert board.tree_path.name.endswith("_yang_tree.txt")
