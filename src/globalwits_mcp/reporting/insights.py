"""Derived trade insights for a report slice, plus an optional LLM-written brief.

`compute_insights` is deterministic: it derives findings (concentration, momentum, new and
lapsed purchasers, supplier dependence, pricing outliers, lanes, data quality) straight from
the shipment rows. `generate_insights` adds an AI brief written by the configured LLM, which is
given only those computed facts and told not to invent numbers. Without an API key, or if the
call fails, the report still gets the computed findings.
"""

from __future__ import annotations

from datetime import date
import json
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

from globalwits_mcp.reporting.llm import llm_json, llm_model, llm_provider

Tone = Literal["positive", "negative", "warning", "neutral"]
UNSPECIFIED = {"Unspecified Timber", "Unknown", ""}


class Finding(BaseModel):
    category: str
    headline: str
    detail: str = ""
    tone: Tone = "neutral"


class AIBrief(BaseModel):
    summary: list[str] = Field(default_factory=list)
    opportunities: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    provider: str = ""
    model: str = ""


class InsightReport(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    tables: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    brief: AIBrief | None = None
    brief_status: str = "not_requested"
    # Facts handed to whoever writes the brief: an LLM here, or the agent in the MCP client
    brief_facts: dict[str, Any] | None = None

    def headlines(self, n: int = 6) -> list[str]:
        order = {"warning": 0, "negative": 1, "positive": 2, "neutral": 3}
        ranked = sorted(self.findings, key=lambda f: order.get(f.tone, 9))
        return [f.headline for f in ranked[:n]]


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def _usd(v: float) -> str:
    v = float(v or 0)
    sign, v = ("-" if v < 0 else ""), abs(v)
    if v >= 1e6:
        return f"{sign}${v / 1e6:,.2f}M"
    if v >= 1e3:
        return f"{sign}${v / 1e3:,.0f}K"
    return f"{sign}${v:,.0f}"


def _pct(v: float, signed: bool = False) -> str:
    return f"{v * 100:+.0f}%" if signed else f"{v * 100:.0f}%"


def _title(name: str) -> str:
    return str(name)[:60].strip()


def _hhi_label(hhi: float) -> str:
    if hhi >= 2500:
        return "highly concentrated"
    if hhi >= 1500:
        return "moderately concentrated"
    return "fragmented"


# ---------------------------------------------------------------------------
# Deterministic analysis
# ---------------------------------------------------------------------------


def _concentration(df: pd.DataFrame, col: str, total: float) -> dict[str, Any]:
    by = df.groupby(col)["Value (USD)"].sum().sort_values(ascending=False)
    by = by[~by.index.isin(UNSPECIFIED)]
    if by.empty or total <= 0:
        return {}
    shares = by / total
    return {
        "count": int(len(by)),
        "top_name": str(by.index[0]),
        "top_share": float(shares.iloc[0]),
        "top5_share": float(shares.head(5).sum()),
        "hhi": float(((shares * 100) ** 2).sum()),
    }


def _split_halves(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, date, date, date] | None:
    dated = df[df["Date"].notna()]
    if dated.empty:
        return None
    dates = pd.to_datetime(dated["Date"])
    start, end = dates.min(), dates.max()
    if (end - start).days < 56:
        return None
    mid = start + (end - start) / 2
    early = dated[dates < mid]
    recent = dated[dates >= mid]
    if early.empty or recent.empty:
        return None
    return early, recent, start.date(), mid.date(), end.date()


def compute_insights(df: pd.DataFrame, row_limit: int | None = None) -> InsightReport:
    """Derive findings and supporting tables from a report's shipment DataFrame."""
    report = InsightReport()
    if df.empty:
        report.findings.append(Finding(category="Data", headline="No shipments matched these filters.", tone="warning"))
        return report

    findings = report.findings
    tables = report.tables
    total = float(df["Value (USD)"].sum())
    n = len(df)
    m = report.metrics
    m.update({"shipments": n, "total_value_usd": round(total, 2), "avg_shipment_usd": round(total / n, 2) if n else 0})
    # Trade-statistics rows are monthly totals by HS code: no companies, no product, not shipments.
    stat_rows = df["Statistics"].astype(bool) if "Statistics" in df else pd.Series(False, index=df.index)
    row_word = "rows" if stat_rows.any() else "shipments"

    # --- Coverage: was the query truncated? -------------------------------------------------
    if row_limit and n >= row_limit:
        m["row_limit_hit"] = True
        findings.append(
            Finding(
                category="Coverage",
                headline=f"Results hit the {row_limit:,}-row limit, so totals understate the market.",
                detail="Run without a row cap or narrow the filters (one country, fewer HS codes) for complete figures.",
                tone="warning",
            )
        )

    # --- Concentration ----------------------------------------------------------------------
    for col, label in (("Purchaser", "Purchaser"), ("Supplier", "Supplier")):
        c = _concentration(df, col, total)
        if not c:
            continue
        m[f"{label.lower()}_concentration"] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()}
        level = _hhi_label(c["hhi"])
        findings.append(
            Finding(
                category="Concentration",
                headline=(
                    f"{label} base is {level}: {_title(c['top_name'])} takes {_pct(c['top_share'])} of value"
                    + (f"; the top 5 take {_pct(c['top5_share'])}." if c["count"] > 5 else f" (only {c['count']} {label.lower()}s).")
                ),
                detail=f"{c['count']} {label.lower()}s · HHI {c['hhi']:,.0f} (above 2,500 = highly concentrated).",
                tone="warning" if c["hhi"] >= 2500 else "neutral",
            )
        )

    # --- Momentum, risers/fallers, new & lapsed purchasers ----------------------------------
    halves = _split_halves(df)
    if halves:
        early, recent, start, mid, end = halves
        ev, rv = float(early["Value (USD)"].sum()), float(recent["Value (USD)"].sum())
        change = (rv - ev) / ev if ev else None
        m["period"] = {"start": str(start), "midpoint": str(mid), "end": str(end), "early_value": round(ev, 2), "recent_value": round(rv, 2)}
        if change is not None:
            m["period"]["change"] = round(change, 4)
            findings.append(
                Finding(
                    category="Momentum",
                    headline=(
                        f"Trade value {'rose' if change >= 0 else 'fell'} {_pct(abs(change))} in the recent half "
                        f"({_usd(rv)} since {mid:%d %b} vs {_usd(ev)} before)."
                    ),
                    detail="Halves split at the midpoint of the shipment dates. The latest month may still be filling in on GTIS6.0.",
                    tone="positive" if change > 0.1 else "negative" if change < -0.1 else "neutral",
                )
            )

        e_by = early.groupby("Purchaser")["Value (USD)"].sum()
        r_by = recent.groupby("Purchaser")["Value (USD)"].sum()
        both = pd.concat([e_by.rename("early"), r_by.rename("recent")], axis=1).fillna(0.0)
        both = both[~both.index.isin(UNSPECIFIED)]
        both["delta"] = both["recent"] - both["early"]

        risers = both[both["delta"] > 0].sort_values("delta", ascending=False).head(5)
        fallers = both[both["delta"] < 0].sort_values("delta").head(5)
        tables["purchaser_movers"] = [
            {"Purchaser": name, "Earlier $": round(r.early, 2), "Recent $": round(r.recent, 2), "Change $": round(r.delta, 2)}
            for name, r in pd.concat([risers, fallers]).iterrows()
        ]
        if not fallers.empty and ev > 0 and abs(fallers.iloc[0].delta) >= 0.05 * ev:
            low = fallers.iloc[0]
            findings.append(
                Finding(
                    category="Purchasers",
                    headline=f"Biggest decline: {_title(fallers.index[0])} ({_usd(low.delta)} vs the earlier half, {_usd(low.early)} → {_usd(low.recent)}).",
                    detail="A large account buying less. Check whether it moved to another supplier or origin.",
                    tone="negative",
                )
            )
        if not risers.empty:
            top = risers.iloc[0]
            findings.append(
                Finding(
                    category="Purchasers",
                    headline=f"Fastest-growing purchaser: {_title(risers.index[0])} (+{_usd(top.delta)} in the recent half).",
                    tone="positive",
                )
            )

        new = both[(both["early"] == 0) & (both["recent"] > 0)].sort_values("recent", ascending=False)
        lapsed = both[(both["early"] > 0) & (both["recent"] == 0)].sort_values("early", ascending=False)
        tables["new_purchasers"] = [{"Purchaser": k, "Recent $": round(v, 2)} for k, v in new["recent"].head(15).items()]
        tables["lapsed_purchasers"] = [{"Purchaser": k, "Earlier $": round(v, 2)} for k, v in lapsed["early"].head(15).items()]
        m["new_purchasers"] = int(len(new))
        m["lapsed_purchasers"] = int(len(lapsed))
        if len(new):
            findings.append(
                Finding(
                    category="Purchasers",
                    headline=f"{len(new)} new purchaser(s) appeared in the recent half, worth {_usd(new['recent'].sum())}; largest: {_title(new.index[0])}.",
                    detail="New = no shipments in the earlier half of this period. Worth a sales follow-up.",
                    tone="positive",
                )
            )
        if len(lapsed):
            findings.append(
                Finding(
                    category="Purchasers",
                    headline=f"{len(lapsed)} purchaser(s) went quiet in the recent half (previously {_usd(lapsed['early'].sum())}); largest: {_title(lapsed.index[0])}.",
                    detail="Lapsed = shipments earlier in the period, none recently. Check whether they switched supplier or origin.",
                    tone="warning",
                )
            )

        # Species mix shift
        e_sp = early.groupby("Species")["Value (USD)"].sum() / max(ev, 1)
        r_sp = recent.groupby("Species")["Value (USD)"].sum() / max(rv, 1)
        shift = (r_sp.reindex(r_sp.index.union(e_sp.index), fill_value=0) - e_sp.reindex(r_sp.index.union(e_sp.index), fill_value=0))
        shift = shift[~shift.index.isin(UNSPECIFIED)]
        if not shift.empty and shift.abs().max() >= 0.1:
            sp = shift.abs().idxmax()
            findings.append(
                Finding(
                    category="Species",
                    headline=f"{sp}'s share of value {'grew' if shift[sp] > 0 else 'shrank'} by {abs(shift[sp]) * 100:.0f} points in the recent half.",
                    tone="neutral",
                )
            )

    # --- Supplier dependence ----------------------------------------------------------------
    pair = df[~df["Purchaser"].isin(UNSPECIFIED) & ~df["Supplier"].isin(UNSPECIFIED)]
    if not pair.empty:
        pv = pair.groupby(["Purchaser", "Supplier"])["Value (USD)"].sum().reset_index()
        buyer_tot = pv.groupby("Purchaser")["Value (USD)"].transform("sum")
        pv["share"] = pv["Value (USD)"] / buyer_tot.where(buyer_tot > 0, 1)
        n_sup = pv.groupby("Purchaser")["Supplier"].transform("count")
        dep = pv[(pv["share"] >= 0.8) & (buyer_tot >= total * 0.01)].assign(buyer_total=buyer_tot, suppliers=n_sup)
        dep = dep.sort_values("buyer_total", ascending=False)
        tables["supplier_dependence"] = [
            {
                "Purchaser": r.Purchaser,
                "Main supplier": r.Supplier,
                "Share of purchaser $": round(float(r.share), 4),
                "Purchaser total $": round(float(r.buyer_total), 2),
                "Suppliers used": int(r.suppliers),
            }
            for r in dep.head(15).itertuples()
        ]
        m["single_source_purchasers"] = int(len(dep))
        if len(dep):
            r0 = dep.iloc[0]
            findings.append(
                Finding(
                    category="Suppliers",
                    headline=(
                        f"{len(dep)} purchaser(s) buy ≥80% from a single supplier, e.g. {_title(r0.Purchaser)} "
                        f"→ {_title(r0.Supplier)} ({_pct(r0.share)})."
                    ),
                    detail="Single-sourced buyers can be easier to win with a competitive alternative, or a supply risk if you are that supplier.",
                    tone="neutral",
                )
            )
        reach = pair.groupby("Supplier")["Purchaser"].nunique().sort_values(ascending=False)
        if len(reach) and reach.iloc[0] >= 3:
            findings.append(
                Finding(
                    category="Suppliers",
                    headline=f"Widest-reaching supplier: {_title(reach.index[0])}, selling to {int(reach.iloc[0])} purchasers.",
                    tone="neutral",
                )
            )

    # --- Pricing ($/kg) -----------------------------------------------------------------------
    # Statistics rows mix every species of an HS code, so a species median means nothing for them.
    priced = df[(df["Weight (kg)"] > 0) & (df["Value (USD)"] > 0) & ~stat_rows].copy()
    m["rows_with_weight"] = int(len(priced))
    if len(priced) >= 5:
        priced["usd_per_kg"] = priced["Value (USD)"] / priced["Weight (kg)"]
        stats = priced.groupby("Species")["usd_per_kg"].agg(["median", "count", "min", "max"])
        stats = stats[stats["count"] >= 3].sort_values("count", ascending=False)
        tables["price_by_species"] = [
            {"Species": sp, "Median $/kg": round(r["median"], 3), "Min $/kg": round(r["min"], 3), "Max $/kg": round(r["max"], 3), "Priced shipments": int(r["count"])}
            for sp, r in stats.head(12).iterrows()
        ]
        med = priced["Species"].map(stats["median"])
        priced["ratio"] = priced["usd_per_kg"] / med
        out = priced[(priced["ratio"] >= 3) | (priced["ratio"] <= 1 / 3)].copy()
        out["dev"] = out["ratio"].apply(lambda r: max(r, 1 / r) if r and r > 0 else 0)
        out = out.sort_values("dev", ascending=False)
        tables["price_outliers"] = [
            {
                "Date": str(r["Date"]) if r["Date"] is not None else "",
                "Purchaser": r["Purchaser"],
                "Supplier": r["Supplier"],
                "Species": r["Species"],
                "$/kg": round(float(r["usd_per_kg"]), 3),
                "Species median $/kg": round(float(r["usd_per_kg"] / r["ratio"]), 3),
                "Value $": round(float(r["Value (USD)"]), 2),
            }
            for _, r in out.head(10).iterrows()
        ]
        named = stats[~stats.index.isin(UNSPECIFIED)]
        if not named.empty:
            sp = named.index[0]
            findings.append(
                Finding(
                    category="Pricing",
                    headline=f"{sp} trades at a median {stats.loc[sp, 'median']:,.2f} $/kg across {int(stats.loc[sp, 'count'])} priced shipments.",
                    detail=f"Range {stats.loc[sp, 'min']:,.2f}–{stats.loc[sp, 'max']:,.2f} $/kg. See 'Price by species' below for others.",
                    tone="neutral",
                )
            )
        if len(out):
            findings.append(
                Finding(
                    category="Pricing",
                    headline=f"{len(out)} shipment(s) are priced over 3× above or below their species' median $/kg.",
                    detail="Often a unit/weight entry error, a different grade, or mislabelled species. Check before quoting from these.",
                    tone="warning",
                )
            )

    # --- Lanes ----------------------------------------------------------------------------------
    lanes = (
        df[~df["Origin Country"].isin(UNSPECIFIED) & ~df["Destination Country"].isin(UNSPECIFIED)]
        .groupby(["Origin Country", "Destination Country"])["Value (USD)"]
        .agg(["sum", "count"])
        .sort_values("sum", ascending=False)
    )
    if not lanes.empty and total > 0:
        tables["top_lanes"] = [
            {"Origin": o, "Destination": d, "Value $": round(r["sum"], 2), "Share": round(r["sum"] / total, 4), "Shipments": int(r["count"])}
            for (o, d), r in lanes.head(10).iterrows()
        ]
        (o, d), r = lanes.index[0], lanes.iloc[0]
        if len(lanes) > 1:
            findings.append(
                Finding(
                    category="Lanes",
                    headline=f"Top trade lane: {o.title()} → {d.title()} with {_pct(r['sum'] / total)} of value ({int(r['count'])} {row_word}).",
                    tone="neutral",
                )
            )

    # --- Data quality ---------------------------------------------------------------------------
    no_weight = float((df["Weight (kg)"] <= 0).mean())
    described = df[~stat_rows]
    # Trade statistics have no product description, so species can only come from shipments.
    unspecified = float(described["Species"].isin(UNSPECIFIED).mean()) if len(described) else 0.0
    m["data_quality"] = {"rows_missing_weight": round(no_weight, 4), "rows_unspecified_species": round(unspecified, 4)}
    issues = []
    if no_weight >= 0.2:
        issues.append(
            "No shipment records a weight, so there is no $/kg; prices are per m³ where volumes are given"
            if no_weight >= 0.999
            else f"{_pct(no_weight)} of shipments have no weight, so $/kg covers only the rest"
        )
    if unspecified >= 0.2:
        issues.append(f"{_pct(unspecified)} have no identifiable species")
    if stat_rows.any():
        issues.append(
            f"{_pct(float(stat_rows.mean()))} of rows are national trade statistics (monthly totals per product code), "
            "which name no companies and no product"
        )
    if issues:
        findings.append(
            Finding(
                category="Data quality",
                headline="; ".join(issues).capitalize() + ".",
                detail="Species comes from product descriptions; AI classification (the Antigravity CLI, agy, or an API key) classifies far more than the keyword fallback.",
                tone="warning",
            )
        )

    # Company names often end in "." (S.A. DE C.V.), which would double up at sentence end
    for f in findings:
        f.headline = f.headline.replace("..", ".")
    return report


# ---------------------------------------------------------------------------
# AI brief
# ---------------------------------------------------------------------------

BRIEF_SYSTEM_PROMPT = """You are a senior timber-trade analyst writing for APP Timber, a timber trading company
(logs, sawn timber, veneer and engineered wood) that sources from Europe, the Americas and Oceania and sells
into Southeast Asia, and also tracks Southeast Asian exports.

You receive pre-computed facts about one GTIS6.0 customs-data report. Write a concise brief for the sales and
sourcing team. Rules:
- Use ONLY the facts provided. Never invent numbers, companies, prices or trends.
- Name specific purchasers, suppliers, species and lanes when the facts support it.
- If the facts say results hit a row limit, or data quality is weak, say so where it affects a conclusion.
- Each bullet is one sentence, under 35 words, plain English, no markdown.
Respond with a JSON object: {"summary": [3-5 bullets], "opportunities": [2-4], "risks": [2-4], "actions": [3-5 concrete next steps]}."""


def brief_facts(df: pd.DataFrame, report: InsightReport, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """The compact, pre-computed facts a brief may be written from (no raw rows)."""
    return {
        "report": context or {},
        "metrics": report.metrics,
        "findings": [f.model_dump() for f in report.findings],
        "tables": {k: v[:8] for k, v in report.tables.items()},
        "top_species": df.groupby("Species")["Value (USD)"].sum().sort_values(ascending=False).head(8).round(2).to_dict(),
        "top_purchasers": df.groupby("Purchaser")["Value (USD)"].sum().sort_values(ascending=False).head(8).round(2).to_dict(),
        "top_suppliers": df.groupby("Supplier")["Value (USD)"].sum().sort_values(ascending=False).head(8).round(2).to_dict(),
    }


def brief_from_dict(raw: dict[str, Any], provider: str, model: str) -> AIBrief:
    def clean(key: str, limit: int) -> list[str]:
        vals = raw.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        return [str(x).strip() for x in vals if str(x).strip()][:limit]

    return AIBrief(
        summary=clean("summary", 6),
        opportunities=clean("opportunities", 5),
        risks=clean("risks", 5),
        actions=clean("actions", 6),
        provider=provider,
        model=model,
    )


async def generate_insights(
    df: pd.DataFrame,
    context: dict[str, Any] | None = None,
    row_limit: int | None = None,
    use_llm: bool = True,
) -> InsightReport:
    """Compute findings, then add an AI brief.

    The brief comes from the client's own model (MCP sampling) or an API key when available.
    Otherwise it is left "pending_agent" with its facts attached, for the agent in the client
    (e.g. Antigravity) to write and save with globalwits_save_ai_brief.
    """
    report = compute_insights(df, row_limit=row_limit)
    if not use_llm:
        report.brief_status = "disabled"
        return report
    if df.empty:
        report.brief_status = "no_data"
        return report

    report.brief_facts = json.loads(json.dumps(brief_facts(df, report, context), default=str))
    provider = llm_provider()
    if provider is None:
        report.brief_status = "pending_agent"
        return report
    try:
        raw = await llm_json(BRIEF_SYSTEM_PROMPT, json.dumps(report.brief_facts, ensure_ascii=False), temperature=0.2)
        report.brief = brief_from_dict(raw, provider, llm_model() or "")
        report.brief_status = "ok"
    except Exception:
        # The agent in the client can still write it from the attached facts
        report.brief_status = "pending_agent"
    return report
