"""Typed domain models for GlobalWits GTIS6.0 trade data and queries."""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SessionExpiredError(RuntimeError):
    """Raised when the saved GlobalWits browser session is missing or expired."""


class RateLimitedError(RuntimeError):
    """Raised when GTIS6.0 triggers a frequency/unlock gate (code=50020)."""


class TradeDirection(str, Enum):
    IMPORT = "import"
    EXPORT = "export"
    ALL = "all"


class SearchQuery(BaseModel):
    """Parameters for filtering trades in GTIS6.0 Trade Search -> Condition Setting."""

    hs_code: str | None = Field(default=None, description="Single HS code prefix or exact code (e.g. '44079990')")
    hs_codes: list[str] = Field(default_factory=list, description="Multiple HS codes to query together as tags")
    product_desc: str | None = Field(default=None, description="Product description keyword")
    buyer: str | None = Field(default=None, description="Importer / buyer / consignee name")
    supplier: str | None = Field(default=None, description="Exporter / supplier / shipper name")
    origin_country: str | None = Field(default=None, description="Single country of origin")
    origin_countries: list[str] = Field(default_factory=list, description="Multiple countries of origin")
    destination_country: str | None = Field(default=None, description="Single destination / purchasing country")
    destination_countries: list[str] = Field(default_factory=list, description="Multiple destination / purchasing countries")
    country: str | None = Field(default=None, description="General country filter (trade database country)")
    direction: TradeDirection = Field(default=TradeDirection.ALL, description="Import, export, or all")
    start_date: date | None = Field(default=None, description="Start date (inclusive, YYYY-MM-DD)")
    end_date: date | None = Field(default=None, description="End date (inclusive, YYYY-MM-DD)")
    limit: int | None = Field(default=None, ge=1, le=500_000, description="Optional max shipment rows (None = fetch all matching rows)")
    auto_expand_to_8: bool = Field(
        default=True,
        description="No longer used (every matching row is read, whatever the code length); kept for saved queries",
    )

    @property
    def all_hs_codes(self) -> list[str]:
        """Return deduplicated list of HS codes from hs_code and hs_codes."""
        seen: set[str] = set()
        result: list[str] = []
        candidates = ([self.hs_code] if self.hs_code else []) + list(self.hs_codes)
        for code in candidates:
            cleaned = str(code).strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
        return result

    @property
    def all_origin_countries(self) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        candidates = ([self.origin_country] if self.origin_country else []) + list(self.origin_countries)
        for c in candidates:
            cleaned = str(c).strip().upper()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
        return result

    @property
    def all_destination_countries(self) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        candidates = (
            ([self.destination_country] if self.destination_country else [])
            + ([self.country] if self.country else [])
            + list(self.destination_countries)
        )
        for c in candidates:
            cleaned = str(c).strip().upper()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
        return result


class ShipmentRecord(BaseModel):
    """Normalized shipment record parsed from a GTIS6.0 export or XHR response."""

    shipment_date: date | None = None
    hs_code: str = ""
    product_desc: str = ""
    species: str = ""
    importer: str = ""
    exporter: str = ""
    origin_country: str = ""
    destination_country: str = ""
    origin_port: str = ""
    destination_port: str = ""
    quantity: float | None = None
    quantity_unit: str = ""
    weight_kg: float | None = None
    value_usd: float | None = None
    bill_of_lading: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)


class PartnerSummary(BaseModel):
    name: str
    shipments: int
    total_value_usd: float
    total_weight_kg: float


class CompanyProfile(BaseModel):
    """Aggregated trade profile for a buyer or supplier."""

    company_name: str
    role: str = Field(description="'buyer', 'supplier', or 'both'")
    total_shipments: int = 0
    total_value_usd: float = 0.0
    total_weight_kg: float = 0.0
    first_shipment_date: date | None = None
    last_shipment_date: date | None = None
    top_partners: list[PartnerSummary] = Field(default_factory=list)
    top_hs_codes: list[dict[str, Any]] = Field(default_factory=list)
    active_countries: list[str] = Field(default_factory=list)


class AuthStatus(BaseModel):
    """Result of checking whether the saved GlobalWits Playwright session is valid."""

    authenticated: bool
    storage_state_exists: bool
    portal_url: str
    current_url: str | None = None
    message: str
    auto_login_configured: bool = False
