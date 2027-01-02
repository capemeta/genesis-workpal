"""Strict contracts for WorkPal demonstrations."""

import re
from typing import Literal

from pydantic import Field, model_validator

from .verification import StrictModel


class PathDirHint(StrictModel):
    tag: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,23}$", max_length=24)
    classes: list[str] = Field(default_factory=list, max_length=4)
    nth: int = Field(ge=1, le=999)


class TableContextHint(StrictModel):
    inTable: bool = True
    columnHeader: str | None = Field(default=None, max_length=48)
    rowTag: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,15}$", max_length=16)


def safe_test_attribute(value: str, limit: int) -> bool:
    return bool(value and len(value) <= limit and value == " ".join(value.split()) and not re.search(
        r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]|://|@|[0-9]{7,}|[a-f0-9]{20}|"
        r"password|passcode|secret|credential|captcha|token|otp|验证码|密码|口令|密钥",
        value, re.IGNORECASE,
    ))


class RecordedControlHint(StrictModel):
    """Sanitized static structural hint for a recorded control. Never stores user input values."""

    tag: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,23}$", max_length=24)
    role: str | None = Field(default=None, max_length=32)
    accessibleName: str | None = Field(default=None, max_length=64)
    labelText: str | None = Field(default=None, max_length=64)
    idAttr: str | None = Field(default=None, max_length=80)
    testId: str | None = Field(default=None, max_length=80)
    stableClasses: list[str] = Field(default_factory=list, max_length=4)
    dataAttrs: dict[str, str] = Field(default_factory=dict, max_length=6)
    textExact: str | None = Field(default=None, max_length=64)
    tableContext: TableContextHint | None = None
    pathDirs: list[PathDirHint] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def check_sanitized(self) -> "RecordedControlHint":
        if self.testId is not None and not safe_test_attribute(self.testId, 80):
            raise ValueError("Invalid data-testid")
        if "data-test" in self.dataAttrs and not safe_test_attribute(self.dataAttrs["data-test"], 64):
            raise ValueError("Invalid data-test")
        for cls in self.stableClasses:
            if not cls or len(cls) > 48:
                raise ValueError("Invalid class token")
        for attr_name, attr_val in self.dataAttrs.items():
            if len(attr_name) > 40 or len(attr_val) > 64:
                raise ValueError("Invalid data attribute hint")
        return self


class TeachingStep(StrictModel):
    kind: Literal["click", "input", "select", "select_popup", "check", "uncheck", "clear", "enter", "manual"]
    frame: int = Field(ge=1, le=10000)
    frame_origin: Literal["main"] | None = None
    control: int = Field(ge=1, le=240)
    control_ref: str | None = Field(default=None, pattern=r"^c_[1-9][0-9]*_[1-9][0-9]*$", max_length=32)
    mark: Literal["pagination", "result"] | None = None
    target: str | None = Field(default=None, max_length=240)


class RecordingGap(StrictModel):
    after: int = Field(ge=0, le=240)
    reason: Literal["limit", "sensitive", "frame", "order", "navigation", "closed", "popup", "timeout",
                    "unsupported", "sequence", "pause", "download"]


class Teaching(StrictModel):
    version: Literal[3]
    steps: list[TeachingStep] = Field(max_length=240)
    gaps: list[RecordingGap] = Field(max_length=64)
    page_path: str | None = Field(default=None, max_length=160)
    controls: dict[str, RecordedControlHint] | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_steps(self) -> "Teaching":
        if not self.steps and not self.gaps or any(g.after > len(self.steps) for g in self.gaps):
            raise ValueError("Missing teaching evidence")
        if any(s.mark == "pagination" and s.kind != "click" for s in self.steps):
            raise ValueError("Pagination is only a click candidate")
        if self.controls is not None:
            for ref in self.controls:
                if not ref.startswith("c_") or len(ref) > 32:
                    raise ValueError("Invalid control reference")
            for step in self.steps:
                if step.control_ref and step.control_ref not in self.controls:
                    raise ValueError("Dangling control reference")
        for step in self.steps:
            if step.control_ref and step.control_ref != f"c_{step.frame}_{step.control}":
                raise ValueError("Mismatched recorded control reference")
        if self.page_path is not None and (not self.page_path.startswith("/") or any(ord(c) < 32 for c in self.page_path)):
            raise ValueError("Invalid page path")
        return self

    def check_mapping(self, targets: dict[str, str]) -> None:
        """Only bind typed inputs to existing read parameters, never promote recorded clicks."""
        if (self.gaps or len(self.steps) >= 240 or self.steps[-1].mark != "result"
                or sum(s.mark == "result" for s in self.steps) != 1):
            raise ValueError("Review the missing steps and the expected result")
        remaining = targets.copy()
        for step in self.steps:
            if step.kind in {"manual", "clear", "enter", "select_popup"}:
                raise ValueError("Manual review required")
            if step.kind in {"input", "select", "check", "uncheck"}:
                if not step.target or step.target not in remaining:
                    raise ValueError("Each input needs a distinct read parameter")
                expected = remaining.pop(step.target)
                if (step.kind in {"check", "uncheck"}) != (expected == "boolean"):
                    raise ValueError("Incompatible input type")
            elif step.target:
                raise ValueError("Unexpected parameter")
        if remaining:
            raise ValueError("Incomplete mapping")


class SaveTeaching(Teaching):
    scope: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(max_length=60)
    app_id: str
    agent_id: str
    mode: str
    read_only: bool
    base_id: str | None = Field(default=None, pattern=r"^wbd_[a-f0-9]{64}$")
