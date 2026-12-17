"""Trade-statistics rows (monthly totals, no companies) are not counted as shipments or companies."""

from datetime import date

from globalwits_mcp.mailer import _stats_line
from globalwits_mcp.reporting import excel_builder as eb
from globalwits_mcp.reporting.insights import compute_insights
from globalwits_mcp.scraper.models import ShipmentRecord
from globalwits_mcp.scraper.sources import is_statistics, source_name


def _stat_row(month: int, dest: str) -> ShipmentRecord:
    return ShipmentRecord(shipment_date=date(2026, month, 1), hs_code="44072998", origin_country="GABON",
                          destination_country=dest, value_usd=100_000.0, weight_kg=100_000.0, raw={"SID": "650"})


def test_sources_are_recognised() -> None:
    assert is_statistics("650") and is_statistics(181)
    assert not is_statistics("201") and not is_statistics("700") and not is_statistics(None)
    assert source_name("201") == "Dominican"


def test_statistics_rows_name_no_companies() -> None:
    df = eb._records_to_df([_stat_row(m, d) for m in range(1, 7) for d in ("FRANCE", "BELGIUM")])
    assert eb._named_count(df, "Purchaser") == 0 and eb._statistics_rows(df) == 12
    headlines = " ".join(f.headline for f in compute_insights(df).findings)
    assert "national trade statistics" in headlines and "shipment(s) are priced" not in headlines


def test_email_line_does_not_call_statistics_shipments() -> None:
    line = _stats_line({"total_shipments": 178, "statistics_rows": 178, "total_value_usd": 76980833,
                        "unique_buyers": 0, "unique_suppliers": 0})
    assert line.startswith("178 trade-statistics rows") and "shipments" not in line and "no company names" in line
    assert _stats_line({"total_shipments": 49, "statistics_rows": 0, "total_value_usd": 1, "unique_buyers": 16,
                        "unique_suppliers": 13}) == "49 shipments, $1, 16 customers, 13 suppliers"


def test_search_highlight_tags_are_removed() -> None:
    from globalwits_mcp.scraper.export_parser import parse_records_from_dicts

    rec = parse_records_from_dicts([{"ProductDesc1": 'OTHER TROPICAL WOOD <font color="red">SAWN</font> 6MM',
                                     "Dates": "2026-07-01", "HSCODE": "NONE"}])[0]
    assert rec.product_desc == "OTHER TROPICAL WOOD SAWN 6MM"


def test_statistics_are_not_added_to_shipments_of_the_same_trade() -> None:
    from globalwits_mcp.scraper.sources import without_double_counting

    shipment = ShipmentRecord(importer="BINH DUONG FURNITURE", value_usd=10.0, raw={"SID": "401"})
    stats = _stat_row(7, "VIETNAM")
    assert without_double_counting([shipment, stats]) == ([shipment], [stats])
    assert without_double_counting([stats]) == ([stats], [])  # only statistics: keep them
    assert without_double_counting([shipment]) == ([shipment], [])
