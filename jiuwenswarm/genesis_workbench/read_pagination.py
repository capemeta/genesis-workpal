"""Bounded current-query traversal for a user-confirmed parameterized table read."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .task_planning import digest


class PageStop(Exception):
    """Stop a read without releasing a partial result."""


def require(condition: bool, reason: str = "READ_PAGE_INCOMPLETE") -> None:
    if not condition:
        raise PageStop(reason)


@dataclass(frozen=True)
class Page:
    signature: str
    rows: list[dict[str, Any]]
    turn: dict[str, str]
    current: int
    pages: int
    total: int
    query: str

    @staticmethod
    def from_scan(scan: dict[str, Any], signature: str) -> Page:
        pager = scan.get("pager")
        rows = scan.get("rows")
        require(
            isinstance(pager, dict) and isinstance(rows, list) and not scan.get("truncated")
            and all(isinstance(scan.get(k), str) and scan[k] for k in ("pageId", "pageUrl"))
            and all(
                isinstance(row, dict) and isinstance(row.get("rowStamp"), str) and 0 < len(row["rowStamp"]) <= 64
                and isinstance(row.get("rawKey"), str) and row["rawKey"].strip()
                for row in rows
            )
        )
        turn = scan.get("turn")
        require(
            isinstance(turn, dict) and set(turn) == {"scopeId", "pagerId", "turnId"}
            and all(isinstance(v, str) and 0 < len(v) <= 64 for v in turn.values())
            and type(pager.get("candidateCount")) is int and pager["candidateCount"] == 1 and pager.get("busy") is False
            and isinstance(pager.get("queryRef"), str) and bool(pager["queryRef"])
            and all(type(pager.get(key)) is int for key in ("current", "pageCount", "totalRows"))
        )
        current, pages, total = pager["current"], pager["pageCount"], pager["totalRows"]
        require(1 <= current <= pages and 0 < len(scan["rows"]) <= total)
        require(pager.get("nextState") == ("disabled" if current == pages else "enabled"), "COLLECTION_TOTAL_CONFLICT")
        query = digest([scan["pageId"], scan["pageUrl"], pager["queryRef"], turn["scopeId"], turn["pagerId"]])
        return Page(digest([signature, turn, pages, total]), scan["rows"], turn, current, pages, total, query)


@dataclass
class ReadTraversal:
    """Retain order and the original query. A wait can re-observe, never redispatch."""

    mode: str
    page_limit: int
    row_limit: int
    check_access: Callable[[], None]
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    seen: set[str] = field(default_factory=set, init=False)
    visible_prefix: list[dict[str, Any]] = field(default_factory=list, init=False)
    deadline: float = field(init=False)

    def __post_init__(self) -> None:
        require(self.mode in {"current_page", "read_next", "read_append"})
        self.deadline = self.clock() + 90 if self.mode != 'current_page' else float("inf")

    def check(self) -> None:
        self.check_access()
        require(self.clock() < self.deadline, "COLLECTION_TIMEOUT")

    def accept(self, page: Page, index: int) -> int:
        """Return the first unprocessed row. Never deduplicate a replacement as an append."""
        require(page.current == index, "COLLECTION_START_REQUIRED" if index == 1 else "COLLECTION_PAGE_GAP")
        require(page.pages <= self.page_limit, "PAGE_LIMIT_REACHED")
        require(page.total <= self.row_limit, "ROW_LIMIT_REACHED")
        require(page.pages <= page.total, "COLLECTION_TOTAL_CONFLICT")
        start = len(self.visible_prefix) if self.mode == "read_append" else 0
        require(page.rows[:start] == self.visible_prefix, "COLLECTION_SNAPSHOT_CHANGED")
        require(len(page.rows) > start, "NO_PAGE_PROGRESS")
        keys = {row["rawKey"] for row in page.rows[start:]}
        require(len(keys) == len(page.rows) - start and keys.isdisjoint(self.seen), "COLLECTION_DUPLICATE_KEY")
        require(len(self.seen) + len(keys) <= self.row_limit, "ROW_LIMIT_REACHED")
        self.seen.update(keys)
        remaining = page.pages - page.current
        require(len(self.seen) + remaining <= page.total, "COLLECTION_TOTAL_CONFLICT")
        if not remaining:
            require(len(self.seen) == page.total, "COLLECTION_TOTAL_CONFLICT")
        if self.mode == "read_append":
            self.visible_prefix = page.rows
        return start

    def advance(
        self, before: Page, turn: Callable[[dict[str, str]], dict[str, Any]], scan: Callable[[], Page | None],
    ) -> Page:
        """Send one guarded navigation action. Require two equal, settled observations."""
        self.check()
        result = turn(before.turn)
        require(
            isinstance(result, dict) and result.get("ok") is True and result.get("status") == "turn_sent"
            and result.get("turnId") == before.turn["turnId"], "PAGER_ACTION_FAILED",
        )
        until = min(self.deadline, self.clock() + 8)
        previous = None
        for _ in range(40):
            self.check()
            if self.clock() >= until:
                break
            self.sleep(0.2)
            self.check()
            if self.clock() >= until:
                break
            live = scan()
            if live is None or live.signature == before.signature:
                previous = None
                continue
            require(live.query == before.query, "COLLECTION_SCOPE_MISMATCH")
            require((live.total, live.pages) == (before.total, before.pages), "COLLECTION_TOTAL_CONFLICT")
            require(live.current in (before.current, before.current + 1), "COLLECTION_PAGE_GAP")
            if live.current == before.current or live.turn["turnId"] == before.turn["turnId"]:
                previous = None
                continue
            if previous == live.signature:
                self.check()
                require(self.clock() <= until, "COLLECTION_TIMEOUT")
                return live
            previous = live.signature
        raise PageStop("COLLECTION_TIMEOUT")
