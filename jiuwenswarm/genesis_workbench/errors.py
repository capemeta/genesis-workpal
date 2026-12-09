"""Domain errors for genesis_workbench."""

from __future__ import annotations

from typing import Any


class WorkbenchError(Exception):
    """Structured HTTP-mapped error raised by genesis_workbench services."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        """Serialize into the unified Genesis error response envelope."""
        payload: dict[str, Any] = {
            "error": {
                "code": self.code,
                "message": self.message,
            },
        }
        if self.detail is not None:
            payload["error"]["detail"] = self.detail
        return payload
