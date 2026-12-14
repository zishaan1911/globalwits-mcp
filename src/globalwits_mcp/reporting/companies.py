"""Merge the different spellings of one company into a single name.

Customs records name the same company many ways: "PT. APP TIMBER", "APP TIMBER", "AP/P TIMBER",
"CICON TIMBER A/S C/O FORESTRY TIMBER HOLDINGS LIMITED" and "CICON TIMBER AS". Names are matched
on a key that ignores legal forms (PT, CV, GmbH, Ltd, A/S...), punctuation, spacing and any
"C/O <agent>" part, then near-identical keys are merged (small typos). Names listed in
configs/company_aliases.yaml are merged as given, and that file can also keep two companies apart.
"""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
import re

import yaml

# Legal forms and company-type words, removed from the start or end of a name.
LEGAL_FORMS = {
    "PT", "PERSEROAN", "TERBATAS", "TBK", "CV", "UD", "FA", "KOPERASI",
    "LTD", "LIMITED", "CO", "COMPANY", "CORP", "CORPORATION", "INC", "INCORPORATED", "LLC", "LLP", "LP",
    "PLC", "PTE", "PTY", "SDN", "BHD", "BERHAD",
    "GMBH", "AG", "KG", "MBH", "UG", "EK",
    "SA", "SAS", "SARL", "SRL", "SPA", "SL", "SAU", "SC",
    "BV", "NV", "VOF",
    "AB", "AS", "ASA", "OY", "OYJ", "APS",
    "DOO", "DD", "SRO", "AS", "KFT", "ZRT", "JSC", "OOO", "ZAO", "SP", "ZOO",
    "DE", "RL", "CV", "SADECV", "SDERLDECV",
    "THE",
}
# Multi-word legal forms, matched on the cleaned name before tokens are dropped.
LEGAL_PHRASES = [
    r"\bS\s*DE\s*R\s*L\s*DE\s*C\s*V\b",
    r"\bS\s*A\s*DE\s*C\s*V\b",
    r"\bSP\s*Z\s*O\s*O\b",
    r"\bD\s*O\s*O\b",
    r"\bS\s*R\s*O\b",
    r"\bSDN\s*BHD\b",
    r"\bCO\s*LTD\b",
    r"\bA\s*/\s*S\b",
    r"\bB\s*V\b",
    r"\bN\s*V\b",
    r"\bS\s*A\b",
    r"\bS\s*L\b",
]
UNKNOWN = {"", "UNKNOWN", "N/A", "NA", "-", "NONE", "TO ORDER", "TO THE ORDER"}
FUZZY_RATIO = 0.92  # how alike two keys must be to merge (1.0 = identical)
FUZZY_MIN_LEN = 8  # short names are too risky to merge by similarity


def _strip_agent(name: str) -> str:
    """The company itself: "X C/O agent" -> X, "forwarder AS NVOCC FOR X" -> X."""
    m = re.search(r"\bAS\s+(?:AN?\s+)?(?:NVOCC|WOCC|OCC|AGENTS?|FORWARDERS?)\s+(?:FOR|OF)\s+(.+)$", name, re.IGNORECASE)
    if m:
        name = m.group(1)
    return re.split(r"\s+(?:C\s*/\s*O|C\.O\.|CARE OF|O/B|ON BEHALF OF|VIA)\s+", name, maxsplit=1, flags=re.IGNORECASE)[0]


def company_key(name: str) -> str:
    """A spelling-independent key for a company name ("" for unknown)."""
    text = " ".join((name or "").upper().split())
    if text in UNKNOWN:
        return ""
    text = _strip_agent(text)
    text = text.replace("&", " AND ")
    text = re.sub(r"[^A-Z0-9/]+", " ", text)
    for phrase in LEGAL_PHRASES:
        text = re.sub(phrase, " ", text)
    tokens = text.replace("/", "").split()
    while tokens and tokens[0] in LEGAL_FORMS:
        tokens.pop(0)
    while tokens and tokens[-1] in LEGAL_FORMS:
        tokens.pop()
    if not tokens:  # the name was only a legal form: keep it as written
        tokens = re.sub(r"[^A-Z0-9]+", " ", text).split()
    return "".join(tokens)


def display_name(name: str) -> str:
    """Tidy one spelling for display: single spaces, no "C/O agent", "PT." as "PT"."""
    text = _strip_agent(" ".join((name or "").split())).strip(" ,;")
    return re.sub(r"^(PT|CV|UD)\.\s*", r"\1 ", text, flags=re.IGNORECASE)


def _digits(key: str) -> str:
    return "".join(ch for ch in key if ch.isdigit())


def load_aliases(path: Path) -> tuple[dict[str, str], list[set[str]]]:
    """Read company_aliases.yaml: {"merge": {canonical: [spellings]}, "keep_apart": [[a, b], ...]}."""
    if not path.exists():
        return {}, []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    merge: dict[str, str] = {}
    for canonical, spellings in (data.get("merge") or {}).items():
        merge[company_key(str(canonical))] = str(canonical)
        for spelling in spellings or []:
            merge[company_key(str(spelling))] = str(canonical)
    apart = [{company_key(str(n)) for n in group} for group in (data.get("keep_apart") or [])]
    return {k: v for k, v in merge.items() if k}, apart


def canonical_names(
    names: list[str],
    aliases: dict[str, str] | None = None,
    keep_apart: list[set[str]] | None = None,
) -> dict[str, str]:
    """Map every name as written to one display name per company."""
    aliases = aliases or {}
    keep_apart = keep_apart or []
    counts = Counter(n for n in names if n is not None)
    keys = {n: company_key(n) for n in counts}

    # Union-find over keys: identical keys are already one company; merge near-identical ones.
    parent: dict[str, str] = {k: k for k in set(keys.values()) if k}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def apart(a: str, b: str) -> bool:
        return any(a in group and b in group for group in keep_apart)

    alias_groups: dict[str, list[str]] = {}
    for k in parent:
        if k in aliases:
            alias_groups.setdefault(aliases[k], []).append(k)
    for members in alias_groups.values():
        for other in members[1:]:
            parent[find(other)] = find(members[0])

    ordered = sorted(parent, key=lambda k: (k[:3], k))
    for i, a in enumerate(ordered):
        if len(a) < FUZZY_MIN_LEN or a in aliases:
            continue
        for b in ordered[i + 1:]:
            if b[:3] != a[:3]:
                break
            if len(b) < FUZZY_MIN_LEN or b in aliases or _digits(a) != _digits(b) or apart(a, b):
                continue
            if SequenceMatcher(None, a, b).ratio() >= FUZZY_RATIO:
                parent[find(b)] = find(a)

    # Display name per group: the alias when given, else the most used spelling.
    by_root: dict[str, Counter] = {}
    for name, count in counts.items():
        key = keys[name]
        if key:
            by_root.setdefault(find(key), Counter())[name] += count
    alias_by_root = {find(k): aliases[k] for k in parent if k in aliases}
    chosen: dict[str, str] = {}
    for root, spellings in by_root.items():
        alias = alias_by_root.get(root)
        if alias:
            chosen[root] = alias
            continue
        key_use = Counter()
        for n, c in spellings.items():
            key_use[keys[n]] += c
        best = max(
            spellings,
            key=lambda n: (
                spellings[n],  # the most used spelling
                key_use[keys[n]],  # else one written like most others
                "C/O" not in n.upper(),
                bool(re.match(r"(PT|CV|UD)\b", n.upper())),  # else the formal "PT ..." form
                -len(n),
            ),
        )
        chosen[root] = display_name(best)

    return {name: (chosen[find(keys[name])] if keys[name] else "Unknown") for name in counts}


def aliases_path() -> Path:
    from globalwits_mcp.config import get_settings

    return get_settings().project_root / "configs" / "company_aliases.yaml"


def normalize_companies(names_by_column: dict[str, list[str]]) -> dict[str, dict[str, str]]:
    """Canonical names per column (e.g. purchasers, suppliers), using the aliases file if present."""
    try:
        aliases, keep_apart = load_aliases(aliases_path())
    except Exception:  # a broken aliases file must not stop a report
        aliases, keep_apart = {}, []
    return {col: canonical_names(names, aliases, keep_apart) for col, names in names_by_column.items()}
