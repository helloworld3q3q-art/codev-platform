"""代码召回查询中的精确路径与符号意图。"""
from __future__ import annotations

import re
from dataclasses import dataclass


_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_LINE_SUFFIX = re.compile(r":\d+(?::\d+)?$")
_WRAPPING = "\"'`()[]{}<>,;"


@dataclass(frozen=True, slots=True)
class RecallQueryIntent:
    path_hints: tuple[str, ...]
    identifiers: tuple[str, ...]
    strict_paths: tuple[str, ...] = ()

    @classmethod
    def parse(cls, query: str, *, path: str | None = None) -> RecallQueryIntent:
        explicit = _normalize_paths([path] if path else [])
        inferred, remainder = _extract_paths(query)
        paths = explicit or inferred
        identifiers = tuple(dict.fromkeys(_IDENTIFIER.findall(remainder)))
        return cls(
            path_hints=tuple(paths),
            identifiers=identifiers,
            strict_paths=tuple(explicit),
        )

    def file_matches(self, file_path: str | None, *, strict: bool = False) -> bool:
        hints = self.strict_paths if strict else self.path_hints
        if not hints or not file_path:
            return False
        candidate = _local_path(file_path)
        return any(_same_or_suffix(candidate, hint) for hint in hints)

    def match_tier(self, name: str | None, file_path: str | None) -> int:
        path_match = self.file_matches(file_path)
        names = {identifier.casefold() for identifier in self.identifiers}
        name_match = bool(name) and str(name).casefold() in names
        if path_match and name_match:
            return 3
        if path_match:
            return 2
        return 1 if name_match else 0


def rank_by_exact_intent(hits: list, intent: RecallQueryIntent) -> list:
    """确定性 exact 分层；同层保持 RRF 或 reranker 的原顺序。"""
    return sorted(hits, key=lambda hit: -intent.match_tier(hit.name, hit.file))


def _extract_paths(query: str) -> tuple[list[str], str]:
    paths: list[str] = []
    remainder: list[str] = []
    for raw in str(query or "").split():
        token = raw.strip(_WRAPPING)
        path_token, suffix_identifier = _split_qualified_path(token)
        normalized = _normalize_path(path_token)
        if normalized is None:
            remainder.append(raw)
            continue
        paths.append(normalized)
        if suffix_identifier:
            remainder.append(suffix_identifier)
    return list(dict.fromkeys(paths)), " ".join(remainder)


def _split_qualified_path(token: str) -> tuple[str, str | None]:
    if "::" not in token:
        return token, None
    left, right = token.rsplit("::", 1)
    if _looks_like_path(left) and _IDENTIFIER.fullmatch(right):
        return left, right
    if _looks_like_path(right):
        return right, None
    return token, None


def _normalize_paths(values: list[str]) -> list[str]:
    paths = []
    for value in values:
        normalized = _normalize_path(value)
        if normalized is not None:
            paths.append(normalized)
    return list(dict.fromkeys(paths))


def _normalize_path(value: object) -> str | None:
    token = _LINE_SUFFIX.sub("", str(value or "").strip().strip(_WRAPPING))
    if not _looks_like_path(token):
        return None
    normalized = token.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    tag, sep, local = normalized.partition("::")
    if sep and "/" not in tag and _looks_like_path(local):
        normalized = local
    return normalized.strip("/")


def _looks_like_path(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if "/" not in normalized:
        return False
    leaf = normalized.rsplit("/", 1)[-1]
    leaf = _LINE_SUFFIX.sub("", leaf)
    return "." in leaf and not leaf.startswith(".")


def _local_path(value: str) -> str:
    normalized = str(value or "").replace("\\", "/").strip("/")
    tag, sep, local = normalized.partition("::")
    if sep and "/" not in tag:
        return local.strip("/")
    return normalized


def _same_or_suffix(candidate: str, hint: str) -> bool:
    return (
        candidate == hint
        or candidate.endswith(f"/{hint}")
        or hint.endswith(f"/{candidate}")
    )


__all__ = ["RecallQueryIntent", "rank_by_exact_intent"]
