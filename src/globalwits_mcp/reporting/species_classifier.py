"""AI/LLM timber species classifier with persistent local cache and HS/keyword fallback."""

from __future__ import annotations

import asyncio

import json
import os
import re
from pathlib import Path
from typing import Any

from globalwits_mcp.reporting.llm import llm_json, llm_provider
from globalwits_mcp.scraper.models import ShipmentRecord

# Baseline HS 6-digit -> species fallback when no LLM API key is configured
HS_SPECIES_FALLBACK: dict[str, str] = {
    "440122": "Eucalyptus",
    "440321": "Pine",
    "440324": "Spruce / Fir",
    "440325": "Larch / Douglas Fir",
    "440326": "Larch / Douglas Fir",
    "440341": "Red Meranti",
    "440342": "Teak",
    "440349": "Tropical Hardwood",
    "440391": "Oak",
    "440393": "Beech",
    "440394": "Beech",
    "440395": "Birch",
    "440397": "Poplar",
    "440398": "Eucalyptus",
    "440711": "Pine",
    "440712": "Spruce / Fir",
    "440713": "SPF (Spruce-Pine-Fir)",
    "440714": "Hemlock / Fir",
    "440719": "Douglas Fir / Softwood",
    "440721": "Mahogany",
    "440722": "Balsa / Virola",
    "440723": "Teak",
    "440725": "Red Meranti",
    "440726": "White Meranti",
    "440727": "Sapele",
    "440728": "Iroko",
    "440791": "Oak",
    "440792": "Beech",
    "440793": "Maple",
    "440794": "Cherry",
    "440795": "Ash",
    "440796": "Birch",
    "440797": "Poplar",
    "440810": "Softwood Veneer",
    "440831": "Red Meranti",
    # Engineered wood panels (HS 4410-4412)
    "441011": "Particleboard",
    "441012": "OSB",
    "441019": "Particleboard / Wood Board",
    "441090": "Particleboard / Ligneous Board",
    "441112": "MDF (≤5mm)",
    "441113": "MDF (5–9mm)",
    "441114": "MDF (>9mm)",
    "441192": "HDF / High-Density Fibreboard",
    "441193": "Medium-Density Fibreboard",
    "441194": "Low-Density Fibreboard",
    "441210": "Bamboo Plywood",
    "441231": "Tropical Plywood",
    "441233": "Hardwood Plywood",
    "441234": "Hardwood Plywood",
    "441239": "Softwood Plywood",
    "441241": "Tropical LVL",
    "441242": "Hardwood LVL",
    "441249": "Softwood LVL",
    "441251": "Tropical Blockboard",
    "441252": "Hardwood Blockboard",
    "441259": "Softwood Blockboard",
    "441291": "Tropical Plywood / Panel",
    "441292": "Hardwood Plywood / Panel",
    "441299": "Plywood / Laminated Panel",
}

# Ordered species keyword regexes for deterministic fallback when LLM is unavailable
KEYWORD_SPECIES: list[tuple[str, str]] = [
    # Oak is split the way buyers price it: European, American white, American red.
    (r"\b(?:european|eur|french|german|polish|croatian|slavonian)\.?\s+(?:white\s+)?oak\b|\bquercus\s+(?:robur|petraea)\b", "European Oak"),
    (r"\b(?:red\s+oak|quercus\s+rubra|roble\s+rojo|encino\s+rojo)\b", "Red Oak"),
    (r"\b(?:white\s+oak|quercus\s+alba|encino\s+blanco|roble\s+blanco)\b", "White Oak"),
    (r"\b(?:quercus|oak|roble|encino)\b", "Oak"),
    (r"\b(?:fagus|beech|haya)\b", "Beech"),
    (r"\b(?:hornbeam|carpinus)\b", "Hornbeam"),
    (r"\b(?:fraxinus|ash|fresno)\b", "Ash"),
    (r"\b(?:radiata\s+pine|scots\s+pine|sylvestris|pinus|pine)\b", "Pine"),
    (r"\b(?:douglas\s+fir|pseudotsuga)\b", "Douglas Fir"),
    (r"\b(?:spruce|picea|fir|abies|spf)\b", "Spruce / Fir"),
    (r"\b(?:larch|larix)\b", "Larch"),
    (r"\b(?:birch|betula)\b", "Birch"),
    (r"\b(?:maple|acer|arce)\b", "Maple"),
    (r"\b(?:cherry|prunus|cerezo)\b", "Cherry"),
    (r"\b(?:walnut|juglans|nogal)\b", "Walnut"),
    (r"\b(?:poplar|tulipwood|liriodendron|populus|alamo)\b", "Poplar"),
    (r"\b(?:alder|alnus)\b", "Alder"),
    (r"\b(?:hickory|pecan|carya)\b", "Hickory"),
    (r"\b(?:teak|tectona)\b", "Teak"),
    (r"\b(?:meranti|shorea)\b", "Meranti"),
    (r"\b(?:merbau|intsia)\b", "Merbau"),
    (r"\b(?:sapele|entandrophragma)\b", "Sapele"),
    (r"\b(?:iroko|milicia)\b", "Iroko"),
    (r"\b(?:okoume|aucoumea)\b", "Okoume"),
    (r"\b(?:mahogany|khaya|swietenia)\b", "Mahogany"),
    (r"\b(?:eucalyptus)\b", "Eucalyptus"),
    (r"\b(?:acacia)\b", "Acacia"),
    (r"\b(?:rubberwood|hevea)\b", "Rubberwood"),
    (r"\b(?:paulownia)\b", "Paulownia"),
    (r"\b(?:rosewood|dalbergia)\b", "Rosewood"),
    (r"\b(?:bamboo)\b", "Bamboo"),
    (r"\b(?:hemlock|tsuga)\b", "Hemlock"),
    (r"\b(?:western\s+red\s+cedar|wrc|cedar|thuja|cedrus|cedro)\b", "Cedar"),
    (r"\b(?:cypress)\b", "Cypress"),
    # Engineered panel keywords (checked only when no solid wood species matched above)
    (r"\b(?:melamine\s+(?:faced\s+)?mdf|mrmdf|hmr\s*mdf|medium\s+density\s+fib(?:er|re)board|\bmdf\b)", "MDF"),
    (r"\b(?:high\s+density\s+fib(?:er|re)board|\bhdf\b)", "HDF"),
    (r"\b(?:oriented\s+strand\s+board|\bosb\b)", "OSB"),
    (r"\b(?:particle\s*board|chip\s*board|melamine\s+faced\s+chipboard|\bmfc\b)", "Particleboard"),
    (r"\b(?:laminated\s+veneer\s+lumber|\blvl\b)", "LVL"),
    (r"\b(?:block\s*board)\b", "Blockboard"),
    (r"\b(?:film\s+faced\s+plywood|marine\s+plywood|plywood)\b", "Plywood"),
]

LLM_SYSTEM_PROMPT = (
    "You are a timber trade specialist classifying customs shipment descriptions into concise, "
    "standardized wood species or engineered panel names (e.g., 'European Oak', 'White Oak', 'Red Oak', 'Oak', 'Beech', 'Hornbeam', 'Ash', 'Walnut', "
    "'Maple', 'Cherry', 'Birch', 'Poplar', 'Pine', 'Radiata Pine', 'Spruce / Fir', 'Douglas Fir', "
    "'Larch', 'Teak', 'Meranti', 'Sapele', 'Iroko', 'Mahogany', 'Eucalyptus', 'Acacia', 'Rubberwood', 'Bamboo'; "
    "or for engineered panels under HS 4410-4412 when no face species is stated: 'MDF (≤5mm)' for 441112, "
    "'MDF (5–9mm)' for 441113, 'MDF (>9mm)' for 441114, 'HDF / Fibreboard', 'Particleboard', 'OSB', "
    "'Tropical Plywood', 'Birch Plywood', 'Hardwood Plywood', 'Softwood Plywood', 'LVL'). "
    "If neither species nor panel type can be inferred from the description or HS code, return "
    "'Unspecified Timber'. Respond ONLY with a valid JSON object mapping each string index to its label."
)


def _cache_key(hs_code: str, product_desc: str) -> str:
    hs6 = "".join(ch for ch in (hs_code or "") if ch.isdigit())[:6]
    desc = " ".join((product_desc or "").strip().lower().split())[:200]
    return f"{hs6}|{desc}"


def load_species_cache(cache_path: Path) -> dict[str, str]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()}
    except Exception:
        return {}


def save_species_cache(cache_path: Path, cache: dict[str, str]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def fallback_classify_species(hs_code: str, product_desc: str) -> str:
    """Deterministic keyword + HS 6-digit fallback classifier."""
    text = (product_desc or "").lower()
    hs6 = "".join(ch for ch in (hs_code or "") if ch.isdigit())[:6]
    # For engineered panel HS codes (4410-4412), prefer the specific HS-code label (e.g. "MDF (≤5mm)",
    # "Tropical Plywood") over generic panel keywords when no solid wood species matched.
    if hs6 in HS_SPECIES_FALLBACK and hs6.startswith(("4410", "4411", "4412")) and not any(
        re.search(pat, text, flags=re.IGNORECASE) for pat, _ in KEYWORD_SPECIES[:-7]
    ):
        return HS_SPECIES_FALLBACK[hs6]
    for pattern, species in KEYWORD_SPECIES:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return species
    if hs6 in HS_SPECIES_FALLBACK:
        return HS_SPECIES_FALLBACK[hs6]
    return "Unspecified Timber"


# Batches sent at once (each agy call takes several seconds)
LLM_PARALLEL_BATCHES = 3


async def _classify_batch(items: dict[str, dict[str, str]]) -> dict[str, str]:
    parsed = await llm_json(LLM_SYSTEM_PROMPT, "Items to classify:\n" + json.dumps(items, ensure_ascii=False), timeout_s=45.0)
    return {str(k): str(v).strip() for k, v in parsed.items()}


async def classify_records_species(
    records: list[ShipmentRecord],
    cache_path: Path | None = None,
    overrides: dict[str, str] | None = None,
    use_llm: bool = True,
    batch_size: int = 40,
) -> dict[str, Any]:
    """Populate `record.species` on every ShipmentRecord using cache + LLM (or fallback).

    Returns classification metadata (total_unique, cached_hits, llm_classified, fallback_classified, provider).
    """
    cache = load_species_cache(cache_path) if cache_path else {}
    if overrides:
        for k, v in overrides.items():
            cache[k] = v

    unique_pairs: dict[str, tuple[str, str]] = {}
    for rec in records:
        if rec.species:
            continue
        key = _cache_key(rec.hs_code, rec.product_desc)
        if key not in unique_pairs:
            unique_pairs[key] = (rec.hs_code, rec.product_desc)

    uncached_keys = [k for k in unique_pairs if k not in cache]
    cached_hits = len(unique_pairs) - len(uncached_keys)
    llm_classified = 0
    fallback_classified = 0
    provider = "cache_only"

    llm = llm_provider()

    if uncached_keys and use_llm and llm:
        provider = llm
        gate = asyncio.Semaphore(LLM_PARALLEL_BATCHES)

        async def run_batch(batch_keys: list[str]) -> int:
            batch_payload = {
                str(idx): {"hs_code": unique_pairs[k][0], "product_desc": unique_pairs[k][1]}
                for idx, k in enumerate(batch_keys)
            }
            async with gate:
                try:
                    results = await _classify_batch(batch_payload)
                except Exception:
                    return 0  # this batch falls back to keywords, so a report never fails here
            done = 0
            for idx, k in enumerate(batch_keys):
                species = results.get(str(idx))
                if species:
                    cache[k] = species
                    done += 1
            return done

        counts = await asyncio.gather(
            *(run_batch(uncached_keys[i : i + batch_size]) for i in range(0, len(uncached_keys), batch_size))
        )
        llm_classified = sum(counts)

    # Fill any remaining uncached entries with deterministic HS + keyword fallback
    for k in uncached_keys:
        if k not in cache:
            hs_code, desc = unique_pairs[k]
            cache[k] = fallback_classify_species(hs_code, desc)
            fallback_classified += 1
            if provider == "cache_only":
                provider = "hs_keyword_fallback"

    if cache_path and (llm_classified > 0 or overrides):
        save_species_cache(cache_path, cache)

    for rec in records:
        if not rec.species:
            rec.species = cache[_cache_key(rec.hs_code, rec.product_desc)]

    return {
        "total_unique": len(unique_pairs),
        "cached_hits": cached_hits,
        "llm_classified": llm_classified,
        "fallback_classified": fallback_classified,
        "provider": provider,
    }


# Generic "Oak" shipped from Europe is European oak (Quercus robur / petraea). From North America
# it could be red or white oak, so it stays "Oak" there.
EUROPEAN_COUNTRIES = {
    "ALBANIA", "AUSTRIA", "BELARUS", "BELGIUM", "BOSNIA AND HERZEGOVINA", "BOSNIA & HERZEGOVINA", "BULGARIA",
    "CROATIA", "CZECH REPUBLIC", "CZECHIA", "DENMARK", "ESTONIA", "FINLAND", "FRANCE", "GERMANY", "GREECE",
    "HUNGARY", "IRELAND", "ITALY", "LATVIA", "LITHUANIA", "LUXEMBOURG", "MOLDOVA", "MONTENEGRO",
    "NETHERLANDS", "NORTH MACEDONIA", "NORWAY", "POLAND", "PORTUGAL", "ROMANIA", "SERBIA", "SLOVAKIA",
    "SLOVENIA", "SPAIN", "SWEDEN", "SWITZERLAND", "UKRAINE", "UNITED KINGDOM",
}


def refine_species_by_origin(species: str, origin_country: str) -> str:
    """Make a generic species specific where the origin settles it ("Oak" from France -> "European Oak")."""
    if species == "Oak" and (origin_country or "").strip().upper() in EUROPEAN_COUNTRIES:
        return "European Oak"
    return species
