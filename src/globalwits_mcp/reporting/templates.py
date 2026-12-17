"""YAML report template loader, date-window resolver, and split-query expander."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from globalwits_mcp.reporting.country_groups import CountryGroups, load_country_groups
from globalwits_mcp.reporting.hs_catalog import HSCatalog, load_hs_catalog
from globalwits_mcp.scraper.models import SearchQuery, TradeDirection

DateWindow = Literal[
    "last_7_days",
    "last_30_days",
    "last_90_days",
    "last_6_months",
    "last_12_months",
    "ytd",
    "previous_month",
    "previous_quarter",
    "previous_year",
    "previous_6_months",
    "previous_12_months",
    "custom",
]

SplitBy = Literal["none", "destination_country", "origin_country"]
SplitOutputMode = Literal["separate_files", "single_workbook"]

DEFAULT_OUTPUT_VIEWS: list[str] = [
    "summary",
    "by_customer",
    "by_supplier",
    "by_species",
    "monthly",
    "yoy",
    "shipments",
]


class ReportTemplate(BaseModel):
    """Configurable recurring report definition stored in configs/reports/*.yaml."""

    name: str
    title: str
    description: str = ""
    date_window: DateWindow = "last_6_months"
    hs_code: str | None = None
    hs_codes: list[str] = Field(default_factory=list)
    hs_category: str | None = None
    hs_expand_4digit: bool = Field(
        default=True,
        description="Auto-expand 4-digit HS prefixes (e.g. 4407) to 6-digit catalog codes for GTIS6.0 compatibility",
    )
    hs_auto_expand_to_8: bool = Field(
        default=True,
        description="No longer used (every matching row is read, whatever the code length); kept for saved templates",
    )
    product_desc: str | None = None
    buyer: str | None = None
    supplier: str | None = None
    origin_country: str | None = None
    origin_countries: list[str] = Field(default_factory=list)
    origin_group: str | None = None
    destination_country: str | None = None
    destination_countries: list[str] = Field(default_factory=list)
    destination_group: str | None = None
    country: str | None = None
    direction: TradeDirection = TradeDirection.ALL
    start_date: date | None = None
    end_date: date | None = None
    limit: int | None = Field(default=None, ge=1, le=500_000)
    top_n: int = Field(default=25, ge=3, le=100)
    output_prefix: str | None = None
    split_by: SplitBy = Field(
        default="none",
        description="Generate separate queries/outputs per destination_country or origin_country (e.g. ID, MY, TH, VN)",
    )
    split_output_mode: SplitOutputMode = Field(
        default="separate_files",
        description="'separate_files' (default: 1 .xlsx per split country) or 'single_workbook' (tabs in 1 .xlsx)",
    )
    output_views: list[str] = Field(
        default_factory=lambda: list(DEFAULT_OUTPUT_VIEWS),
        description="Configurable Excel views to include in the workbook",
    )
    classify_species: bool = Field(
        default=True,
        description="Run AI/LLM species classification on unique product descriptions for Purchaser x Species view",
    )
    reuse_saved_data: bool = Field(
        default=True,
        description="Keep fetched shipments month by month and fetch only the months not yet final on the next run",
    )
    ai_insights: bool = Field(
        default=True,
        description="Add an 'AI Insights' sheet: computed findings plus an AI-written brief (Antigravity CLI first)",
    )
    recipients: list[str] = Field(default_factory=list, description="Default email recipients (To)")
    cc: list[str] = Field(default_factory=list, description="Default CC email recipients")
    split_recipients: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Per-country-slice email recipients, e.g. {'ID': ['salesid@company.com']}",
    )


def resolve_date_window(window: DateWindow, today: date | None = None) -> tuple[date | None, date | None]:
    """Convert a relative date window name into (start_date, end_date)."""
    ref = today or date.today()
    if window == "last_7_days":
        return ref - timedelta(days=7), ref
    if window == "last_30_days":
        return ref - timedelta(days=30), ref
    if window == "last_90_days":
        return ref - timedelta(days=90), ref
    if window == "last_6_months":
        return ref - timedelta(days=180), ref
    if window == "last_12_months":
        return ref - timedelta(days=365), ref
    if window == "ytd":
        return date(ref.year, 1, 1), ref
    # Whole calendar periods before today: what a monthly / quarterly / yearly scheduled report covers.
    if window == "previous_month":
        end = date(ref.year, ref.month, 1) - timedelta(days=1)
        return date(end.year, end.month, 1), end
    if window == "previous_quarter":
        q_start_month = 3 * ((ref.month - 1) // 3) + 1
        end = date(ref.year, q_start_month, 1) - timedelta(days=1)
        return date(end.year, 3 * ((end.month - 1) // 3) + 1, 1), end
    if window == "previous_year":
        return date(ref.year - 1, 1, 1), date(ref.year - 1, 12, 31)
    if window in ("previous_6_months", "previous_12_months"):
        months = 6 if window == "previous_6_months" else 12
        end = date(ref.year, ref.month, 1) - timedelta(days=1)
        first = end.year * 12 + end.month - 1 - (months - 1)
        return date(first // 12, first % 12 + 1, 1), end
    return None, None


def build_query_from_template(
    template: ReportTemplate,
    today: date | None = None,
    catalog: HSCatalog | None = None,
    country_groups: CountryGroups | None = None,
) -> SearchQuery:
    """Resolve a ReportTemplate into a concrete SearchQuery with dates, HS codes, and countries expanded."""
    start, end = template.start_date, template.end_date
    if template.date_window != "custom" or (start is None and end is None):
        win_start, win_end = resolve_date_window(template.date_window, today=today)
        start = start or win_start
        end = end or win_end

    cat = catalog or load_hs_catalog()
    raw_hs: list[str] = ([template.hs_code] if template.hs_code else []) + list(template.hs_codes)
    if template.hs_category:
        raw_hs.extend(cat.codes_for_category(template.hs_category))
    resolved_hs = cat.expand_codes(raw_hs, expand_4digit=template.hs_expand_4digit)

    cg = country_groups or load_country_groups()
    origins = cg.expand(
        countries=([template.origin_country] if template.origin_country else []) + list(template.origin_countries),
        group=template.origin_group,
    )
    destinations = cg.expand(
        countries=(
            ([template.destination_country] if template.destination_country else [])
            + ([template.country] if template.country else [])
            + list(template.destination_countries)
        ),
        group=template.destination_group,
    )

    return SearchQuery(
        hs_code=resolved_hs[0] if len(resolved_hs) == 1 else None,
        hs_codes=resolved_hs,
        product_desc=template.product_desc,
        buyer=template.buyer,
        supplier=template.supplier,
        origin_countries=origins,
        destination_countries=destinations,
        direction=template.direction,
        start_date=start,
        end_date=end,
        limit=template.limit,
        auto_expand_to_8=template.hs_auto_expand_to_8,
    )


def expand_template_queries(
    template: ReportTemplate,
    today: date | None = None,
    catalog: HSCatalog | None = None,
    country_groups: CountryGroups | None = None,
) -> list[tuple[str, SearchQuery]]:
    """Return a list of (slice_label, SearchQuery) pairs respecting `template.split_by`."""
    cg = country_groups or load_country_groups()
    base = build_query_from_template(template, today=today, catalog=catalog, country_groups=cg)

    if template.split_by == "destination_country" and base.all_destination_countries:
        return [
            (
                cg.short_label(dest),
                base.model_copy(update={"destination_country": None, "country": None, "destination_countries": [dest]}),
            )
            for dest in base.all_destination_countries
        ]

    if template.split_by == "origin_country" and base.all_origin_countries:
        return [
            (
                cg.short_label(orig),
                base.model_copy(update={"origin_country": None, "origin_countries": [orig]}),
            )
            for orig in base.all_origin_countries
        ]

    return [("ALL", base)]


def load_templates(configs_dir: Path) -> dict[str, ReportTemplate]:
    """Load all YAML report templates from configs_dir."""
    templates: dict[str, ReportTemplate] = {}
    if not configs_dir.exists():
        return templates

    for path in sorted(configs_dir.glob("*.y*ml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "name" not in raw:
            raw["name"] = path.stem
        tmpl = ReportTemplate.model_validate(raw)
        templates[tmpl.name] = tmpl
    return templates


TRASH_DIRNAME = ".trash"


def template_files(configs_dir: Path) -> dict[str, Path]:
    """Map each template's name to the YAML file that defines it."""
    out: dict[str, Path] = {}
    if not configs_dir.exists():
        return out
    for path in sorted(configs_dir.glob("*.y*ml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            raw = {}
        out[str(raw.get("name") or path.stem)] = path
    return out


def trash_templates(configs_dir: Path, names: list[str], batch_id: str) -> tuple[list[str], list[str]]:
    """Move the named templates' files into configs/reports/.trash/<batch_id>/.

    Returns (moved_names, unknown_names). Nothing is deleted outright; restore_templates undoes it.
    """
    files = template_files(configs_dir)
    moved: list[str] = []
    unknown: list[str] = []
    dest = configs_dir / TRASH_DIRNAME / batch_id
    for name in names:
        src = files.get(name)
        if src is None:
            unknown.append(name)
            continue
        dest.mkdir(parents=True, exist_ok=True)
        src.replace(dest / src.name)
        moved.append(name)
    return moved, unknown


def list_trash_batches(configs_dir: Path) -> list[dict]:
    root = configs_dir / TRASH_DIRNAME
    if not root.exists():
        return []
    batches = []
    for d in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        files = sorted(f.stem for f in d.glob("*.y*ml"))
        if files:
            batches.append({"batch_id": d.name, "templates": files})
    return batches


def restore_templates(configs_dir: Path, batch_id: str) -> tuple[list[str], list[str]]:
    """Move a trash batch back. Returns (restored, skipped_because_a_file_with_that_name_exists)."""
    src_dir = configs_dir / TRASH_DIRNAME / batch_id
    restored: list[str] = []
    skipped: list[str] = []
    if not src_dir.is_dir():
        return restored, skipped
    for f in sorted(src_dir.glob("*.y*ml")):
        target = configs_dir / f.name
        if target.exists():
            skipped.append(f.stem)
            continue
        f.replace(target)
        restored.append(f.stem)
    if not any(src_dir.iterdir()):
        src_dir.rmdir()
    return restored, skipped
