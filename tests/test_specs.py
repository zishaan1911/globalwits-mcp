"""Reading grade, thickness, product type and volume out of customs descriptions."""

from __future__ import annotations

import pytest

from globalwits_mcp.reporting import specs
from globalwits_mcp.reporting.species_classifier import fallback_classify_species
from globalwits_mcp.scraper.models import ShipmentRecord


@pytest.mark.parametrize(
    ("desc", "expected"),
    [
        ("EUROPEAN HORNBEAM SAWN TIMBER RS BC GRADE, 54 MM", "BC"),
        ("4/4 RED OAK FAS KD", "FAS"),
        ("WHITE OAK 1COM KD 4/4", "#1 Common"),
        ("INCENSE CEDAR MOULDING BETTER PENCIL 3X3", "Moulding & Btr"),
        ("OAK CHARACTER GRADE 26MM", "Character"),
        ("BIRDSEYE POPLAR A & B GRADE", "A&B"),
        ("STEAMED BEECH LUMBER", ""),
    ],
)
def test_grade(desc: str, expected: str) -> None:
    assert specs.grade_of(desc) == expected


@pytest.mark.parametrize(
    ("desc", "expected"),
    [
        ("EURO OAK 54 MM AD", "54 mm"),
        ("WHITE OAK 26 X 150 MM KD", "26 mm"),
        ("4/4 RED OAK FAS KD", '4/4" (25 mm)'),
        ("STEAMED BEECH KD 26M MARK", "26 mm"),
        ("C20100 WRC 2X6 MR PRIME", '2" nominal'),
        ("HOJA DE ENCINO PARA CHAPADO DE ESPESOR INFERIOR A 6MM", ""),
        ("OAK BOARDS 2 INCH", '2" (51 mm)'),
    ],
)
def test_thickness(desc: str, expected: str) -> None:
    assert specs.thickness_of(desc) == expected


def test_product_type_uses_hs_heading_and_keywords() -> None:
    assert specs.product_type("WHITE OAK LUMBER KD", "44079190") == "Sawn timber (KD)"
    assert specs.product_type("OAK UNEDGED BOULES KD", "44079190") == "Sawn timber (unedged, KD)"
    assert specs.product_type("OAK SLICED VENEER", "44083990") == "Veneer"
    assert specs.product_type("BEECH LOGS", "44039300") == "Logs"
    assert specs.product_type("CEDAR MOULDING BETTER", "44071910") == "Sawn timber"


def _rec(**kw) -> ShipmentRecord:
    base = dict(hs_code="44079190", species="Oak", value_usd=10000.0)
    base.update(kw)
    return ShipmentRecord(**base)


def test_volume_declared_in_cubic_metres() -> None:
    spec = specs.spec_for(_rec(quantity=12.5, quantity_unit="MTQ", weight_kg=9000))
    assert spec.volume_m3 == 12.5 and spec.volume_basis == specs.BASIS_DECLARED


def test_volume_from_description_with_decimal_comma() -> None:
    desc = "EUROPEAN HORNBEAM SAWN TIMBER RS BC GRADE, 54 MM (27, 9530 M3)"
    spec = specs.spec_for(_rec(product_desc=desc, species="Hornbeam", quantity=21.5, quantity_unit="TNE", weight_kg=21500))
    assert spec.volume_m3 == pytest.approx(27.953)
    assert spec.volume_basis == specs.BASIS_DESCRIPTION
    assert (spec.grade, spec.thickness) == ("BC", "54 mm")


def test_volume_from_piece_size_and_count() -> None:
    desc = "BIRDSEYE POPLAR A & B GRADE (580 MM X 185 MM X 50MM) (1280 PCS)"
    spec = specs.spec_for(_rec(product_desc=desc, species="Poplar", quantity=3.69, quantity_unit="TNE", weight_kg=3692))
    assert spec.volume_m3 == pytest.approx(0.58 * 0.185 * 0.05 * 1280, rel=1e-3)
    assert spec.volume_basis == specs.BASIS_DIMENSIONS


def test_volume_estimated_from_weight_as_last_resort() -> None:
    spec = specs.spec_for(_rec(product_desc="WHITE OAK LUMBER", species="White Oak", quantity=7.6, quantity_unit="TNE", weight_kg=7600))
    assert spec.volume_m3 == pytest.approx(10.0)
    assert spec.volume_basis == specs.BASIS_ESTIMATED


def test_no_volume_without_weight_or_size() -> None:
    spec = specs.spec_for(_rec(hs_code="44083990", product_desc="OAK VENEER", quantity=500, quantity_unit="MTK"))
    assert spec.volume_m3 is None and spec.volume_basis == ""


@pytest.mark.parametrize(
    ("desc", "species"),
    [
        ("EUROPEAN OAK SAWN TIMBER", "European Oak"),
        ("QUERCUS RUBRA LUMBER", "Red Oak"),
        ("AMERICAN WHITE OAK 4/4", "White Oak"),
        ("EUROPEAN HORNBEAM", "Hornbeam"),
        ("C20100 WRC 2X6", "Cedar"),
    ],
)
def test_species_split(desc: str, species: str) -> None:
    assert fallback_classify_species("44079190", desc) == species
