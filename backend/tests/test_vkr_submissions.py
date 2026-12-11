"""Отправка, чтение и отзыв доступа на реальном Postgres."""

import asyncio
import hashlib
import io
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LTChar, LTTextBox
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.storage import Storage
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.dependencies import get_enqueue
from app.modules.builds.models import Build
from app.modules.builds.service import run_queued_build
from app.modules.vkr_submissions import service
from app.modules.vkr_submissions.comparison_router import get_pdf_enqueue
from app.modules.vkr_submissions.models import (
    Comparison,
    ComparisonPdfJob,
    Submission,
    SubmissionFile,
    SubmissionPdf,
)
from app.modules.vkr_submissions.prepare import Prepared
from app.modules.vkr_submissions.tasks import claim_expired_deliveries, run_pdf
from tests.fake_compiler import LOG, PDF, FakeCompiler
from tests.fake_events import FakeEvents
from tests.helpers import PASSWORD, signed_up_client
from tests.test_vkr_supervision import CARDS, make_teacher, new_project, preview

_MAIN = r"""\documentclass{report}
\begin{document}
\input{chapters/intro}
\end{document}
"""
_WARNING = b"LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"


@dataclass(frozen=True)
class Scenario:
    owner: AsyncClient
    teacher: AsyncClient
    project: str
    link: str
    pdf_attempts: list[UUID] = field(default_factory=list)

    @property
    def submissions(self) -> str:
        return f"{self.project}/vkr/submissions"

    def payload(self, build_id: str) -> dict[str, str]:
        return {"request_id": str(uuid4()), "link_id": self.link, "build_id": build_id}

    async def write(self, text: str, path: str = "chapters/intro.tex") -> None:
        url = f"{self.project}/files/{path}"
        response = await self.owner.get(url)
        precondition = (
            {"If-Match": response.headers["etag"]}
            if response.is_success
            else {"If-None-Match": "*"}
        )
        saved = await self.owner.put(
            url, content=text, headers={"Content-Type": "text/plain", **precondition}
        )
        assert saved.is_success, saved.text


@pytest.fixture
async def scenario(live_app: FastAPI) -> AsyncIterator[Scenario]:
    live_app.state.settings.app_encryption_key = SecretStr(Fernet.generate_key().decode())
    async with (
        signed_up_client(live_app, "submit-owner") as owner,
        signed_up_client(live_app, "submit-teacher") as teacher,
    ):
        code = await make_teacher(live_app, teacher, "Иванов Иван Иванович")
        project_id = await new_project(owner, "Синтетическая ВКР")
        project = f"/api/v1/projects/{project_id}"
        link = await bind(owner, project, code)
        scenario = Scenario(owner, teacher, project, link)

        async def enqueue_pdf(attempt_id: UUID) -> None:
            scenario.pdf_attempts.append(attempt_id)

        live_app.dependency_overrides[get_pdf_enqueue] = lambda: enqueue_pdf
        await scenario.write(_MAIN, "thesis.tex")
        await scenario.write(r"\chapter{First}Original paragraph.")
        yield scenario


async def bind(owner: AsyncClient, project: str, code: str) -> str:
    url = f"{project}/vkr/supervisor"
    saved = await owner.put(url, json=await preview(owner, url, code))
    assert saved.status_code == 200, saved.text
    return saved.json()["link_id"]


async def build(
    app: FastAPI, scenario: Scenario, compiler: CompilerClient, document: str = "main"
) -> Build:
    async def enqueue(_: UUID) -> None:
        pass

    app.dependency_overrides[get_enqueue] = lambda: enqueue
    queued = await scenario.owner.post(f"{scenario.project}/builds", params={"document": document})
    assert queued.status_code == 202, queued.text
    async with app.state.db_sessionmaker() as session:
        result = await run_queued_build(
            session, app.state.storage, compiler, FakeEvents(), UUID(queued.json()["id"])
        )
    assert result is not None
    return result


def error(response: Response, reason: str) -> None:
    assert response.status_code == 409, response.text
    assert response.json()["error"]["details"]["reason"] == reason


async def submit(app: FastAPI, scenario: Scenario, compiler: CompilerClient) -> str:
    built = await build(app, scenario, compiler)
    assert built.status == "ok", built.errors
    response = await scenario.owner.post(scenario.submissions, json=scenario.payload(str(built.id)))
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def run_diff(app: FastAPI, attempt_id: UUID, compiler: CompilerClient) -> None:
    await run_pdf(attempt_id, app.state.db_sessionmaker, app.state.storage, compiler)


async def test_comparison_pair_and_access(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    url = f"{scenario.project}/vkr/comparisons"
    compiler = FakeCompiler().client()
    error(await teacher.post(url, json={}), "no_submissions")
    await scenario.write("\\chapter{First}\nOriginal paragraph.\n")
    first = await submit(live_app, scenario, compiler)
    error(await teacher.post(url, json={}), "no_reviewed_submission")
    assert (await teacher.post(url, json={"from_submission_id": first})).status_code == 422

    reviewed = await teacher.put(
        f"{scenario.submissions}/{first}/review",
        json={"link_id": scenario.link, "decision": "needs_revision"},
    )
    assert reviewed.status_code == 200, reviewed.text
    same = (await teacher.post(url, json={})).json()
    assert same["before"]["submission_id"] == same["after"]["submission_id"] == first
    assert same["items"] == [] and same["pdf"]["status"] == "not_needed"

    await scenario.write("% shifted\n\\chapter{First}\nEdited paragraph.\n")
    second = await submit(live_app, scenario, compiler)
    pair = {"from_submission_id": first, "to_submission_id": second}
    responses = await asyncio.gather(owner.post(url, json=pair), teacher.post(url, json={}))
    assert all(result.status_code == 200 for result in responses)
    assert responses[0].json() == responses[1].json()
    comparison = responses[0].json()
    assert comparison["before"]["submission_id"] == first
    assert comparison["after"]["submission_id"] == second
    (chapter,) = comparison["items"]
    assert chapter["changes"] == ["edited"]
    (hunk,) = chapter["hunks"]
    assert hunk["kind"] == "replace"
    assert hunk["before"][0] | {"version": None} == {
        "path": "chapters/intro.tex",
        "start_line": 2,
        "end_line": 2,
        "version": None,
        "text": "Original paragraph.",
    }
    assert hunk["after"][0]["start_line"] == hunk["after"][0]["end_line"] == 3
    assert hunk["after"][0]["text"] == "Edited paragraph."
    assert chapter["before"]["section_id"] != chapter["after"]["section_id"]

    await scenario.write("\\chapter{First}\nA third submission.\n")
    third = await submit(live_app, scenario, compiler)
    assert (await teacher.post(url, json={})).json()["after"]["submission_id"] == third
    reversed_pair = await teacher.post(
        url, json={"from_submission_id": second, "to_submission_id": first}
    )
    assert reversed_pair.status_code == 200, reversed_pair.text
    assert reversed_pair.json()["id"] != comparison["id"]
    (reverse_hunk,) = reversed_pair.json()["items"][0]["hunks"]
    assert reverse_hunk["before"] == hunk["after"] and reverse_hunk["after"] == hunk["before"]
    invalid_pair = await teacher.post(url, json={**pair, "to_submission_id": str(uuid4())})
    assert invalid_pair.status_code == 404

    await scenario.write("\\chapter{First}\nDraft outside the comparison.\n")
    saved_url = f"{url}/{comparison['id']}"
    saved = await teacher.get(saved_url)
    assert saved.json() == comparison
    assert saved.headers["Cache-Control"] == "private, no-store"
    assert (await teacher.post(url, json=pair)).json() == comparison
    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    assert (await teacher.get(saved_url)).status_code == 404
    assert (await teacher.post(url, json=pair)).status_code == 404
    assert (await owner.get(saved_url)).json() == comparison
    async with signed_up_client(live_app, "comparison-replacement") as replacement:
        code = await make_teacher(live_app, replacement, "Сидоров Сидор Сидорович")
        await bind(owner, scenario.project, code)
        assert (await replacement.get(saved_url)).json() == comparison
        removed = await replacement.request(
            "DELETE", "/api/v1/account", json={"password": PASSWORD}
        )
        assert removed.status_code == 204, removed.text
        assert (await replacement.get(saved_url)).status_code == 401
    assert (await owner.delete(scenario.project)).status_code == 204
    async with live_app.state.db_sessionmaker() as session:
        assert await session.get(Comparison, UUID(comparison["id"])) is None


async def test_comparison_chapter_matching(live_app: FastAPI, scenario: Scenario) -> None:
    compiler = FakeCompiler().client()

    async def set_order(*chapters: str) -> None:
        inputs = "".join(f"\\input{{chapters/{name}}}\n" for name in chapters)
        await scenario.write(_MAIN.replace(r"\input{chapters/intro}", inputs), "thesis.tex")

    await scenario.write("\\chapter{One}\nKeep this.\n")
    await scenario.write("\\chapter{Rename me}\nBefore.\n", "chapters/rename.tex")
    await scenario.write("\\chapter{Remove me}\nDeleted.\n", "chapters/remove.tex")
    await scenario.write(
        "\\chapter{Duplicate}\nFirst duplicate.\n\\chapter{Duplicate}\nSecond duplicate.\n",
        "chapters/duplicates.tex",
    )
    await set_order("intro", "rename", "remove", "duplicates")
    first = await submit(live_app, scenario, compiler)
    moved = await scenario.owner.post(
        f"{scenario.project}/move",
        json={"from": "chapters/intro.tex", "to": "chapters/moved.tex"},
    )
    assert moved.is_success, moved.text
    await scenario.write("\\chapter{Renamed}\nAfter.\n", "chapters/rename.tex")
    await scenario.write("\\chapter{Addition}\nAdded.\n", "chapters/addition.tex")
    await set_order("addition", "rename", "moved", "duplicates")
    second = await submit(live_app, scenario, compiler)
    url = f"{scenario.project}/vkr/comparisons"
    forward = await scenario.teacher.post(
        url, json={"from_submission_id": first, "to_submission_id": second}
    )
    assert forward.status_code == 200, forward.text
    items = forward.json()["items"]
    added, renamed, moved, *unmatched = items
    assert added["before"] is None and added["changes"] == ["added"]
    assert renamed["before"]["title"] == "Rename me" and renamed["after"]["title"] == "Renamed"
    assert renamed["changes"] == ["edited", "renamed", "reordered"]
    assert moved["changes"] == ["reordered", "path_changed"] and not moved["hunks"]
    assert sum(item["ambiguous_match"] for item in unmatched) == 4
    deleted = next(item for item in unmatched if not item["ambiguous_match"])
    assert deleted["before"]["title"] == "Remove me" and deleted["changes"] == ["removed"]
    assert deleted["after"] is None

    backward = await scenario.teacher.post(
        url, json={"from_submission_id": second, "to_submission_id": first}
    )
    assert backward.status_code == 200, backward.text
    reverse_items = backward.json()["items"]
    assert next(
        item for item in reverse_items if item["after"] and item["after"]["title"] == "Remove me"
    )["changes"] == ["added"]
    assert next(
        item for item in reverse_items if item["before"] and item["before"]["title"] == "Addition"
    )["changes"] == ["removed"]


@pytest.mark.parametrize(("status", "stage"), [("error", "latexdiff"), ("timeout", "xelatex")])
async def test_comparison_pdf_retry_preserves_text(
    live_app: FastAPI, scenario: Scenario, status: str, stage: str
) -> None:
    teacher, owner = scenario.teacher, scenario.owner
    build_compiler = FakeCompiler().client()
    before = await submit(live_app, scenario, build_compiler)
    await scenario.write("\\chapter{First}\nEdited text.")
    after = await submit(live_app, scenario, build_compiler)
    url = f"{scenario.project}/vkr/comparisons"
    pair = {"from_submission_id": before, "to_submission_id": after}
    responses = await asyncio.gather(owner.post(url, json=pair), teacher.post(url, json=pair))
    assert all(result.status_code == 200 for result in responses)
    queued = responses[0].json()
    (attempt,) = scenario.pdf_attempts
    assert queued["pdf"]["status"] == "queued" and queued["pdf"]["attempt_id"] == str(attempt)
    assert responses[1].json() == queued
    detail = f"{url}/{queued['id']}"
    assert (await teacher.get(f"{detail}/pdf")).status_code == 404

    async with live_app.state.db_sessionmaker() as session:
        assert await claim_expired_deliveries(session) == []
        await session.execute(
            update(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id == attempt)
            .values(updated_at=datetime.now(UTC) - timedelta(minutes=6))
        )
        await session.commit()
        assert await claim_expired_deliveries(session) == [attempt]
        await session.commit()
        assert await claim_expired_deliveries(session) == []

    failed_compiler = FakeCompiler(
        result={"status": status, "stage": stage, "exit_code": None, "duration_ms": 50},
        files={"output.log": LOG},
    )
    await asyncio.gather(
        run_diff(live_app, attempt, failed_compiler.client()),
        run_diff(live_app, attempt, failed_compiler.client()),
    )
    (request,) = failed_compiler.diff_requests
    assert request[0].fields["from_main"] == request[1].fields["to_main"] == "thesis.tex"
    assert b"Original paragraph." in request[0].files()["chapters/intro.tex"]
    assert b"Edited text." in request[1].files()["chapters/intro.tex"]
    failed = (await teacher.get(detail)).json()
    assert failed["pdf"]["status"] == status
    assert failed["pdf"]["reason"] == (stage if status == "error" else f"{stage}_timeout")
    assert failed["items"] == queued["items"]
    assert (await teacher.post(url, json=pair)).json() == failed

    retry = f"{detail}/pdf/retry"
    payload = {"attempt_id": str(attempt)}
    retries = await asyncio.gather(
        teacher.post(retry, json=payload), owner.post(retry, json=payload)
    )
    assert all(result.status_code == 200 for result in retries)
    original, next_attempt = scenario.pdf_attempts
    assert original == attempt and next_attempt != attempt
    assert all(result.json()["pdf"]["attempt_id"] == str(next_attempt) for result in retries)
    diff_pdf = b"%PDF-1.7 distinct comparison PDF"
    success_compiler = FakeCompiler(files={"output.pdf": diff_pdf, "output.log": LOG})
    await run_diff(live_app, next_attempt, success_compiler.client())
    assert len(success_compiler.diff_requests) == 1
    ready = (await teacher.get(detail)).json()
    assert ready["items"] == queued["items"]
    download = ready["pdf"]["download_url"]
    assert ready["pdf"]["status"] == "ready" and download == f"{detail}/pdf"
    assert (await teacher.post(retry, json=payload)).json() == ready
    assert (await teacher.get(download)).content == diff_pdf
    async with live_app.state.db_sessionmaker() as session:
        await session.execute(
            update(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id == next_attempt)
            .values(render_version=0)
        )
        await session.commit()
    assert (await teacher.get(detail)).json() == ready
    assert (await teacher.post(url, json=pair)).json() == ready
    assert scenario.pdf_attempts == [attempt, next_attempt]
    sha256 = hashlib.sha256(diff_pdf).hexdigest()
    assert await live_app.state.storage.exists(sha256)
    gone = await owner.request("DELETE", "/api/v1/account", json={"password": PASSWORD})
    assert gone.status_code == 204, gone.text
    assert (await teacher.get(download)).status_code == 404
    assert not await live_app.state.storage.exists(sha256)


@pytest.mark.compiler
async def test_real_submission_comparison_pdf(
    live_app: FastAPI, scenario: Scenario, compiler: CompilerClient
) -> None:
    teacher, owner = scenario.teacher, scenario.owner
    await scenario.write("\\chapter{First}\nA BASELINEWORD is in the text.\n")
    first = await submit(live_app, scenario, compiler)
    reviewed = await teacher.put(
        f"{scenario.submissions}/{first}/review",
        json={"link_id": scenario.link, "decision": "needs_revision"},
    )
    assert reviewed.status_code == 200, reviewed.text
    await scenario.write("\\chapter{First}\nA TARGETWORD is in the text.\n")
    second = await submit(live_app, scenario, compiler)
    url = f"{scenario.project}/vkr/comparisons"
    result = await teacher.post(url, json={})
    assert result.status_code == 200, result.text
    queued = result.json()
    assert queued["before"]["submission_id"] == first and queued["after"]["submission_id"] == second
    assert queued["items"][0]["hunks"][0]["after"][0]["text"] == "A TARGETWORD is in the text."
    await scenario.write("\\chapter{First}\nUnsubmitted DRAFTWORD.\n")
    (attempt,) = scenario.pdf_attempts
    await run_diff(live_app, attempt, compiler)
    detail = f"{url}/{queued['id']}"
    ready = (await teacher.get(detail)).json()
    assert ready["pdf"]["status"] == "ready", ready["pdf"]
    assert ready["items"] == queued["items"]
    download = ready["pdf"]["download_url"]
    pdf = await teacher.get(download)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "private, no-store"
    text = await asyncio.to_thread(extract_text, io.BytesIO(pdf.content))
    assert "TARGETWORD" in text and "BASELINEWORD" in text and "DRAFTWORD" not in text
    colors = {
        char.graphicstate.ncolor
        for page in extract_pages(io.BytesIO(pdf.content))
        for box in page
        if isinstance(box, LTTextBox)
        for line in box
        for char in line
        if isinstance(char, LTChar)
    }
    assert {(1, 0, 0), (0, 0, 1)} <= colors
    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    assert (await teacher.get(download)).status_code == 404
    assert (await owner.get(download)).content == pdf.content


async def test_frozen_submission_and_artifacts_survive_draft_changes_and_unlink(
    live_app: FastAPI, scenario: Scenario
) -> None:
    owner, teacher, url = scenario.owner, scenario.teacher, scenario.submissions
    assert (await teacher.get(url)).json()["items"] == []
    fake = FakeCompiler()
    fake.files["output.log"] = _WARNING + LOG
    first_build = await build(live_app, scenario, fake.client())
    outline = (await owner.get(f"{scenario.project}/vkr/outline")).json()
    payload = {
        **scenario.payload(str(first_build.id)),
        "message": "Посмотрите введение",
        "focus_section_ids": [outline["sections"][0]["section_id"]],
    }
    created = await owner.post(url, json=payload)
    assert created.status_code == 201, created.text
    frozen = created.json()
    detail_url = f"{url}/{frozen['id']}"
    old_pdf = await teacher.get(f"{detail_url}/pdf")
    assert old_pdf.content == PDF
    assert old_pdf.headers["cache-control"] == "private, no-store"
    old_report = (await teacher.get(f"{detail_url}/report")).json()
    assert old_report["source_revision"] == outline["source_revision"]
    assert old_report["documents"][0]["build_id"] == str(first_build.id)
    assert any(item["level"] == "warning" for item in old_report["documents"][0]["findings"])
    assert (await teacher.get(f"{scenario.project}/files/thesis.tex")).status_code == 404
    assert (await teacher.get(f"/api/v1/builds/{first_build.id}/pdf")).status_code == 404

    await scenario.write(r"\chapter{First}Changed paragraph.")
    error(await owner.post(url, json={**payload, "request_id": str(uuid4())}), "stale_build")
    replay = await owner.post(url, json=payload)
    assert replay.status_code == 200 and replay.json() == frozen
    error(
        await owner.post(url, json={**payload, "message": "Другое сообщение"}), "request_conflict"
    )

    fake.files["output.pdf"] = b"%PDF-1.7 second"
    second = await build(live_app, scenario, fake.client())
    response = await owner.post(url, json=scenario.payload(str(second.id)))
    assert response.status_code == 201, response.text
    assert response.json()["number"] == 2
    latest_page = (await teacher.get(url, params={"limit": 1})).json()
    assert latest_page["has_more"]
    assert latest_page["items"][0]["id"] == response.json()["id"]
    older = (await teacher.get(url, params={"before": response.json()["id"]})).json()
    assert [item["id"] for item in older["items"]] == [frozen["id"]]

    async with live_app.state.db_sessionmaker() as session:
        saved_file = await session.get(SubmissionFile, (UUID(frozen["id"]), "chapters/intro.tex"))
        assert saved_file is not None and "Original paragraph" in saved_file.data["content"]
        await session.execute(delete(Build).where(Build.id == first_build.id))
        await session.commit()
    assert (await teacher.get(detail_url)).json() == frozen
    assert (await teacher.get(f"{detail_url}/pdf")).content == old_pdf.content
    assert (await teacher.get(f"{detail_url}/report")).json() == old_report

    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    for revoked_url in (url, detail_url, f"{detail_url}/pdf", f"{detail_url}/report"):
        assert (await teacher.get(revoked_url)).status_code == 404
    assert (await owner.get(f"{detail_url}/pdf")).content == PDF

    async with signed_up_client(live_app, "new-teacher") as replacement:
        code = await make_teacher(live_app, replacement, "Сидоров Сидор Сидорович")
        await bind(owner, scenario.project, code)
        assert (await replacement.get(f"{detail_url}/pdf")).content == PDF
        removed = await replacement.request(
            "DELETE", "/api/v1/account", json={"password": PASSWORD}
        )
        assert removed.status_code == 204, removed.text
        assert (await replacement.get(f"{detail_url}/pdf")).status_code == 401
    assert (await owner.get(detail_url)).status_code == 200

    assert (await owner.delete(scenario.project)).status_code == 204
    async with live_app.state.db_sessionmaker() as session:
        assert await session.get(Submission, UUID(frozen["id"])) is None
        assert await session.get(SubmissionPdf, (UUID(frozen["id"]), "main")) is None
    assert not await live_app.state.storage.exists(first_build.pdf_sha256)


@pytest.mark.parametrize(
    ("failed", "log", "reason"),
    [
        (True, LOG, "build_unavailable"),
        (
            False,
            b"LaTeX Warning: Reference " + b"'fig:missing' undefined on input line 2.\n" + LOG,
            "unresolved_references",
        ),
        (
            False,
            b"Package biblatex Warning: Citation 'missing' on page 1 undefined.\n" + LOG,
            "unresolved_references",
        ),
    ],
)
async def test_build_failure_and_unresolved_references_are_blocking(
    live_app: FastAPI, scenario: Scenario, failed: bool, log: bytes, reason: str
) -> None:
    fake = FakeCompiler()
    fake.files["output.log"] = log
    if failed:
        fake.result.update(status="error", exit_code=1)
    result = await build(live_app, scenario, fake.client())
    url = scenario.submissions
    error(await scenario.owner.post(url, json=scenario.payload(str(result.id))), reason)
    assert (await scenario.teacher.get(url)).json()["items"] == []


async def test_retry_after_rollback_and_concurrent_duplicate(
    live_app: FastAPI, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await build(live_app, scenario, FakeCompiler().client())
    payload = scenario.payload(str(result.id))
    save = service._save_artifacts

    async def fail_after_writing(
        session: AsyncSession,
        storage: Storage,
        submission_id: UUID,
        prepared: Prepared,
        pdfs: list[SubmissionPdf],
    ) -> None:
        await save(session, storage, submission_id, prepared, pdfs)
        raise AppError(ErrorCode.INTERNAL, "Временный сбой", 503)

    owner, url = scenario.owner, scenario.submissions
    with monkeypatch.context() as patch:
        patch.setattr(service, "_save_artifacts", fail_after_writing)
        assert (await owner.post(url, json=payload)).status_code == 503
    async with live_app.state.db_sessionmaker() as session:
        assert not list(await session.scalars(select(Submission.id)))
        assert not list(await session.scalars(select(SubmissionFile.path)))
        assert not list(await session.scalars(select(SubmissionPdf.document)))
    first, second = await asyncio.gather(
        owner.post(url, json=payload), owner.post(url, json=payload)
    )
    assert sorted([first.status_code, second.status_code]) == [200, 201], (first.text, second.text)
    assert first.json() == second.json()


async def test_existing_presentation_requires_the_matching_build(
    live_app: FastAPI, scenario: Scenario
) -> None:
    owner, url = scenario.owner, scenario.submissions
    fake = FakeCompiler()
    note = await build(live_app, scenario, fake.client())
    response = await owner.post(f"{scenario.project}/vkr/defense", json={})
    assert response.is_success, response.text
    slide_path = response.json()["slide_content"]
    slides_main = response.json()["slides"]
    error(await owner.post(url, json=scenario.payload(str(note.id))), "slides_required")
    fake.files["output.pdf"] = b"%PDF-1.7 slides"
    slides = await build(live_app, scenario, fake.client(), "slides")
    await scenario.write(r"\begin{frame}Edited\end{frame}", slide_path)
    payload = {**scenario.payload(str(note.id)), "slides_build_id": str(slides.id)}
    error(await owner.post(url, json=payload), "stale_build")
    fake.files["output.log"] = (
        f"(./{slides_main}\n".encode()
        + b"Overfull \\hbox (10.0pt too wide) in paragraph at lines 4--5\n)\n"
        + LOG
    )
    fresh = await build(live_app, scenario, fake.client(), "slides")
    sent = await owner.post(url, json={**payload, "slides_build_id": str(fresh.id)})
    assert sent.status_code == 201, sent.text
    detail = sent.json()
    assert [entry["document"] for entry in detail["pdfs"]] == ["main", "slides"]
    pdf = await scenario.teacher.get(f"{url}/{detail['id']}/pdf", params={"document": "slides"})
    assert pdf.content == fake.files["output.pdf"]
    report = (await scenario.teacher.get(f"{url}/{detail['id']}/report")).json()
    warnings = report["documents"][1]["findings"]
    assert any(item["code"] == "text-overflow" and item["level"] == "warning" for item in warnings)


@pytest.mark.compiler
async def test_real_thesis_build_and_submission(
    live_app: FastAPI, scenario: Scenario, compiler: CompilerClient
) -> None:
    owner, teacher, url = scenario.owner, scenario.teacher, scenario.submissions
    await scenario.write(r"\chapter{First}Literal ?? in the text.")
    result = await build(live_app, scenario, compiler)
    assert result.status == "ok", result.errors
    sent = await owner.post(url, json=scenario.payload(str(result.id)))
    assert sent.status_code == 201, sent.text
    sid = sent.json()["id"]
    pdf = await teacher.get(f"{url}/{sid}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    report = (await teacher.get(f"{url}/{sid}/report")).json()
    assert report["documents"][0]["build_id"] == str(result.id)
    await scenario.write(r"\chapter{First}Reference: \ref{undefined-label}.")
    unresolved = await build(live_app, scenario, compiler)
    assert unresolved.status == "ok", unresolved.errors
    error(await owner.post(url, json=scenario.payload(str(unresolved.id))), "unresolved_references")
    assert (await teacher.get(f"{url}/{sid}/pdf")).content == pdf.content


async def test_bibliography_revision_and_owner_deletion(
    live_app: FastAPI, scenario: Scenario
) -> None:
    owner, teacher, url = scenario.owner, scenario.teacher, scenario.submissions
    await scenario.write("@misc{before, title={Original}}", "archive.bib")
    old = await build(live_app, scenario, FakeCompiler().client())
    await scenario.write("@misc{after, title={Updated}}", "archive.bib")
    fresh = await build(live_app, scenario, FakeCompiler().client())
    assert old.vkr_source_revision == fresh.vkr_source_revision
    assert old.vkr_inputs_digest != fresh.vkr_inputs_digest
    error(await owner.post(url, json=scenario.payload(str(old.id))), "stale_build")
    sent = await owner.post(url, json=scenario.payload(str(fresh.id)))
    assert sent.status_code == 201, sent.text
    sid = sent.json()["id"]
    gone = await owner.request("DELETE", "/api/v1/account", json={"password": PASSWORD})
    assert gone.status_code == 204, gone.text
    assert (await teacher.get(f"{url}/{sid}/report")).status_code == 404
    async with live_app.state.db_sessionmaker() as session:
        assert await session.get(Submission, UUID(sid)) is None
        assert await session.get(SubmissionFile, (UUID(sid), "archive.bib")) is None
    assert not await live_app.state.storage.exists(fresh.pdf_sha256)


async def test_review_pointers_and_chapter_revisions(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher, url = scenario.owner, scenario.teacher, scenario.submissions
    fake = FakeCompiler()
    await scenario.write("\\chapter{First}Original paragraph.\n\\chapter{Second}Keep this.")
    initial = await build(live_app, scenario, fake.client())
    first = await owner.post(url, json=scenario.payload(str(initial.id)))
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    first_sections = first.json()["outline"]["sections"]
    chapters = [chapter["section_id"] for chapter in first_sections]
    accepted = {"link_id": scenario.link, "decision": "accepted"}
    link = {"link_id": scenario.link}

    assert (await owner.put(f"{url}/{first_id}/review", json=accepted)).status_code == 404
    for chapter in chapters:
        mark_url = f"{url}/{first_id}/chapters/{chapter}/ok"
        saved = await teacher.put(mark_url, json=link)
        assert saved.status_code == 200 and saved.json()["reviewed_section_id"] == chapter
        assert (await teacher.put(mark_url, json=link)).json() == saved.json()

    first_review = await teacher.put(f"{url}/{first_id}/review", json=accepted)
    assert first_review.status_code == 200, first_review.text
    first_state = (await teacher.get(url)).json()["review"]
    assert first_state["status"] == "accepted"
    assert first_state["latest_submitted_id"] == first_state["latest_reviewed_id"] == first_id
    assert first_state["accepted_submission_id"] == first_id
    assert not first_state["has_unreviewed_submission"]

    # Глава с прежним текстом переехала на другие строки. У второй изменился текст.
    await scenario.write(
        "% shift by one line\n\\chapter{First}Original paragraph.\n\\chapter{Second}Edited text."
    )
    edited = await build(live_app, scenario, fake.client())
    second = await owner.post(url, json=scenario.payload(str(edited.id)))
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    current = (await teacher.get(f"{url}/{second_id}")).json()["chapters"]
    assert [chapter["state"] for chapter in current] == ["ok", "changed"]
    assert [chapter["reviewed_section_id"] for chapter in current] == chapters
    assert all(chapter["reviewed_submission_id"] == first_id for chapter in current)
    assert current[0]["section_id"] != chapters[0]

    card = (await teacher.get(CARDS)).json()["items"][0]
    assert card["status"] == "accepted" and card["has_unreviewed_submission"]
    assert card["accepted_submission_id"] == card["latest_reviewed_id"] == first_id
    assert card["latest_submitted_id"] == second_id

    # Повторная отправка разрешена, пока предыдущая ожидает решения.
    third = await owner.post(url, json=scenario.payload(str(edited.id)))
    assert third.status_code == 201, third.text
    third_id = third.json()["id"]
    stale = await teacher.put(f"{url}/{second_id}/review", json=accepted)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "review_conflict"
    assert (
        await teacher.put(f"{url}/{first_id}/review", json=accepted)
    ).json() == first_review.json()
    rejected = {**accepted, "decision": "needs_revision"}
    assert (await teacher.put(f"{url}/{first_id}/review", json=rejected)).status_code == 409
    assert (await teacher.put(f"{url}/{third_id}/review", json=rejected)).status_code == 200
    state = (await owner.get(url)).json()["review"]
    assert state["status"] == "needs_revision"
    assert state["latest_reviewed_id"] == third_id and state["accepted_submission_id"] == first_id
    assert not state["has_unreviewed_submission"]

    fourth = await owner.post(url, json=scenario.payload(str(edited.id)))
    assert fourth.status_code == 201, fourth.text
    fourth_id = fourth.json()["id"]
    state = (await owner.get(url)).json()["review"]
    assert state["status"] == "in_review" and state["has_unreviewed_submission"]
    assert state["accepted_submission_id"] == first_id
    assert (await teacher.put(f"{url}/{fourth_id}/review", json=accepted)).status_code == 200
    state = (await teacher.get(url)).json()["review"]
    assert state["accepted_submission_id"] == state["latest_reviewed_id"] == fourth_id
    assert state["status"] == "accepted" and not state["has_unreviewed_submission"]


async def test_review_races_with_new_submission(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher, url = scenario.owner, scenario.teacher, scenario.submissions
    result = await build(live_app, scenario, FakeCompiler().client())
    first = await owner.post(url, json=scenario.payload(str(result.id)))
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    decision = {"link_id": scenario.link, "decision": "accepted"}

    publish, review = await asyncio.gather(
        owner.post(url, json=scenario.payload(str(result.id))),
        teacher.put(f"{url}/{first_id}/review", json=decision),
    )
    assert publish.status_code == 201, publish.text
    second_id = publish.json()["id"]
    state = (await teacher.get(url)).json()["review"]
    assert state["latest_submitted_id"] == second_id and state["has_unreviewed_submission"]
    assert state["latest_reviewed_id"] != second_id
    assert (await teacher.get(f"{url}/{second_id}")).json()["decision"] is None
    if review.status_code == 200:
        assert state["status"] == "accepted"
        assert state["accepted_submission_id"] == state["latest_reviewed_id"] == first_id
    else:
        assert review.status_code == 409 and review.json()["error"]["code"] == "review_conflict"
        assert state["status"] == "in_review"
        assert state["accepted_submission_id"] is None and state["latest_reviewed_id"] is None
