"""Official Czech Ministry of Transport (eTesty) category and license mappings."""

from __future__ import annotations

from dataclasses import dataclass

ALL_LICENSE_CATEGORIES: tuple[str, ...] = ("A", "B", "BE", "C", "CE", "D", "DE")


@dataclass(frozen=True)
class CzechCategorySpec:
    """Static metadata linking Bulletin, DLArea, and SampleTest category identifiers."""

    slug: str
    bulletin_id: str
    basket_scope_id: int
    dl_area_ids: tuple[int, ...]
    official_name: str
    short_name: str
    points_per_question: int
    exam_b_question_count: int


CZECH_CATEGORIES: tuple[CzechCategorySpec, ...] = (
    CzechCategorySpec(
        slug="traffic_rules",
        bulletin_id="52",
        basket_scope_id=9,
        dl_area_ids=(1,),
        official_name="Znalost pravidel provozu na pozemních komunikacích",
        short_name="Zákon č. 361/2000Sb. (Pravidla provozu na pozemních komunikacích)",
        points_per_question=2,
        exam_b_question_count=10,
    ),
    CzechCategorySpec(
        slug="safe_driving",
        bulletin_id="53",
        basket_scope_id=10,
        dl_area_ids=(2, 3, 4),
        official_name="Znalost zásad bezpečné jízdy a ovládání vozidla",
        short_name="Zásady bezpečné jízdy",
        points_per_question=2,
        exam_b_question_count=4,
    ),
    CzechCategorySpec(
        slug="traffic_signs",
        bulletin_id="54",
        basket_scope_id=11,
        dl_area_ids=(5,),
        official_name=(
            "Znalost dopravních značek, světelných a akustických signálů, výstražných světel, "
            "speciálních označení vozidel a osob, dopravních zařízení a zařízení pro provozní "
            "informace včetně náležitého chování řidiče, jež odpovídá jejich významu"
        ),
        short_name="Dopravní značky",
        points_per_question=1,
        exam_b_question_count=3,
    ),
    CzechCategorySpec(
        slug="traffic_situations",
        bulletin_id="55",
        basket_scope_id=12,
        dl_area_ids=(6,),
        official_name="Schopnost řešení dopravních situací",
        short_name="Řešení dopravních situací",
        points_per_question=4,
        exam_b_question_count=3,
    ),
    CzechCategorySpec(
        slug="vehicle_conditions",
        bulletin_id="56",
        basket_scope_id=13,
        dl_area_ids=(7,),
        official_name="Znalost předpisů o podmínkách provozu vozidel na pozemních komunikacích",
        short_name="Podmínky provozu vozidel",
        points_per_question=1,
        exam_b_question_count=2,
    ),
    CzechCategorySpec(
        slug="related_regulations",
        bulletin_id="57",
        basket_scope_id=14,
        dl_area_ids=(8,),
        official_name="Znalost předpisů souvisejících s provozem na pozemních komunikacích",
        short_name="Související předpisy",
        points_per_question=2,
        exam_b_question_count=2,
    ),
    CzechCategorySpec(
        slug="medical_aid",
        bulletin_id="58",
        basket_scope_id=15,
        dl_area_ids=(9,),
        official_name="Znalost zdravotnické přípravy",
        short_name="Zdravotnická příprava",
        points_per_question=1,
        exam_b_question_count=1,
    ),
)

BY_BULLETIN_ID: dict[str, CzechCategorySpec] = {c.bulletin_id: c for c in CZECH_CATEGORIES}
BY_BASKET_SCOPE_ID: dict[int, CzechCategorySpec] = {c.basket_scope_id: c for c in CZECH_CATEGORIES}
BY_SLUG: dict[str, CzechCategorySpec] = {c.slug: c for c in CZECH_CATEGORIES}

DLAREA_TO_CATEGORY: dict[int, CzechCategorySpec] = {
    area_id: spec for spec in CZECH_CATEGORIES for area_id in spec.dl_area_ids
}

# DLArea 2, 3, 4 partition Bulletin category 53 ("Zásady bezpečné jízdy") by license group.
# DLArea 1, 5, 6, 7, 8, 9 are shared across all license categories.
DLAREA_LICENSE_MAP: dict[int, tuple[str, ...]] = {
    1: ALL_LICENSE_CATEGORIES,
    2: ("A",),
    3: ("B", "BE"),
    4: ("C", "CE", "D", "DE"),
    5: ALL_LICENSE_CATEGORIES,
    6: ALL_LICENSE_CATEGORIES,
    7: ALL_LICENSE_CATEGORIES,
    8: ALL_LICENSE_CATEGORIES,
    9: ALL_LICENSE_CATEGORIES,
}

# Exam B official parameters from eTesty (/ro/Home/ & /co/DLTest/SampleTest/B)
EXAM_B_CONFIG_DEFAULTS = {
    "questionCount": 25,
    "maxPoints": 50,
    "passingPoints": 43,
    "durationMinutes": 30,
    "sourceUrl": "https://etesty.md.gov.cz/co/DLTest/SampleTest/B",
}


def resolve_license_categories(dl_area_ids: list[int] | set[int]) -> list[str]:
    """Return sorted unique license categories derived from DLArea memberships."""
    ordered: list[str] = []
    seen: set[str] = set()
    for area_id in sorted(dl_area_ids):
        for cat in DLAREA_LICENSE_MAP.get(area_id, ()):
            if cat not in seen:
                seen.add(cat)
                ordered.append(cat)
    # Canonical ordering matching ALL_LICENSE_CATEGORIES
    order_index = {name: idx for idx, name in enumerate(ALL_LICENSE_CATEGORIES)}
    return sorted(ordered, key=lambda x: order_index.get(x, 999))
