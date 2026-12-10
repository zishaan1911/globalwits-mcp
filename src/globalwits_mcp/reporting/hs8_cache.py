"""Persistent per-country cache of active 8-digit HS codes discovered from GTIS6.0."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def _digits_only(val: Any) -> str:
    return "".join(ch for ch in str(val or "") if ch.isdigit())


class HS8Cache:
    """Maps country scope -> 6-digit HS prefix -> sorted list of active 8-digit HS codes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, list[str]]] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self._data = {}
            return
        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            parsed: dict[str, dict[str, list[str]]] = {}
            for scope, mapping in raw.items():
                if not isinstance(mapping, dict):
                    continue
                parsed[str(scope).upper()] = {
                    str(k): sorted({str(v) for v in (vals or []) if len(_digits_only(v)) >= 8})
                    for k, vals in mapping.items()
                }
            self._data = parsed
        except Exception:
            self._data = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            yaml.safe_dump(self._data, sort_keys=True, allow_unicode=True),
            encoding="utf-8",
        )

    def record_from_raw_rows(self, country_scope: str, rows: list[dict[str, Any]]) -> list[str]:
        """Extract active 8-digit HS codes from GTIS6.0 JSON rows and persist them."""
        scope = (country_scope or "ALL").strip().upper()
        discovered: set[str] = set()
        for row in rows:
            raw_code = row.get("HSCODE8") or row.get("HSCODE") or row.get("hs_code") or ""
            digits = _digits_only(raw_code)
            if len(digits) >= 8:
                hs8 = digits[:8]
                hs6 = digits[:6]
                discovered.add(hs8)
                for target_scope in {scope, "ALL"}:
                    bucket = self._data.setdefault(target_scope, {})
                    existing = set(bucket.get(hs6, []))
                    if hs8 not in existing:
                        existing.add(hs8)
                        bucket[hs6] = sorted(existing)
        if discovered:
            self.save()
        return sorted(discovered)

    def lookup(self, hs6: str, country_scope: str = "ALL") -> list[str]:
        """Return cached 8-digit HS codes for a 6-digit prefix in country_scope (or fallback to ALL)."""
        key = _digits_only(hs6)[:6]
        if len(key) != 6:
            return []
        scope = (country_scope or "ALL").strip().upper()
        scoped = self._data.get(scope, {}).get(key)
        if scoped:
            return list(scoped)
        return list(self._data.get("ALL", {}).get(key, []))

    def expand_codes(self, codes: list[str], country_scope: str = "ALL") -> tuple[list[str], list[str]]:
        """Expand any 6-digit HS codes that have cached 8-digit entries.

        Returns `(expanded_codes, uncached_hs6_codes)`.
        """
        expanded: list[str] = []
        uncached: list[str] = []
        seen: set[str] = set()

        for raw in codes:
            digits = _digits_only(raw)
            if not digits:
                continue
            if len(digits) >= 8:
                if digits not in seen:
                    seen.add(digits)
                    expanded.append(digits)
            elif len(digits) == 6:
                cached = self.lookup(digits, country_scope=country_scope)
                if cached:
                    for c8 in cached:
                        if c8 not in seen:
                            seen.add(c8)
                            expanded.append(c8)
                else:
                    if digits not in seen:
                        seen.add(digits)
                        expanded.append(digits)
                    uncached.append(digits)
            else:
                if digits not in seen:
                    seen.add(digits)
                    expanded.append(digits)

        return expanded, uncached
