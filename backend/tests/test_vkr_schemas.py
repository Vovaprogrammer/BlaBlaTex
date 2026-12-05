"""Контракт черновика ВКР для мастера и шаблона."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.modules.projects.schemas import ProjectCreate
from app.modules.projects.vkr_schemas import VkrData, VkrDataPatch


def test_project_create_accepts_a_partial_assignment() -> None:
    body = ProjectCreate.model_validate(
        {
            "title": "Название проекта",
            "template_slug": "test-vkr",
            "fields": {},
            "vkr": {
                "title": {"topic": "Тема ВКР"},
                "assignment": {"rows": [{"question": "Обзор", "volume_percent": 12.5}, {}]},
            },
        }
    )

    assert body.vkr is not None
    assert body.vkr.title.supervisor is None
    assert body.vkr.assignment.rows[0].volume_percent == 12.5
    assert body.vkr.assignment.rows[1].question is None


def test_patch_distinguishes_clear_from_unset() -> None:
    patch = VkrDataPatch.model_validate({"title": {"reviewer": None, "consultants": []}})

    assert patch.model_dump(exclude_unset=True) == {"title": {"reviewer": None, "consultants": []}}


@pytest.mark.parametrize("value", [-1, 101, True, "25"])
def test_assignment_percent_has_numeric_bounds(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        VkrData.model_validate({"assignment": {"rows": [{"volume_percent": value}]}})

    assert error.value.errors()[0]["loc"] == ("assignment", "rows", 0, "volume_percent")


@pytest.mark.parametrize("value", [1_800_000_000, "2026-02-31", "2026-12-05T00:00:00"])
def test_assignment_rejects_non_calendar_dates(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        VkrData.model_validate({"assignment": {"issued_on": value}})

    assert error.value.errors()[0]["loc"] == ("assignment", "issued_on")


def test_assignment_uses_calendar_date() -> None:
    data = VkrData.model_validate({"assignment": {"issued_on": "2026-12-05"}})

    assert data.assignment.issued_on == date(2026, 12, 5)
    assert data.assignment.model_dump(mode="json")["issued_on"] == "2026-12-05"
