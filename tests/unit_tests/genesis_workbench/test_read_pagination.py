"""Terminal and transport invariants for parameterized reads."""

from dataclasses import replace

import pytest

from jiuwenswarm.genesis_workbench.read_pagination import Page, PageStop, ReadTraversal


def page(index: int, keys: str, total: int = 4, pages: int = 2) -> Page:
    return Page.from_scan({
        "turn": {"scopeId": "grid", "pagerId": "nav", "turnId": f"id{index}"},
        "pageId": "doc", "pageUrl": "https://orders.test/orders",
        "rows": [{"rawKey": k, "rowStamp": k} for k in keys],
        "pager": {
            "candidateCount": 1, "busy": False, "queryRef": "status=open",
            "current": index, "pageCount": pages, "totalRows": total,
            "nextState": "disabled" if index == pages else "enabled",
        },
    }, keys)


def traversal(mode: str = "read_next") -> ReadTraversal:
    return ReadTraversal(mode, 5, 10, lambda: None, lambda: 0, lambda delay: None)


@pytest.mark.parametrize(("mode", "keys", "reason"), [
    ("read_next", "bc", "COLLECTION_DUPLICATE_KEY"),
    ("read_next", "c", "COLLECTION_TOTAL_CONFLICT"),
    ("read_append", "acbd", "COLLECTION_SNAPSHOT_CHANGED"),
    ("read_append", "cd", "COLLECTION_SNAPSHOT_CHANGED"),
    ("read_append", "ab", "NO_PAGE_PROGRESS"),
    ("read_append", "abcd", ""),
    ("read_next", "cd", ""),
])
def test_progress_is_mode_specific(mode: str, keys: str, reason: str) -> None:
    read = traversal(mode)
    read.accept(page(1, "ab"), 1)
    if reason:
        with pytest.raises(PageStop, match=reason):
            read.accept(page(2, keys), 2)
    else:
        assert read.accept(page(2, keys), 2) == len(keys) - 2
        assert read.seen == set("abcd")


@pytest.mark.parametrize(("first", "reason"), [
    (page(2, "ab"), "COLLECTION_START_REQUIRED"),
    (page(1, "ab", 9, 6), "PAGE_LIMIT_REACHED"),
    (page(1, "ab", 11), "ROW_LIMIT_REACHED"),
    (page(1, "ab", 2), "COLLECTION_TOTAL_CONFLICT"),
])
def test_scope_rejected_before_action(first: Page, reason: str) -> None:
    with pytest.raises(PageStop, match=reason):
        traversal().accept(first, 1)


def test_transition_rechecks_access_and_never_retries_an_uncertain_click() -> None:
    before = page(1, "ab")
    after = page(2, "cd")
    turns = []

    def send(receipt: dict[str, str]) -> dict:
        turns.append(receipt)
        return {"ok": True, "status": "turn_sent", "turnId": receipt["turnId"]}

    read = traversal()
    with pytest.raises(PageStop, match="PAGER_ACTION_FAILED"):
        read.advance(before, lambda token: {}, lambda: after)
    with pytest.raises(PageStop, match="COLLECTION_TIMEOUT"):
        read.advance(before, send, lambda: before)
    assert turns == [before.turn]
    sequence = iter([None, before, after, None, after, after])
    assert read.advance(before, send, lambda: next(sequence)) == after
    assert len(turns) == 2
    with pytest.raises(PageStop, match="COLLECTION_SCOPE_MISMATCH"):
        read.advance(before, send, lambda: replace(after, query="changed"))

    def revoke() -> None:
        raise PermissionError

    def cancel() -> Page:
        read.check_access = revoke
        return after

    with pytest.raises(PermissionError):
        read.advance(before, send, cancel)
    assert len(turns) == 4
    with pytest.raises(PermissionError):
        read.advance(before, send, cancel)
    assert len(turns) == 4


def test_deadline_includes_the_last_observation() -> None:
    read = traversal()
    before = page(1, "ab")
    read.clock = lambda: 91
    with pytest.raises(PageStop, match="COLLECTION_TIMEOUT"):
        read.advance(before, lambda token: pytest.fail("late turn"), lambda: before)
