from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr

from app.modules.builds.compiler import CompilerClient
from app.modules.builds.dependencies import get_api_compiler, get_enqueue
from app.modules.builds.service import run_queued_build
from app.modules.templates.registry import load_templates
from tests.fake_compiler import LOG, FakeCompiler
from tests.fake_events import FakeEvents
from tests.helpers import signed_up_client
from tests.test_checks_vkr import TEMPLATES
from tests.test_vkr_submissions import Scenario, bind, build, error
from tests.test_vkr_supervision import make_teacher


@pytest.fixture
async def thesis(live_app: FastAPI) -> AsyncIterator[Scenario]:
    live_app.state.settings.app_encryption_key = SecretStr(Fernet.generate_key().decode())
    live_app.state.templates = load_templates(TEMPLATES)
    async with (
        signed_up_client(live_app, "checks-owner") as owner,
        signed_up_client(live_app, "checks-teacher") as teacher,
    ):
        code = await make_teacher(live_app, teacher, "Иванов Иван Иванович")
        response = await owner.post(
            "/api/v1/projects",
            json={
                "title": "Синтетический нормоконтроль",
                "template_slug": "mtuci-vkr",
                "fields": {},
            },
        )
        assert response.status_code == 201, response.text
        project = f"/api/v1/projects/{response.json()['id']}"
        yield Scenario(owner, teacher, project, await bind(owner, project, code))


async def test_draft_warnings_are_saved_with_the_selected_build(
    live_app: FastAPI,
    thesis: Scenario,
) -> None:
    fake = FakeCompiler()
    compiler = fake.client()
    live_app.dependency_overrides[get_api_compiler] = lambda: compiler
    queued: list[UUID] = []

    async def enqueue(build_id: UUID) -> None:
        queued.append(build_id)

    live_app.dependency_overrides[get_enqueue] = lambda: enqueue
    checks = f"{thesis.project}/checks"
    waiting = await thesis.owner.post(checks)
    assert waiting.status_code == 200, waiting.text
    pending = waiting.json()
    assert pending["pdf_checked"] is False
    assert pending["errors_count"] == 0
    assert any(item["check"] == "vkr-assignment" for item in pending["findings"])
    [build_id] = queued
    assert str(build_id) == pending["build_id"]
    async with live_app.state.db_sessionmaker() as session:
        built = await run_queued_build(
            session, live_app.state.storage, compiler, FakeEvents(), build_id
        )
    assert built is not None and built.status == "ok"

    checked = await thesis.owner.post(checks)
    assert checked.status_code == 200, checked.text
    draft = checked.json()
    assert draft["pdf_checked"] and draft["build_id"] == str(build_id)
    assert draft["errors_count"] == 0
    assert (await thesis.teacher.post(checks)).status_code == 404

    response = await thesis.owner.post(thesis.submissions, json=thesis.payload(str(build_id)))
    assert response.status_code == 201, response.text
    report_url = f"{thesis.submissions}/{response.json()['id']}/report"
    original = (await thesis.teacher.get(report_url)).json()
    assert original["source_revision"] == built.vkr_source_revision
    document = original["documents"][0]
    assert document["document"] == "main" and document["build_id"] == str(build_id)
    assert all(not item["blocking"] for item in document["findings"])
    assert [
        (item["code"], item["message"], item["file"], item["line"])
        for item in document["findings"]
        if item["code"] != "compiler"
    ] == [
        (item["check"], item["message"], item["file"], item["line"]) for item in draft["findings"]
    ]

    await thesis.write("Глава после отправки.", "sections/analysis.tex")
    error(
        await thesis.owner.post(thesis.submissions, json=thesis.payload(str(build_id))),
        "stale_build",
    )
    assert (await thesis.teacher.get(report_url)).json() == original
    updated = (await thesis.owner.post(checks)).json()
    assert updated["pdf_checked"] is False
    assert updated["build_id"] != str(build_id)


@pytest.mark.parametrize("problem", ["failed", "unresolved", "log_missing", "pdf_missing"])
async def test_draft_reports_build_blockers(
    live_app: FastAPI,
    thesis: Scenario,
    problem: str,
) -> None:
    fake = FakeCompiler()
    if problem == "failed":
        fake.result.update(status="error", exit_code=1)
    if problem == "unresolved":
        fake.files["output.log"] = (
            b"LaTeX Warning: Citation 'lost' on page 6 undefined on input line 3.\n"
            b"LaTeX Warning: There were undefined references.\n" + LOG
        )
        await thesis.write(
            "\\section*{Заключение}\n\nТекст \\cite{lost}.", "sections/conclusion.tex"
        )
    compiler = fake.client()
    live_app.dependency_overrides[get_api_compiler] = lambda: compiler
    built = await build(live_app, thesis, compiler)
    if problem in {"log_missing", "pdf_missing"}:
        sha = built.log_sha256 if problem == "log_missing" else built.pdf_sha256
        assert sha is not None
        await live_app.state.storage.delete(sha)

    response = await thesis.owner.post(f"{thesis.project}/checks")
    assert response.status_code == 200, response.text
    checked = response.json()
    assert checked["pdf_checked"] and checked["build_id"] == str(built.id)
    [finding] = [item for item in checked["findings"] if item["level"] == "error"]
    if problem == "unresolved":
        assert finding["check"] == "ref-broken"
        assert finding["file"] == "sections/conclusion.tex" and finding["line"] == 3
        reason = "unresolved_references"
    else:
        assert finding["check"] == "build-failed"
        assert not any(item["check"] == "vkr-pages" for item in checked["findings"])
        reason = "artifact_missing" if problem == "pdf_missing" else "build_unavailable"
    error(await thesis.owner.post(thesis.submissions, json=thesis.payload(str(built.id))), reason)


async def test_missing_synctex_is_a_warning(live_app: FastAPI, thesis: Scenario) -> None:
    compiler = FakeCompiler().client()
    live_app.dependency_overrides[get_api_compiler] = lambda: compiler
    built = await build(live_app, thesis, compiler)
    assert built.synctex_sha256 is not None
    await live_app.state.storage.delete(built.synctex_sha256)

    response = await thesis.owner.post(thesis.submissions, json=thesis.payload(str(built.id)))
    assert response.status_code == 201, response.text
    report_url = f"{thesis.submissions}/{response.json()['id']}/report"
    report = (await thesis.teacher.get(report_url)).json()
    [finding] = [item for item in report["documents"][0]["findings"] if item["code"] == "vkr-pages"]
    assert finding["level"] == "warning" and finding["blocking"] is False


@pytest.mark.compiler
@pytest.mark.parametrize("with_figure", [False, True])
async def test_real_pdf_counts_to_last_content_before_a_blank_page(
    live_app: FastAPI,
    thesis: Scenario,
    compiler: CompilerClient,
    with_figure: bool,
) -> None:
    live_app.dependency_overrides[get_api_compiler] = lambda: compiler
    figure = ""
    if with_figure:
        figure = (
            "\\begin{figure}[p]\n\\centering\n\\rule{3cm}{3cm}\n\\caption{Схема}\n\\end{figure}\n"
        )
    for name, heading, body in (
        ("introduction", "\\section*{Введение}", "Цель работы — проверить подсчёт."),
        ("analysis", "\\section{Анализ}", "Анализ подходов."),
        ("solution", "\\section{Решение}", "Результаты исследования."),
        (
            "conclusion",
            "\\section*{Заключение}",
            "Подведены итоги.\n\n" + figure + "\\clearpage\n\\null\\newpage",
        ),
    ):
        await thesis.write(f"{heading}\n\n{body}\n", f"sections/{name}.tex")
    built = await build(live_app, thesis, compiler)
    assert built.status == "ok", built.errors
    result = await thesis.owner.post(f"{thesis.project}/checks")
    assert result.status_code == 200, result.text
    [volume] = [item for item in result.json()["findings"] if item["check"] == "vkr-pages"]
    assert f"{4 + int(with_figure)} страниц" in volume["message"], result.text
    submitted = await thesis.owner.post(thesis.submissions, json=thesis.payload(str(built.id)))
    assert submitted.status_code == 201, submitted.text
    report_url = f"{thesis.submissions}/{submitted.json()['id']}/report"
    report = (await thesis.teacher.get(report_url)).json()
    [saved] = [item for item in report["documents"][0]["findings"] if item["code"] == "vkr-pages"]
    assert saved["message"] == volume["message"]


@pytest.mark.parametrize(
    ("end", "sources", "warning"),
    [
        (46, 48, "39 страниц"),
        (47, 48, None),
        (57, 58, None),
        (58, 60, "51 страниц"),
        (None, 48, "Не удалось определить объём"),
    ],
)
async def test_page_boundaries(
    live_app: FastAPI,
    thesis: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    end: int | None,
    sources: int,
    warning: str | None,
) -> None:
    fake = FakeCompiler()
    fake.files["output.log"] = LOG.replace(b"(1 page", b"(70 pages")
    compiler = fake.client()
    live_app.dependency_overrides[get_api_compiler] = lambda: compiler
    await thesis.write("\\section*{Заключение}\n\nТекст заключения.", "sections/conclusion.tex")

    async def mapped(
        _compiler: CompilerClient,
        _data: bytes,
        pages: int | None,
        path: str,
        first: int,
        last: int,
    ) -> set[int]:
        assert pages == 70 and first <= last
        if path == "sections/introduction.tex":
            return {8}
        if path == "main.tex":
            return {sources}
        assert path == "sections/conclusion.tex"
        if first == 1:
            return {45}
        return {end} if end is not None else set()

    monkeypatch.setattr("app.modules.checks.vkr_pages.verified_source_pages", mapped)
    built = await build(live_app, thesis, compiler)
    draft = (await thesis.owner.post(f"{thesis.project}/checks")).json()
    assert draft["pdf_checked"] and draft["build_id"] == str(built.id)
    messages = [item["message"] for item in draft["findings"] if item["check"] == "vkr-pages"]
    if warning is None:
        assert messages == []
    else:
        assert len(messages) == 1 and warning in messages[0]
