# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Check packaged app scripts against the Hub's publish rules."""

from pathlib import Path
import re

_SCRIPT_LIMIT = 64 * 1024
_JS_EXTENSIONS = {".js", ".mjs", ".cjs", ".ts"}
_SCRIPT_EXTENSIONS = _JS_EXTENSIONS | {".py", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd"}

# Keep these patterns aligned with SkillHub's validation/content_security.py.
_COMMON_RULES = (
    re.compile(
        r"\b(?:curl|wget|Invoke-WebRequest|iwr)\b[^\n|]*\|\s*(?:sudo\s+)?"
        r"(?:bash|sh|zsh|iex|Invoke-Expression)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:bash|sh|zsh)\s+-c\s+[\"'][^\"']*\b(?:curl|wget|Invoke-WebRequest)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\beval\s*\("),
)
_PY_RULES = _COMMON_RULES + (
    re.compile(r"\bexec\s*\("),
    re.compile(r"\bos\.system\s*\("),
    re.compile(r"\bos\.popen\s*\("),
    re.compile(
        r"\bsubprocess\.(?:run|Popen|call|check_call|check_output|getoutput|getstatusoutput)"
        r"\s*\([\s\S]{0,800}?\bshell\s*=\s*True\b"
    ),
)
_JS_RULES = _COMMON_RULES + (
    re.compile(r"\bnew\s+Function\s*\("),
    re.compile(r"""['"](?:node:)?child_process['"]\s*\)\s*\.\s*exec(?:Sync|File)?\s*\("""),
)
_SCRIPT_RULES = {".py": _PY_RULES, **dict.fromkeys(_JS_EXTENSIONS, _JS_RULES)}


class AppScriptValidationError(ValueError):
    """Report only blocked checks and relative file paths to the release drawer."""

    def __init__(self, issues: list[dict[str, str]]) -> None:
        super().__init__("APP_SCRIPT_VALIDATION_FAILED")
        self.issues = issues


def validate_app_publish_scripts(snapshot: Path) -> list[str]:
    """Validate app scripts and normalize oversized Python CRLF in the snapshot."""
    issues = []
    changes = []
    for script in sorted((snapshot / "scripts").rglob("*")):
        extension = script.suffix.casefold()
        if extension not in _SCRIPT_EXTENSIONS or not script.is_file():
            continue
        relative = script.relative_to(snapshot).as_posix()
        size = script.stat().st_size
        # Python uses universal newlines. Even all-CRLF input can't shrink by
        # more than half, so keep reads bounded before normalizing the copy.
        can_normalize = extension == ".py" and _SCRIPT_LIMIT < size <= 2 * _SCRIPT_LIMIT
        if size > _SCRIPT_LIMIT and not can_normalize:
            contents = None
        else:
            contents = script.read_bytes()
            if can_normalize:
                contents = contents.replace(b"\r\n", b"\n")
        if contents is None or len(contents) > _SCRIPT_LIMIT:
            issues.append({
                "code": "APP_PUBLISH_SCRIPT_TOO_LARGE",
                "detail_key": "assetPublish.errors.appScriptTooLarge",
                "path": relative,
            })
            continue
        text = contents.decode("utf-8", errors="replace")
        if any(pattern.search(text) for pattern in _SCRIPT_RULES.get(extension, _COMMON_RULES)):
            issues.append({
                "code": "APP_PUBLISH_SCRIPT_UNSUPPORTED_CONTENT",
                "detail_key": "assetPublish.errors.appScriptUnsupportedContent",
                "path": relative,
            })
            continue
        if can_normalize:
            script.write_bytes(contents)
            changes.append(f"{relative}: CRLF → LF")
    if issues:
        raise AppScriptValidationError(issues)
    return changes
