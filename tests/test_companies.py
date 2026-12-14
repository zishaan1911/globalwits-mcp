"""One display name per company, however customs records spell it."""

from __future__ import annotations

from pathlib import Path

from globalwits_mcp.reporting.companies import canonical_names, company_key, load_aliases


def test_spellings_of_one_company_merge() -> None:
    names = ["PT. APP TIMBER", "APP TIMBER", "AP/P TIMBER", "PT APP TIMBER", "pt app timber"]
    mapped = canonical_names(names)
    assert set(mapped.values()) == {"PT APP TIMBER"}


def test_agents_and_legal_forms_are_ignored() -> None:
    assert company_key("CICON TIMBER A/S C/O FORESTRY TIMBER HOLDINGS LIMITED") == company_key("CICON TIMBER AS")
    assert company_key("CAROLINA OCEAN LINES, INC., AS NVOCC FOR NORTHWEST HARDWOODS INC.") == company_key(
        "NORTHWEST HARDWOODS INC."
    )
    assert company_key("MADERAS TORRES S.A. DE C.V.") == company_key("MADERAS TORRES")
    assert company_key("EUROFOREST D.O.O.") == company_key("EUROFOREST")


def test_small_typos_merge_but_different_companies_do_not() -> None:
    mapped = canonical_names(["COLDWATER VENEER INC.", "COLDWATER VENNER INC", "KAYU LAPIS INDONESIA", "KAYU LAPIS ASLI"])
    assert mapped["COLDWATER VENNER INC"] == mapped["COLDWATER VENEER INC."]
    assert mapped["KAYU LAPIS INDONESIA"] != mapped["KAYU LAPIS ASLI"]
    # Numbered companies stay apart
    two = canonical_names(["TIMBER TRADING 1 LTD", "TIMBER TRADING 2 LTD"])
    assert len(set(two.values())) == 2


def test_most_used_spelling_is_shown() -> None:
    mapped = canonical_names(["PT. SAMAWOOD UTAMA"] * 5 + ["SAMAWOOD UTAMA"])
    assert mapped["SAMAWOOD UTAMA"] == "PT SAMAWOOD UTAMA"


def test_unknown_names() -> None:
    assert canonical_names(["", "UNKNOWN"]) == {"": "Unknown", "UNKNOWN": "Unknown"}


def test_aliases_file_merges_and_keeps_apart(tmp_path: Path) -> None:
    path = tmp_path / "company_aliases.yaml"
    path.write_text(
        "merge:\n  PT APP TIMBER:\n    - APPTI INDO\nkeep_apart:\n  - [ALPHA WOOD TRADING, ALPHA WOOD TRADERS]\n",
        encoding="utf-8",
    )
    aliases, apart = load_aliases(path)
    mapped = canonical_names(["APPTI INDO", "PT. APP TIMBER", "ALPHA WOOD TRADING", "ALPHA WOOD TRADERS"], aliases, apart)
    assert mapped["APPTI INDO"] == mapped["PT. APP TIMBER"] == "PT APP TIMBER"
    assert mapped["ALPHA WOOD TRADING"] != mapped["ALPHA WOOD TRADERS"]
