"""Проверки отчёта целиком: какие запускать, уровень и порядок находок (architecture.md 9.4).

check_project — чистая функция от снимка проекта и итога сборки: ни базы, ни хранилища.
Её вызывают и настоящая ProjectTools (через checks/service.py), и фейк для тестов.
"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import get_args

from app.modules.checks import (
    elements,
    formatting,
    materials,
    pdf,
    structure,
    vkr_bibliography,
    vkr_fields,
    vkr_log,
    vkr_structure,
)
from app.modules.checks.context import BuildOutcome, Context, Found, Snapshot
from app.modules.checks.schemas import (
    CHECK_IDS,
    PDF_CHECKS,
    CheckFinding,
    CheckId,
    CheckLevel,
    CheckPlace,
    VkrCheckId,
)

type Rule = Callable[[Context], Iterable[Found]]

# Проверка → уровень и правило (сводка docs/checks.md).
RULES: dict[CheckId, tuple[CheckLevel, Rule]] = {
    "build-failed": ("error", pdf.build_failed),
    "section-empty": ("error", structure.section_empty),
    "placeholder": ("error", structure.placeholder),
    "caption-missing": ("error", elements.caption_missing),
    "caption-format": ("warning", elements.caption_format),
    "ref-broken": ("error", elements.ref_broken),
    "ref-missing": ("warning", elements.ref_missing),
    "ref-after": ("warning", elements.ref_after),
    "listing-too-long": ("warning", elements.listing_too_long),
    "file-missing": ("error", materials.file_missing),
    "code-not-in-materials": ("warning", materials.code_not_in_materials),
    "number-not-in-materials": ("warning", materials.number_not_in_materials),
    "heading-format": ("warning", formatting.heading_format),
    "list-format": ("warning", formatting.list_format),
    "formula-format": ("warning", formatting.formula_format),
    "bib-order": ("warning", formatting.bib_order),
    "manual-formatting": ("warning", formatting.manual_formatting),
    "title-empty": ("warning", structure.title_empty),
    "text-overflow": ("warning", pdf.text_overflow),
    "missing-glyph": ("warning", pdf.missing_glyph),
}
# Находки без файла: сначала сборка, потом профиль, потом поля работы.
_PLACES: tuple[CheckPlace, ...] = ("build", "profile", "fields", "file")
_THESIS_CUSTOM = {"section-empty", "title-empty", "bib-order", "ref-broken"}
_RANK = {check: index for index, check in enumerate((*CHECK_IDS, *get_args(VkrCheckId)))}


@dataclass(frozen=True)
class Assessment:
    findings: list[CheckFinding]
    context: Context
    structure: vkr_structure.Structure | None


def check_project(
    snapshot: Snapshot, checks: Collection[CheckId], build: BuildOutcome | None
) -> list[CheckFinding]:
    """Находки проверок checks по порядку (9.4). build — законченная сборка текущих файлов;
    None — проверки по PDF не запускаются."""
    return assess_project(snapshot, checks, build).findings


def assess_project(
    snapshot: Snapshot, checks: Collection[CheckId], build: BuildOutcome | None
) -> Assessment:
    context = Context(snapshot, build)
    thesis = snapshot.thesis
    enabled = checks if thesis is None else set(CHECK_IDS) - _THESIS_CUSTOM
    found: list[Found] = []
    for check in CHECK_IDS:
        if check not in enabled or (build is None and check in PDF_CHECKS):
            continue
        found.extend(RULES[check][1](context))
    structure = None
    if thesis is not None:
        structure = vkr_structure.inspect(context, thesis.stock_front)
        found.extend(structure.findings)
        found.extend(vkr_fields.title_findings(thesis))
        found.extend(vkr_fields.assignment_findings(thesis.data))
        position = structure.bibliography.start if structure.bibliography else None
        found.extend(vkr_bibliography.inspect(context, position))
        found.extend(vkr_bibliography.label_findings(context))
        found = vkr_log.merge_findings(context, found)
    order = {path: index for index, path in enumerate(context.report.files)}

    def key(item: tuple[int, Found]) -> tuple[int, int, str, int, int, int, int]:
        sequence, finding = item
        if finding.file is None:
            return (0, _PLACES.index(finding.place), "", 0, 0, _RANK[finding.check], sequence)
        file_rank = order.get(finding.file, len(order))
        line = finding.line or 0
        return (1, file_rank, finding.file, line, finding.position, _RANK[finding.check], sequence)

    findings = [
        _finding(finding, thesis is not None) for _, finding in sorted(enumerate(found), key=key)
    ]
    return Assessment(findings, context, structure)


def _finding(found: Found, thesis: bool) -> CheckFinding:
    level: CheckLevel = "warning"
    if found.level is not None:
        level = found.level
    elif not thesis or found.check == "build-failed":
        level = RULES[found.check][0]
    return CheckFinding(
        check=found.check,
        level=level,
        message=found.message,
        file=found.file,
        line=found.line,
        place=found.place,
        field=found.field,
    )
