"""Read product specs (volume, grade, thickness, product type) out of customs shipment records.

Price per m³ is the main figure buyers review, but customs data rarely states it. The volume used
for it comes from, in order of trust:

1. "declared":  the quantity, when its unit is cubic metres (MTQ / M3 / CBM);
2. "description": a volume written in the goods description, e.g. "(SAWNTIMBER 27, 3130 M3)";
3. "dimensions": piece size times piece count, e.g. "(580 MM X 185 MM X 50MM) (1280 PCS)", or an
   area in m² times the stated thickness (veneer);
4. "estimated": the net weight divided by a typical density for the species (sawn timber at
   shipping moisture; logs heavier), which is only an approximation and is marked as such.

Grade and thickness are taken from the description when it states them ("RS BC GRADE, 54 MM",
"4/4 FAS", "1COM"); product type from the HS heading plus a few keywords.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from globalwits_mcp.scraper.models import ShipmentRecord

VOLUME_UNITS = {"MTQ", "M3", "M³", "CBM", "CUM", "CUBIC METER", "CUBIC METRE"}
BASIS_DECLARED = "Declared m³"
BASIS_DESCRIPTION = "m³ in description"
BASIS_DIMENSIONS = "Size × pieces"
BASIS_AREA = "m² × thickness"
AREA_UNITS = {"MTK", "M2", "M²", "SQM"}
BASIS_ESTIMATED = "Estimated from weight"

# Typical density at shipping moisture (kg/m³) for sawn timber. Longest name wins.
DENSITY_KG_M3: dict[str, float] = {
    "white oak": 760,
    "red oak": 740,
    "european oak": 720,
    "oak": 740,
    "beech": 720,
    "hornbeam": 780,
    "ash": 690,
    "walnut": 640,
    "hard maple": 740,
    "maple": 700,
    "cherry": 580,
    "birch": 650,
    "tulipwood": 460,
    "poplar": 460,
    "alder": 530,
    "radiata": 500,
    "pine": 520,
    "spruce": 450,
    "fir": 480,
    "douglas": 530,
    "larch": 590,
    "hemlock": 470,
    "cedar": 400,
    "teak": 660,
    "red meranti": 560,
    "white meranti": 600,
    "meranti": 580,
    "sapele": 640,
    "iroko": 650,
    "mahogany": 590,
    "eucalyptus": 750,
    "acacia": 650,
    "rubberwood": 600,
    "bamboo": 700,
    "tropical": 700,
}
DEFAULT_DENSITY = 650.0
LOG_DENSITY_FACTOR = 1.35  # logs ship green, much heavier than seasoned sawn timber
PLAUSIBLE_DENSITY = (250.0, 1400.0)  # kg/m³: used to sanity-check volumes read from text
# Prices per m³ outside this range are data errors (wrong unit or value at source): they stay in the
# totals but are left out of price averages and flagged for checking.
PLAUSIBLE_PRICE_M3 = (50.0, 50_000.0)

PRODUCT_BY_HS4: dict[str, str] = {
    "4401": "Chips / fuel wood",
    "4403": "Logs",
    "4404": "Hoopwood / poles",
    "4406": "Sleepers",
    "4407": "Sawn timber",
    "4408": "Veneer",
    "4409": "Mouldings / flooring",
    "4410": "Particleboard / OSB",
    "4411": "Fibreboard / MDF",
    "4412": "Plywood / LVL",
    "4415": "Pallets / packing",
    "4418": "Joinery / builders' woodwork",
    "4421": "Other wood articles",
    "9403": "Furniture",
}
PRODUCT_KEYWORDS: list[tuple[str, str]] = [
    (r"\bLOGS?\b", "Logs"),
    (r"\bVENEER", "Veneer"),
    (r"\bPLYWOOD\b|\bLVL\b", "Plywood / LVL"),
    (r"\bDECKING\b", "Decking"),
    (r"\bFLOOR", "Flooring"),
    (r"\bMOU?LDING\b(?!\s*(?:&\s*)?(?:BETTER|BTR))", "Mouldings"),
    (r"\bLAMELLA|\bGLULAM\b|\bFINGER[- ]?JOINT", "Laminated / finger-jointed"),
    (r"\bLUMBER\b|\bSAWN|\bTIMBER\b|\bBOARDS?\b|\bPLANKS?\b", "Sawn timber"),
]
FORM_KEYWORDS: list[tuple[str, str]] = [
    (r"\bUN-?EDGED\b|\bBOULES?\b", "unedged"),
    (r"\bSQUARE[- ]EDGED\b|(?<!UN-)(?<!UN )\bEDGED\b|\bS/E\b", "edged"),
    (r"\bKILN[- ]DRI?E?D\b|\bKD\b", "KD"),
    (r"\bAIR[- ]DR\w*\b|\bAD\b", "AD"),
    (r"\bGREEN\b|\bFRESH SAWN\b", "green"),
]

# Grades, most specific first. Each pattern maps to a display name.
GRADE_PATTERNS: list[tuple[str, str]] = [
    (r"\bFAS\s*/\s*1\s*F(?:ACE)?\b|\bFAS1F\b", "FAS/1F"),
    (r"\bF\s*1\s*F\b", "F1F"),
    (r"\bFAS\b", "FAS"),
    (r"\bSEL(?:ECT)?\s*(?:&|AND)\s*B(?:E?T)?T?E?R\b", "Sel & Btr"),
    (r"\b(?:NO\.?\s*|#\s*)?1\s*C(?:OM(?:MON)?)?\b(?!\w)", "#1 Common"),
    (r"\b(?:NO\.?\s*|#\s*)?2\s*A?\s*C(?:OM(?:MON)?)?\b(?!\w)", "#2 Common"),
    (r"\b(?:NO\.?\s*|#\s*)?3\s*[AB]?\s*C(?:OM(?:MON)?)?\b(?!\w)", "#3 Common"),
    (r"\bFACTORY\s+SELECT\b", "Factory Select"),
    (r"\bMOULDING\s*(?:&\s*)?BETTER\b", "Moulding & Btr"),
    (r"\bCLEAR\b", "Clear"),
    (r"\bPRIME\b", "Prime"),
    (r"\bRUSTIC\b", "Rustic"),
    (r"\bCABINET\b", "Cabinet"),
    (r"\bCHARACTER\b", "Character"),
    (r"\bSELECT\b", "Select"),
    (r"\b([A-D]\s*&\s*[A-D])\s+GRADE\b", None),
    (r"\b(QBC|QB|ABC|AB|BC|CD|A/B|B/C)\s+GRADE\b", None),  # None = use the captured text
    (r"\bGRADE\s*[:\-]?\s*([A-D](?:/?[A-D]){0,2}|[1-4])\b", None),
    (r"\b(QBC|QB|ABC)\b", None),
]

_DECIMAL_COMMA = re.compile(r"(\d+),\s?(\d+)")


@dataclass(frozen=True)
class Spec:
    product: str  # base product: "Sawn timber", "Veneer", "Logs", "Decking" ...
    form: str  # e.g. "unedged, KD"; "" when the description gives none
    grade: str
    thickness: str
    volume_m3: float | None
    volume_basis: str  # one of the BASIS_* values, or "" when unknown


def _upper(text: str) -> str:
    return " ".join((text or "").upper().split())


def density_for(species: str, product: str = "") -> float:
    name = (species or "").lower()
    density = DEFAULT_DENSITY
    for key in sorted(DENSITY_KG_M3, key=len, reverse=True):
        if key in name:
            density = DENSITY_KG_M3[key]
            break
    return density * (LOG_DENSITY_FACTOR if product == "Logs" else 1.0)


SAWN_REFINEMENTS = {"Decking", "Flooring", "Mouldings", "Laminated / finger-jointed"}


def product_type(desc: str, hs_code: str) -> str:
    """Product with its form, e.g. "Sawn timber (unedged, KD)"."""
    base, forms = product_and_form(desc, hs_code)
    if base in ("Sawn timber", "Decking", "Flooring", "Mouldings") and forms:
        return f"{base} ({', '.join(forms[:2])})"
    return base


def product_and_form(desc: str, hs_code: str) -> tuple[str, list[str]]:
    """The HS heading decides the broad type; keywords refine sawn timber or fill in a missing HS code."""
    text = _upper(desc)
    base = PRODUCT_BY_HS4.get((hs_code or "")[:4], "")
    if not base or base == "Sawn timber":
        for pattern, name in PRODUCT_KEYWORDS:
            if re.search(pattern, text) and (not base or name in SAWN_REFINEMENTS):
                base = name
                break
    base = base or "Other"
    forms: list[str] = []
    for pattern, label in FORM_KEYWORDS:
        if re.search(pattern, text) and label not in forms:
            forms.append(label)
    if base in ("Logs", "Veneer", "Plywood / LVL", "Particleboard / OSB", "Fibreboard / MDF"):
        forms = [f for f in forms if f in ("KD", "AD", "green")] if base == "Logs" else []
    return base, forms


def grade_of(desc: str) -> str:
    text = _upper(desc)
    for pattern, name in GRADE_PATTERNS:
        m = re.search(pattern, text)
        if m:
            return name or m.group(1).replace(" ", "")
    return ""


def _mm(value: float) -> str:
    return f"{value:g} mm"


def thickness_of(desc: str, product: str = "") -> str:
    if product == "Logs":
        return ""
    text = _upper(desc)
    # Explicit: THICKNESS 26 MM / THK: 26MM
    m = re.search(r"\b(?:THICKNESS|THICK|THK|TH)\s*[:=.]?\s*(\d{1,3}(?:[.,]\d+)?)\s*MM\b", text)
    if m:
        return _mm(float(m.group(1).replace(",", ".")))
    # North American quarters: 4/4, 5/4, 8/4 ... 16/4
    m = re.search(r"(?<![\d/])(\d{1,2})\s*/\s*4(?![\d/])\s*(?:\"|IN|INCH)?", text)
    if m and 3 <= int(m.group(1)) <= 16:
        q = int(m.group(1))
        return f'{q}/4" ({q * 25.4 / 4:.0f} mm)'
    # Veneer in fractions of an inch: "1/42 X 50 X 99 MM" is 1/42" thick
    m = re.search(r"(?<![\d/])1\s*/\s*(\d{2,3})(?![\d/])", text)
    if m and 8 <= int(m.group(1)) <= 120:
        d = int(m.group(1))
        return f'1/{d}" ({25.4 / d:.2f} mm)'
    # Dimensions "26 X 150 MM" / "26MM X 150MM": the first figure is the thickness
    m = re.search(r"\b(\d{1,3}(?:[.,]\d+)?)\s*(?:MM)?\s*[X*]\s*\d{1,4}(?:[.,]\d+)?\s*(?:MM)?(?:\s*[X*]\s*\d+)?\s*MM\b", text)
    if m:
        value = float(m.group(1).replace(",", "."))
        if 0.3 <= value <= 200:
            return _mm(value)
    # A lone "54 MM" (but not tariff wording such as "THICKNESS NOT EXCEEDING 6 MM")
    for m in re.finditer(r"\b(\d{1,3}(?:[.,]\d+)?)\s*MM\b", text):
        if re.search(r"(?:INFERIOR|MENOR|IGUAL|EQUAL|LESS THAN|NOT EXCEEDING|EXCEEDING|UP|MAX\.?|<|>|≤)\s*(?:A|TO)?\s*$", text[: m.start()]):
            continue
        value = float(m.group(1).replace(",", "."))
        if 0.3 <= value <= 200:
            return _mm(value)
    # Shorthand "BEECH KD 26M": two-digit millimetres written with a bare M
    m = re.search(r"\b(\d{2})\s?M\b(?!\s*(?:3|²|³|\^))", text)
    if m and 10 <= int(m.group(1)) <= 120:
        return _mm(float(m.group(1)))
    # Nominal softwood sizes "2X6": the first figure is the thickness in inches
    m = re.search(r"(?<![\d.])([1-8])\s?X\s?(\d{1,2})(?![\d.]|\s*MM)", text)
    if m:
        return f'{m.group(1)}" nominal'
    # Inches: 2" / 2 INCH
    m = re.search(r"\b(\d(?:\.\d+)?)\s*(?:\"|INCH(?:ES)?\b)", text)
    if m:
        inches = float(m.group(1))
        return f'{inches:g}" ({inches * 25.4:.0f} mm)'
    return ""


def _number_candidates(raw: str) -> list[float]:
    """Readings of a number that may use a decimal comma ("27, 3130") or thousands separators."""
    raw = raw.strip()
    out: list[float] = []
    if "," in raw and "." in raw:
        out.append(float(raw.replace(",", "")))  # 1,234.56
    elif "," in raw:
        head, tail = [p.strip() for p in raw.split(",", 1)]
        out.append(float(f"{head}.{tail}"))  # decimal comma (Indonesian customs style)
        if len(tail) == 3:
            out.append(float(f"{head}{tail}"))  # or a thousands separator
    else:
        out.append(float(raw))
    return [v for v in out if v > 0]


def volume_from_description(desc: str, weight_kg: float | None, expected_density: float) -> float | None:
    """A volume stated in the description, checked against the weight when there is one."""
    text = _upper(desc)
    num = r"(\d{1,6}(?:[.,]\s?\d{1,4})?)"
    unit = r"(?:M3|M\^3|M³|CBM|CUM|CU\.?\s?M|CUBIC\s+MET(?:ER|RE)S?)"
    candidates: list[float] = []
    for pattern in (rf"{num}\s*{unit}(?![A-Z0-9])", rf"(?<![A-Z]){unit}\s*[:=]?\s*{num}"):
        for m in re.finditer(pattern, text):
            candidates.extend(_number_candidates(m.group(1)))
    if not candidates:
        return None
    if not weight_kg:
        return candidates[0] if len(set(candidates)) == 1 else None
    lo, hi = PLAUSIBLE_DENSITY
    plausible = [v for v in candidates if lo <= weight_kg / v <= hi]
    if not plausible:
        return None
    # Closest to the expected density for this species.
    return min(plausible, key=lambda v: abs(weight_kg / v - expected_density))


_DIMS = re.compile(
    r"(\d{2,5}(?:[.,]\d+)?)\s*(?:MM)?\s*[X*]\s*(\d{2,4}(?:[.,]\d+)?)\s*(?:MM)?\s*[X*]\s*(\d{1,3}(?:[.,]\d+)?)\s*MM\b"
)
_PIECES = re.compile(r"\b(\d{1,7})\s*(?:PCS|PIECES|PC|LBR|BATANG)\b")


def volume_from_dimensions(
    desc: str, quantity: float | None, unit: str, weight_kg: float | None, expected_density: float
) -> float | None:
    """Volume from "580 MM X 185 MM X 50MM" and a piece count ("(1280 PCS)", or a PCS quantity)."""
    text = _upper(desc)
    dims = _DIMS.search(text)
    if not dims:
        return None
    pieces_m = _PIECES.search(text)
    if pieces_m:
        pieces = float(pieces_m.group(1))
    elif unit in ("PCS", "PCE", "NPR", "PC", "PIECES") and quantity:
        pieces = float(quantity)
    else:
        return None
    sides = sorted(float(d.replace(",", ".")) for d in dims.groups())
    volume = sides[0] * sides[1] * sides[2] / 1e9 * pieces
    if volume <= 0:
        return None
    if weight_kg:
        lo, hi = PLAUSIBLE_DENSITY
        if not lo <= weight_kg / volume <= hi:
            return None
    return volume


def spec_for(record: ShipmentRecord) -> Spec:
    desc = record.product_desc or ""
    product, forms = product_and_form(desc, record.hs_code)
    density = density_for(record.species, product)
    unit = (record.quantity_unit or "").strip().upper()

    volume: float | None = None
    basis = ""
    if unit in VOLUME_UNITS and record.quantity:
        volume, basis = float(record.quantity), BASIS_DECLARED
    if volume is None:
        found = volume_from_description(desc, record.weight_kg, density)
        if found:
            volume, basis = found, BASIS_DESCRIPTION
    if volume is None:
        found = volume_from_dimensions(desc, record.quantity, unit, record.weight_kg, density)
        if found:
            volume, basis = found, BASIS_DIMENSIONS
    thickness = thickness_of(desc, product)
    if volume is None and unit in AREA_UNITS and record.quantity:
        mm = re.match(r"([\d.]+) mm$", thickness) or re.search(r"\(([\d.]+) mm\)", thickness)
        if mm and float(mm.group(1)) > 0:
            volume, basis = float(record.quantity) * float(mm.group(1)) / 1000.0, BASIS_AREA
    if volume is None and record.weight_kg:
        volume, basis = float(record.weight_kg) / density, BASIS_ESTIMATED

    return Spec(
        product=product,
        form=", ".join(forms[:2]),
        grade=grade_of(desc),
        thickness=thickness,
        volume_m3=round(volume, 4) if volume else None,
        volume_basis=basis,
    )
