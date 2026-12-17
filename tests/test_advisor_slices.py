"""Advisor slice summaries count bill-of-lading shipments, which carry no value."""

from datetime import date

from globalwits_mcp.reporting.advisor import _summarize_slice
from globalwits_mcp.scraper.models import ShipmentRecord


def _rec(dest: str, buyer: str, value: float) -> ShipmentRecord:
    return ShipmentRecord(shipment_date=date(2026, 6, 1), exporter="SBK SOCIETE BOIS DE KOULAMOUTOU", importer=buyer,
                          origin_country="GABON", destination_country=dest, value_usd=value, weight_kg=1000.0)


def test_shipments_without_value_still_show_their_destination_and_buyer() -> None:
    summary, _ = _summarize_slice("x", [_rec("DOMINICAN", "MADEVA", 500.0), _rec("BELGIUM", "VANDECASTEELE", 0.0),
                                        _rec("BELGIUM", "VANDECASTEELE", 0.0)])
    assert summary["shipments"] == 3 and summary["shipments_without_value"] == 2
    assert {d["name"]: d["shipments"] for d in summary["top_destinations"]} == {"Dominican": 1, "Belgium": 2}
    assert [b["name"] for b in summary["top_buyers"]][:1] == ["MADEVA"]
    assert {b["name"]: b["shipments"] for b in summary["top_buyers"]}["VANDECASTEELE"] == 2
