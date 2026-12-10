"""Country group loader and GTIS6.0 country name normalizer."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

COUNTRY_SHORT_CODES: dict[str, str] = {
    "INDONESIA": "ID",
    "MALAYSIA": "MY",
    "THAILAND": "TH",
    "VIETNAM": "VN",
    "UNITED STATES": "US",
    "UNITED KINGDOM": "UK",
    "NEW ZEALAND": "NZ",
}


class CountryGroups(BaseModel):
    aliases: dict[str, str] = Field(default_factory=dict)
    groups: dict[str, list[str]] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)

    def normalize(self, name: str) -> str:
        cleaned = " ".join(str(name).strip().split()).upper()
        return self.aliases.get(cleaned, cleaned)

    def expand(self, countries: list[str] | None = None, group: str | None = None) -> list[str]:
        raw: list[str] = []
        if group:
            key = group.strip().lower()
            if key not in self.groups:
                raise KeyError(f"Unknown country group '{group}'. Available: {sorted(self.groups.keys())}")
            raw.extend(self.groups[key])
        if countries:
            raw.extend(countries)

        seen: set[str] = set()
        out: list[str] = []
        for item in raw:
            norm = self.normalize(item)
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
        return out

    def short_label(self, country_name: str) -> str:
        norm = self.normalize(country_name)
        return COUNTRY_SHORT_CODES.get(norm, norm.title().replace(" ", "_"))


def default_country_groups_path() -> Path:
    return Path(__file__).resolve().parents[3] / "configs" / "country_groups.yaml"


def load_country_groups(path: Path | None = None) -> CountryGroups:
    cfg_path = path or default_country_groups_path()
    if not cfg_path.exists():
        return CountryGroups()

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    aliases = {str(k).strip().upper(): str(v).strip().upper() for k, v in (raw.get("aliases") or {}).items()}
    groups: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for key, val in (raw.get("groups") or {}).items():
        labels[key] = str(val.get("label", key))
        groups[key] = [aliases.get(str(c).strip().upper(), str(c).strip().upper()) for c in (val.get("countries") or [])]
    return CountryGroups(aliases=aliases, groups=groups, labels=labels)
