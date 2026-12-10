"""Loader and lookup utilities for the Chapter 44 timber HS code catalog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class HSCodeEntry(BaseModel):
    code: str
    category: str
    category_label: str
    summary: str
    descriptions: list[str] = Field(default_factory=list)


class HSCatalog(BaseModel):
    """In-memory catalog of Chapter 44 HS codes grouped by product category."""

    categories: dict[str, str] = Field(default_factory=dict)  # key -> label
    entries: dict[str, HSCodeEntry] = Field(default_factory=dict)  # 6-digit code -> entry

    def codes_for_category(self, category: str) -> list[str]:
        cat = category.strip().lower()
        if cat not in self.categories:
            raise KeyError(f"Unknown HS category '{category}'. Available: {sorted(self.categories.keys())}")
        return sorted(code for code, e in self.entries.items() if e.category == cat)

    def lookup(self, hs_code: str) -> HSCodeEntry | None:
        """Look up an HS code by exact match or 6-digit prefix."""
        digits = "".join(ch for ch in str(hs_code) if ch.isdigit())
        if not digits:
            return None
        if digits in self.entries:
            return self.entries[digits]
        prefix6 = digits[:6]
        return self.entries.get(prefix6)

    def summary_by_category(self) -> list[dict[str, Any]]:
        out = []
        for key, label in self.categories.items():
            codes = self.codes_for_category(key)
            out.append({"category": key, "label": label, "code_count": len(codes), "codes": codes})
        return out

    def expand_codes(self, codes: list[str], expand_4digit: bool = True) -> list[str]:
        """Expand 4-digit HS prefixes (e.g. '4407') into matching 6-digit catalog codes when enabled."""
        seen: set[str] = set()
        out: list[str] = []
        for raw in codes:
            cleaned = "".join(ch for ch in str(raw) if ch.isdigit())
            if not cleaned:
                continue
            if expand_4digit and len(cleaned) == 4:
                matches = sorted(c for c in self.entries if c.startswith(cleaned))
                if matches:
                    for m in matches:
                        if m not in seen:
                            seen.add(m)
                            out.append(m)
                    continue
            if cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out


def default_catalog_path() -> Path:
    return Path(__file__).resolve().parents[3] / "configs" / "hs_catalog.yaml"


def load_hs_catalog(path: Path | None = None) -> HSCatalog:
    """Load the YAML HS code catalog."""
    catalog_path = path or default_catalog_path()
    if not catalog_path.exists():
        return HSCatalog()

    raw = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    categories: dict[str, str] = {}
    entries: dict[str, HSCodeEntry] = {}

    for cat_key, cat_data in (raw.get("categories") or {}).items():
        label = str(cat_data.get("label", cat_key))
        categories[cat_key] = label
        for code, info in (cat_data.get("codes") or {}).items():
            code_str = str(code).strip()
            entries[code_str] = HSCodeEntry(
                code=code_str,
                category=cat_key,
                category_label=label,
                summary=str(info.get("summary", "")),
                descriptions=list(info.get("descriptions") or []),
            )

    return HSCatalog(categories=categories, entries=entries)
