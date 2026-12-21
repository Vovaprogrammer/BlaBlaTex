"""Сборка против настоящего компилятора из docker compose.

По умолчанию не запускается: в CI компилятора нет, а образ собирается минуты.
Локально — после `docker compose up -d`:

    uv run pytest -m compiler
"""

import base64
import functools
import io
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LTChar, LTTextBox
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import resolve1
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import TEMPLATES_DIR
from app.core.events import BuildDocument
from app.core.storage import LocalStorage
from app.modules.auth import service as auth_service
from app.modules.builds.compiler import (
    CompilerClient,
    CompileResult,
)
from app.modules.builds.dependencies import get_api_compiler
from app.modules.builds.models import Build
from app.modules.builds.service import latest_build, pack_project, queue_build, run_queued_build
from app.modules.profiles.models import Profile
from app.modules.projects import service as projects_service
from app.modules.projects.models import File, Project
from app.modules.projects.paths import HANDOUT_PATH, SLIDE_CONTENT_PATH, SLIDES_PATH
from app.modules.templates.meta import LIBRARY_META_HOOK, render_meta
from app.modules.templates.registry import META_FILE, Template, load_templates
from app.modules.templates.service import CLASS_MACROS
from app.modules.vkr_outline.pdf import resolve_page
from app.modules.vkr_outline.service import get_outline
from tests.build_worker import BuildWorker
from tests.fake_events import FakeEvents
from tests.file_samples import PDF
from tests.helpers import TEMPLATE_FIXTURES, create_empty_project, writer

pytestmark = pytest.mark.compiler

# Кириллица и Liberation Serif — то, на чём держатся шаблоны отчётов; картинка и код —
# из материалов (architecture.md 6).
MAIN_TEX = r"""\documentclass{article}
\usepackage{fontspec}
\setmainfont{Liberation Serif}
\usepackage[russian]{babel}
\usepackage{graphicx}
\usepackage{listings}
\begin{document}
\input{sections/intro}
\includegraphics[width=1cm]{materials/pixel.png}
\lstinputlisting{materials/lab.py}
\end{document}
"""
# Картинка 1×1 пиксель.
PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "storage")


@pytest.fixture
async def lab(db_session: AsyncSession, storage: LocalStorage) -> Project:
    user, _ = await auth_service.register(db_session, "ivanov@example.com", "password1")
    project = await create_empty_project(db_session, user.id)
    await projects_service.write_text_file(db_session, writer(), project.id, "main.tex", MAIN_TEX)
    await projects_service.write_text_file(
        db_session,
        writer(),
        project.id,
        "sections/intro.tex",
        "Съешь же ещё этих мягких французских булок.",
    )
    db_session.add(
        File(
            project_id=project.id,
            path="materials/pixel.png",
            kind="binary",
            role="material",
            blob_sha256=await storage.put(PIXEL_PNG),
            size=len(PIXEL_PNG),
        )
    )
    db_session.add(
        File(
            project_id=project.id,
            path="materials/lab.py",
            kind="text",
            role="material",
            content="print(1)\n",
            size=9,
        )
    )
    await db_session.commit()
    return project


async def build(
    session: AsyncSession, storage: LocalStorage, compiler: CompilerClient, project: Project
) -> Build:
    """Сборка целиком, как у воркера: в очередь и сразу собрать."""
    queued, _ = await queue_build(session, project)
    result = await run_queued_build(session, storage, compiler, FakeEvents(), queued.id)
    assert result is not None
    return result


async def test_project_builds_to_pdf_and_rebuild_comes_from_cache(
    db_session: AsyncSession,
    storage: LocalStorage,
    compiler: CompilerClient,
    lab: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    compile_for_real = compiler.compile

    async def counting_compile(archive: bytes, **kwargs: str) -> CompileResult:
        calls.append(kwargs["main"])
        return await compile_for_real(archive, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(compiler, "compile", counting_compile)

    first = await build(db_session, storage, compiler, lab)
    second = await build(db_session, storage, compiler, lab)

    assert first.status == "ok", first.errors
    assert first.pdf_sha256 is not None and first.log_sha256 is not None
    assert (await storage.get(first.pdf_sha256)).startswith(b"%PDF")
    assert b"XeTeX" in await storage.get(first.log_sha256)
    assert first.synctex_sha256 is not None
    assert (first.pages, first.errors) == (1, [])
    assert calls == ["main.tex"]
    assert (second.status, second.pdf_sha256, second.pages) == ("ok", first.pdf_sha256, 1)


async def test_latex_error_is_build_error_with_log(
    db_session: AsyncSession, storage: LocalStorage, compiler: CompilerClient, lab: Project
) -> None:
    await projects_service.write_text_file(
        db_session, writer(), lab.id, "sections/intro.tex", "\\undefinedmacro"
    )

    result = await build(db_session, storage, compiler, lab)

    assert (result.status, result.pdf_sha256, result.pages) == ("error", None, None)
    assert result.log_sha256 is not None
    log = await storage.get(result.log_sha256)
    assert b"./sections/intro.tex:1: Undefined control sequence" in log
    # Парсер нашёл ошибку в подключённом файле и показал её место.
    [error] = result.errors
    assert (error["file"], error["line"], error["severity"]) == ("sections/intro.tex", 1, "error")
    assert error["message"] == "Undefined control sequence: \\undefinedmacro"
    assert error["context"] == "> 1 | \\undefinedmacro"


async def test_listing_by_bbtcode_hint_keeps_first_code_line(
    db_session: AsyncSession, storage: LocalStorage, compiler: CompilerClient, lab: Project
) -> None:
    # Документ ровно по подсказке агенту, только с настоящими аргументами и кодом.
    [usage] = [macro.usage for macro in CLASS_MACROS if macro.usage.startswith("\\begin{bbtcode}")]
    listing = usage.replace("{language}{caption}{label}", "{Python}{Сортировка}{lst:sort}")
    listing = listing.replace("\ncode\n", "\nprint(111)\nprint(222)\n")
    main = "\\documentclass{mtuci-report}\n\\begin{document}\n" + listing + "\n\\end{document}\n"
    await projects_service.write_text_file(db_session, writer(), lab.id, "main.tex", main)

    result = await build(db_session, storage, compiler, lab)

    assert result.status == "ok", result.errors
    assert result.pdf_sha256 is not None
    text = extract_text(io.BytesIO(await storage.get(result.pdf_sha256)))
    assert "print(111)" in text
    assert "print(222)" in text


@pytest.mark.parametrize("inline", [False, True])
async def test_listing_caption_stays_with_first_line(
    compiler: CompilerClient, inline: bool
) -> None:
    # У второго листинга подпись помещалась внизу страницы, а код уходил на следующую (#199).
    source = r"""\documentclass{mtuci-report}
\begin{document}
\vspace*{600pt}
\bbtCodeFile[python,lines=1]{code.py}{Первый листинг}{}
"""
    if inline:
        source += r"""\begin{bbtcode}{python}{Второй листинг}{}
print("SECONDLINE")
print("THIRDLINE")
\end{bbtcode}
"""
    else:
        source += r"\bbtCodeFile[python,lines=2-3]{code.py}{Второй листинг}{}" + "\n"
    source += r"""\clearpage
\bbtCodeFile[python]{long.py}{Длинный листинг}{}
\end{document}
"""
    code = b'print("FIRSTLINE")\nprint("SECONDLINE")\nprint("THIRDLINE")\n'
    long_code = "\n".join(f'print("ROW{number:03}")' for number in range(80)).encode()
    shared_class = (TEMPLATES_DIR / "_shared" / "mtuci-report.cls").read_bytes()
    archive = pack_project(
        [
            ("main.tex", source.encode()),
            ("code.py", code),
            ("long.py", long_code),
            ("mtuci-report.cls", shared_class),
        ]
    )
    result = await compiler.compile(archive, main="main.tex", engine="xelatex")
    assert result.status == "ok" and result.pdf is not None, result.log[-4000:]
    pages = extract_text(io.BytesIO(result.pdf)).split("\f")
    [caption_page] = [page for page in pages if "Второй листинг" in page]
    assert "SECONDLINE" in caption_page
    [long_first] = [index for index, page in enumerate(pages) if "ROW000" in page]
    [long_last] = [index for index, page in enumerate(pages) if "ROW079" in page]
    assert "Длинный листинг" in pages[long_first]
    assert long_first < long_last


async def test_api_serves_pdf_built_by_real_compiler(
    user_client: AsyncClient,
    build_worker: BuildWorker,
    project: dict[str, Any],  # Any — проект как JSON из ответа API
    compiler: CompilerClient,
) -> None:
    build_worker.compiler = compiler
    pid = project["id"]
    doc = "\\documentclass{article}\n\\begin{document}\nПривет, PDF.\n\\end{document}\n"
    written = await user_client.put(f"/api/v1/projects/{pid}/files/main.tex", content=doc)
    # main.tex уже есть — он из шаблона test-lab, запись его заменяет.
    assert written.status_code == 200

    started = await user_client.post(f"/api/v1/projects/{pid}/builds")
    await build_worker.run()
    build = (await user_client.get(f"/api/v1/builds/{started.json()['id']}")).json()
    pdf = await user_client.get(f"/api/v1/builds/{build['id']}/pdf")

    assert started.status_code == 202
    assert (build["status"], build["has_pdf"], build["pages"]) == ("ok", True, 1)
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")


async def test_vkr_template_builds_with_saved_title_and_assignment(
    app: FastAPI, user_client: AsyncClient, build_worker: BuildWorker, compiler: CompilerClient
) -> None:
    app.state.templates = load_templates(TEMPLATE_FIXTURES / "_b51")
    build_worker.compiler = compiler
    body = {
        "title": "ВКР",
        "template_slug": "test-vkr-data",
        "fields": {},
        "vkr": {
            "title": {"topic": "Исследование & анализ"},
            "assignment": {
                "rows": [
                    {"question": "Обзор рынка", "volume_percent": 25, "due_date": "2026-12-19"}
                ]
            },
        },
    }
    response = await user_client.post("/api/v1/projects", json=body)
    assert response.status_code == 201, response.text
    project = f"/api/v1/projects/{response.json()['id']}"
    tree = await user_client.get(f"{project}/tree")
    assert {item["path"] for item in tree.json()["items"] if item["kind"] == "text"} == {
        "main.tex",
        "meta.tex",
        "chapters/first.tex",
        "chapters/second.tex",
        "chapters/third.tex",
    }
    scan = await user_client.put(f"{project}/vkr/scans/title", files={"file": ("title.pdf", PDF)})
    assert scan.status_code == 200, scan.text

    started = await user_client.post(f"{project}/builds")
    assert started.status_code == 202, started.text
    await build_worker.run()
    build = (await user_client.get(f"/api/v1/builds/{started.json()['id']}")).json()
    assert build["status"] == "ok", build["errors"]
    pdf = await user_client.get(f"/api/v1/builds/{build['id']}/pdf")
    assert pdf.status_code == 200
    text = extract_text(io.BytesIO(pdf.content))
    assert "Исследование & анализ" in text
    assert "Обзор рынка" in text
    assert "19.12.2026" in text


async def _document_pdf(
    client: AsyncClient, worker: BuildWorker, project: str, document: BuildDocument
) -> bytes:
    started = await client.post(f"{project}/builds", params={"document": document})
    assert started.status_code == 202, started.text
    await worker.run()
    url = f"/api/v1/builds/{started.json()['id']}"
    build = (await client.get(url)).json()
    assert build["status"] == "ok", (build["errors"], (await client.get(f"{url}/log")).text[-8000:])
    assert build["document"] == document
    pdf = await client.get(f"{url}/pdf")
    assert pdf.status_code == 200, pdf.text
    return pdf.content


@pytest.mark.parametrize("meta_in_body", [False, True], ids=["preamble", "body"])
async def test_mtuci_vkr_builds_library_with_saved_manual_bibliography(
    app: FastAPI,
    user_client: AsyncClient,
    build_worker: BuildWorker,
    compiler: CompilerClient,
    meta_in_body: bool,
) -> None:
    app.state.templates = load_templates(TEMPLATES_DIR)
    build_worker.compiler = compiler
    response = await user_client.post(
        "/api/v1/projects",
        json={"title": "Черновик с библиотекой", "template_slug": "mtuci-vkr", "fields": {}},
    )
    assert response.status_code == 201, response.text
    project_id = uuid.UUID(response.json()["id"])
    project = f"/api/v1/projects/{project_id}"

    # У раннего проекта T5.3 не было подключения библиотеки. В варианте с meta.tex
    # в теле есть ещё старое подключение из первой версии B5.4 — его нужно заменить.
    previous_hook = (
        r"\ifdefined\addbibresource\IfFileExists{vkr/library.bib}"
        r"{\addbibresource{vkr/library.bib}}{}\fi"
    )
    meta = await projects_service.read_text_file(build_worker.session, project_id, META_FILE)
    assert meta.content is not None
    await projects_service.write_generated_file(
        build_worker.session,
        writer(),
        project_id,
        META_FILE,
        meta.content.replace(LIBRARY_META_HOOK, previous_hook if meta_in_body else ""),
    )
    await build_worker.session.commit()
    assert LIBRARY_META_HOOK not in (await user_client.get(f"{project}/files/meta.tex")).text

    if meta_in_body:
        main_url = f"{project}/files/main.tex"
        main = (await user_client.get(main_url)).text
        moved = main.replace("\\input{meta}\n", "").replace(
            "\\begin{document}", "\\begin{document}\n\\input{meta}"
        )
        saved = await user_client.put(
            main_url, content=moved, headers={"Content-Type": "text/plain"}
        )
        assert saved.status_code == 200, saved.text

    bibliographic_text = b"@book{old, title={Existing bibliography entry}, date={2021}}\n"
    old = await user_client.put(
        f"{project}/files/references.bib",
        content=bibliographic_text,
        headers={"Content-Type": "text/plain"},
    )
    assert old.status_code == 200, old.text

    keys = []
    for title in ("Opening { brace", "Closing } brace"):
        created = await user_client.post(
            f"{project}/vkr/sources",
            json={
                "source": {
                    "method": "manual",
                    "record": {
                        "kind": "book",
                        "title": title,
                        "authors": ["Food and Agriculture Organization", "Иванов, Иван"],
                        "year": 2025,
                    },
                }
            },
        )
        assert created.status_code == 200, created.text
        keys.append(created.json()["cite_key"])
    updated_meta = (await user_client.get(f"{project}/files/meta.tex")).text
    assert LIBRARY_META_HOOK in updated_meta and previous_hook not in updated_meta
    references = ", ".join(rf"\cite{{{key}}}" for key in [*keys, "old"])
    citations = await user_client.put(
        f"{project}/files/sections/analysis.tex",
        content=rf"\section{{Анализ предметной области}} Ссылки {references}.",
        headers={"Content-Type": "text/plain"},
    )
    assert citations.status_code == 200, citations.text
    pdf = await _document_pdf(user_client, build_worker, project, "main")
    text = " ".join(extract_text(io.BytesIO(pdf)).split())
    assert all(f"[{number}]" in text for number in (1, 2, 3))
    assert "Existing bibliography entry" in text
    assert "Opening { brace" in text
    assert "Closing } brace" in text
    assert "Food and Agriculture Organization" in text
    assert (await user_client.get(f"{project}/files/references.bib")).content == bibliographic_text


async def test_mtuci_vkr_builds_an_empty_draft(
    app: FastAPI, user_client: AsyncClient, build_worker: BuildWorker, compiler: CompilerClient
) -> None:
    app.state.templates = load_templates(TEMPLATES_DIR)
    build_worker.compiler = compiler
    response = await user_client.post(
        "/api/v1/projects",
        json={"title": "Черновик ВКР", "template_slug": "mtuci-vkr", "fields": {}},
    )
    assert response.status_code == 201, response.text
    project = f"/api/v1/projects/{response.json()['id']}"
    pdf = await _document_pdf(user_client, build_worker, project, "main")
    pages = extract_text(io.BytesIO(pdf)).split("\f")
    assert "ВЫПУСКНАЯ КВАЛИФИКАЦИОННАЯ РАБОТА" in " ".join(pages[0].split())
    assert "ЗАДАНИЕ" in pages[1]
    assert "Задание принял к исполнению" in pages[2]
    assert pages[6].splitlines()[0] == "СОДЕРЖАНИЕ"
    assert pages[6].strip().splitlines()[-1] == "7"


@pytest.mark.parametrize(
    "topic",
    [
        "Проектирование системы регистрации и диспетчеризации заявок "
        "для учебной лаборатории вычислительных сетей",
        "LONG_IDENTIFIER_" * 12,
    ],
    ids=["prose", "single-word"],
)
async def test_standalone_mtuci_presentation_builds_with_embedded_montserrat(
    app: FastAPI,
    user_client: AsyncClient,
    build_worker: BuildWorker,
    compiler: CompilerClient,
    topic: str,
) -> None:
    app.state.templates = load_templates(TEMPLATES_DIR)
    build_worker.compiler = compiler
    created = await user_client.post(
        "/api/v1/projects",
        json={"title": "Пример", "template_slug": "beamer-mtuci", "fields": {"topic": topic}},
    )
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["kind"] == "slides"
    assert project["main_file"] == SLIDES_PATH

    pdf = await _document_pdf(
        user_client, build_worker, f"/api/v1/projects/{project['id']}", "main"
    )
    pages = list(PDFPage.get_pages(io.BytesIO(pdf)))
    assert len(pages) == 8
    text = " ".join(extract_text(io.BytesIO(pdf)).split())
    title = extract_text(io.BytesIO(pdf), page_numbers=[0])
    assert "".join(topic.split()) in "".join(title.split())
    cover = next(extract_pages(io.BytesIO(pdf), page_numbers=[0]))
    for box in cover:
        if isinstance(box, LTTextBox):
            assert all(
                0 <= char.x0 <= char.x1 <= 960 and 0 <= char.y0 <= char.y1 <= 540
                for line in box
                for char in line
                if isinstance(char, LTChar)
            )
    assert "Путь заявки от регистрации до закрытия" in text
    assert "Результаты на синтетических данных" in text
    assert "Выводы" in text
    assert "Сколько проверок прошло по каждой операции" in text
    faces = set()
    for page in pages:
        assert page.mediabox == pytest.approx((0, 0, 960, 540), abs=0.1)
        for reference in resolve1(page.resources["Font"]).values():
            font = resolve1(reference)
            name = font["BaseFont"].name.split("+")[-1]
            if name.startswith("Montserrat-"):
                descendant = resolve1(font["DescendantFonts"][0])
                descriptor = resolve1(descendant["FontDescriptor"])
                assert any(key.startswith("FontFile") for key in descriptor)
                faces.add(name)
    assert faces >= {
        "Montserrat-SemiBold-Identity-H",
        "Montserrat-Bold-Identity-H",
        "Montserrat-ExtraBold-Identity-H",
    }


@pytest.mark.parametrize("document", ["main", "electronic"])
async def test_thesis_front_matter_page_order(
    app: FastAPI,
    user_client: AsyncClient,
    build_worker: BuildWorker,
    compiler: CompilerClient,
    document: BuildDocument,
    db_session: AsyncSession,
) -> None:
    app.state.templates = load_templates(TEMPLATE_FIXTURES / "_b52")
    build_worker.compiler = compiler
    response = await user_client.post(
        "/api/v1/projects",
        json={
            "title": "Синтетическая ВКР",
            "template_slug": "test-vkr-documents",
            "fields": {},
            "vkr": {"title": {"topic": "Тема тестовой работы"}},
        },
    )
    assert response.status_code == 201, response.text
    pid = uuid.UUID(response.json()["id"])
    project = f"/api/v1/projects/{pid}"
    source_url = f"{project}/files/chapters/first.tex"
    heading = "Outline target"
    source = await user_client.get(source_url)
    written = await user_client.put(
        source_url,
        content=rf"\section*{{{heading}}}" + "\nFirst chapter.\n",
        headers={"If-Match": source.headers["etag"], "Content-Type": "text/plain"},
    )
    assert written.status_code == 200, written.text
    signed_pages = {
        "title": "SignedTitle",
        "assignment": r"SignedAssignment\newpage AssignmentContinued",
    }
    for slot, source in signed_pages.items():
        tex = (
            r"\documentclass[a4paper]{article}\pagestyle{empty}\begin{document}"
            + source
            + r"\end{document}"
        )
        scan = await compiler.compile(
            pack_project([("scan.tex", tex.encode())]), main="scan.tex", engine="xelatex"
        )
        assert scan.status == "ok" and scan.pdf is not None
        uploaded = await user_client.put(
            f"{project}/vkr/scans/{slot}", files={"file": (f"{slot}.pdf", scan.pdf)}
        )
        assert uploaded.status_code == 200, uploaded.text
    uploaded = await user_client.put(
        f"{project}/vkr/scans/review", files={"file": ("review.png", PIXEL_PNG)}
    )
    assert uploaded.status_code == 200, uploaded.text

    pdf = await _document_pdf(user_client, build_worker, project, document)
    pages = [page.splitlines() for page in extract_text(io.BytesIO(pdf)).rstrip("\f").split("\f")]
    lines = [[line.strip() for line in page if line.strip()] for page in pages]
    front = (
        [
            ["Print title: Тема тестовой работы"],
            ["Print assignment"],
            ["Supervisor review placeholder"],
            ["Reviewer placeholder"],
            ["Abstract"],
        ]
        if document == "main"
        else [
            ["SignedTitle"],
            ["SignedAssignment"],
            ["AssignmentContinued"],
            ["Supervisor review placeholder"],
            [],
            ["Abstract"],
        ]
    )
    assert lines[: len(front)] == front
    assert lines[len(front)] == ["Contents", str(len(front) + 1)]
    first_page = len(front) + 2
    assert lines[first_page - 1][-1] == str(first_page)
    assert heading in lines[first_page - 1]
    build = await latest_build(db_session, pid, document=document, status="ok")
    saved = await projects_service.get_project(db_session, pid)
    assert build is not None and saved is not None
    outline = await get_outline(db_session, saved)
    section = outline.sections[0]
    assert section.title == heading
    page = await resolve_page(
        build_worker.storage,
        compiler,
        build,
        outline,
        section_id=section.section_id,
        source_revision=outline.source_revision,
    )
    assert (page.status, page.first_page, page.build_id) == ("mapped", first_page, build.id)


async def test_mtuci_vkr_builds_both_documents_with_scans(
    app: FastAPI, user_client: AsyncClient, build_worker: BuildWorker, compiler: CompilerClient
) -> None:
    app.state.templates = load_templates(TEMPLATES_DIR)
    build_worker.compiler = compiler
    response = await user_client.post(
        "/api/v1/projects",
        json={
            "title": "Синтетическая записка",
            "template_slug": "mtuci-vkr",
            "fields": {},
            "vkr": {
                "title": {"topic": "Проектирование журнала", "supervisor": "М. О. Кузнецова"},
                "assignment": {
                    "rows": [
                        {
                            "question": "Проверка синтетического журнала",
                            "volume_percent": 60,
                            "due_date": "2026-05-29",
                        }
                    ]
                },
            },
        },
    )
    assert response.status_code == 201, response.text
    project = f"/api/v1/projects/{response.json()['id']}"
    example = TEMPLATES_DIR / "_examples" / "vkr-thesis"
    for path in sorted(example.rglob("*")):
        relative = path.relative_to(example).as_posix()
        if not path.is_file() or relative.split("/")[0] not in {
            "sections",
            "figures",
            "references.bib",
        }:
            continue
        url = f"{project}/files/{relative}"
        old = await user_client.get(url)
        assert old.status_code in (200, 404), old.text
        exists = old.status_code == 200
        condition = {"If-Match": old.headers["etag"]} if exists else {"If-None-Match": "*"}
        written = await user_client.put(
            url, content=path.read_bytes(), headers={"Content-Type": "text/plain", **condition}
        )
        assert written.status_code == (200 if exists else 201), written.text

    scans = {
        "title": ["SignedTitle"],
        "assignment": ["SignedAssignmentA", "SignedAssignmentB", "SignedAssignmentC"],
        "supervisor_review": ["SignedSupervisorReview"],
        "review": ["SignedReview"],
    }
    for slot, labels in scans.items():
        tex = (
            r"\documentclass[a4paper]{article}\pagestyle{empty}\begin{document}"
            + r"\newpage ".join(labels)
            + r"\end{document}"
        )
        scan = await compiler.compile(
            pack_project([("scan.tex", tex.encode())]), main="scan.tex", engine="xelatex"
        )
        assert scan.status == "ok" and scan.pdf is not None, scan.log[-4000:]
        upload = await user_client.put(
            f"{project}/vkr/scans/{slot}", files={"file": (f"{slot}.pdf", scan.pdf)}
        )
        assert upload.status_code == 200, upload.text

    printed = await _document_pdf(user_client, build_worker, project, "main")
    electronic = await _document_pdf(user_client, build_worker, project, "electronic")
    print_pages = extract_text(io.BytesIO(printed)).strip("\f").split("\f")
    electronic_pages = extract_text(io.BytesIO(electronic)).strip("\f").split("\f")
    signed_pages = [label for labels in scans.values() for label in labels]
    assert len(electronic_pages) == len(print_pages) + 1
    assert [page.strip() for page in electronic_pages[:6]] == signed_pages
    assert "Проектирование журнала" in print_pages[0]
    assert "Проверка синтетического журнала" in print_pages[1]
    assert "29.05.2026" in print_pages[1]
    assert "Задание принял к исполнению" in print_pages[2]
    assert "ОТЗЫВ РУКОВОДИТЕЛЯ" in print_pages[3]
    assert "РЕЦЕНЗИЯ" in print_pages[4]
    assert all(label not in "".join(print_pages) for label in signed_pages)

    for pages, contents, chapter in [(print_pages, 7, 9), (electronic_pages, 8, 10)]:
        assert "АННОТАЦИЯ" in pages[contents - 2]
        assert pages[contents - 1].startswith("СОДЕРЖАНИЕ")
        assert pages[contents - 1].strip().splitlines()[-1] == str(contents)
        assert "Анализ предметной области" in pages[chapter - 1]
        assert pages[chapter - 1].strip().splitlines()[-1] == str(chapter)
        for page in pages[: contents - 1]:
            assert not any(line.strip().isdigit() for line in page.splitlines())


async def test_defense_documents_compile_the_same_slides_from_different_main_files(
    app: FastAPI, user_client: AsyncClient, build_worker: BuildWorker, compiler: CompilerClient
) -> None:
    app.state.templates = load_templates(TEMPLATE_FIXTURES / "_b52")
    build_worker.compiler = compiler
    response = await user_client.post(
        "/api/v1/projects",
        json={"title": "ВКР", "template_slug": "test-vkr-documents", "fields": {}},
    )
    assert response.status_code == 201, response.text
    project = f"/api/v1/projects/{response.json()['id']}"
    for path, label in [(SLIDES_PATH, "Slides"), (HANDOUT_PATH, "Handout")]:
        tex = (
            r"\documentclass{article}\input{meta}\begin{document}"
            + label
            + rf"\par\input{{{SLIDE_CONTENT_PATH}}}\end{{document}}"
        )
        assert (await user_client.put(f"{project}/files/{path}", content=tex)).status_code == 201
    assert (
        await user_client.put(f"{project}/files/{SLIDE_CONTENT_PATH}", content="Shared slide")
    ).status_code == 201

    slides = await _document_pdf(user_client, build_worker, project, "slides")
    handout = await _document_pdf(user_client, build_worker, project, "handout")
    assert "Slides\nShared slide" in extract_text(io.BytesIO(slides))
    assert "Handout\nShared slide" in extract_text(io.BytesIO(handout))


SYNCTEX_MAIN_TEX = r"""\documentclass{article}
\usepackage{fontspec}
\setmainfont{Liberation Serif}
\usepackage[russian]{babel}
\begin{document}
\input{sections/intro}
\end{document}
"""
SYNCTEX_INTRO_TEX = """Первый абзац раздела.

Второй абзац раздела, отдельной строкой.
"""


async def test_api_synctex_with_real_compiler(
    app: FastAPI,
    user_client: AsyncClient,
    build_worker: BuildWorker,
    project: dict[str, Any],  # Any — проект как JSON из ответа API
    compiler: CompilerClient,
) -> None:
    build_worker.compiler = compiler
    app.dependency_overrides[get_api_compiler] = lambda: compiler
    pid = project["id"]
    await user_client.put(f"/api/v1/projects/{pid}/files/main.tex", content=SYNCTEX_MAIN_TEX)
    await user_client.put(
        f"/api/v1/projects/{pid}/files/sections/intro.tex", content=SYNCTEX_INTRO_TEX
    )
    started = await user_client.post(f"/api/v1/projects/{pid}/builds")
    await build_worker.run()
    url = f"/api/v1/builds/{started.json()['id']}/synctex"

    view = await user_client.get(f"{url}/view", params={"path": "sections/intro.tex", "line": 3})
    [box, *_] = view.json()["boxes"]
    middle = {"page": box["page"], "x": box["x"] + 20, "y": box["y"] + box["height"] / 2}
    edit = await user_client.get(f"{url}/edit", params=middle)
    # Низ страницы: только номер, а страница ушла в печать на строке \end{document}.
    bottom = await user_client.get(f"{url}/edit", params={"page": 1, "x": 306, "y": 760})
    meta = await user_client.get(f"{url}/view", params={"path": "meta.tex", "line": 1})

    assert box["page"] == 1
    assert edit.json() == {"source": {"path": "sections/intro.tex", "line": 3}}
    assert bottom.json() == {"source": None}
    assert meta.json() == {"boxes": []}


# Все макросы meta.tex (9.6) из профиля и полей шаблона test-lab подряд.
META_MAIN_TEX = r"""\documentclass{article}
\usepackage{fontspec}
\setmainfont{Liberation Serif}
\usepackage[russian]{babel}
\input{meta}
\begin{document}
\bbtLastName, \bbtFirstName, \bbtMiddleName. \bbtShortName. \bbtFullName.
\bbtGroup, \bbtFaculty, \bbtDepartment. \bbtDiscipline. \bbtCity, \bbtYear.
\bbtLabNumber. \bbtLabTitle. \bbtVariant.
\end{document}
"""
HARD = "Ёлкин-Палкин & Co_1 #2 {x} ~ ^ \\ %"


async def test_meta_with_tex_special_characters_builds(
    user_client: AsyncClient,
    build_worker: BuildWorker,
    project: dict[str, Any],  # Any — проект как JSON из ответа API
    compiler: CompilerClient,
) -> None:
    build_worker.compiler = compiler
    pid = project["id"]
    profile = {
        "last_name": HARD,
        "first_name": "_Пётр",
        "middle_name": "{С}",
        "group_name": "БВТ#1",
        "faculty": "50% $",
        "department": "\\textbf{x}",
    }
    fields = {"lab_number": 1, "lab_title": HARD, "variant": "Строка 1\n\nСтрока 2"}
    assert (await user_client.put("/api/v1/profile", json=profile)).status_code == 200
    patched = await user_client.patch(f"/api/v1/projects/{pid}", json={"fields": fields})
    assert patched.status_code == 200
    await user_client.put(f"/api/v1/projects/{pid}/files/main.tex", content=META_MAIN_TEX)

    started = await user_client.post(f"/api/v1/projects/{pid}/builds")
    await build_worker.run()
    build = (await user_client.get(f"/api/v1/builds/{started.json()['id']}")).json()

    assert (build["status"], build["errors"], build["has_pdf"]) == ("ok", [], True)


# Титульник: трудные случаи (T2.1). Профиль и поля проекта по умолчанию — обычный титул;
# каждый случай меняет в них то, что проверяет. meta.tex создаёт render_meta, как в проекте.
TITLE_PROFILE = {
    "last_name": "Смирнов",
    "first_name": "Илья",
    "middle_name": "Андреевич",
    "group_name": "БВТ2401",
    "faculty": "Информационные технологии",
    "department": "Математическая кибернетика и информационные технологии",
}
TITLE_FIELDS: dict[str, str | int] = {
    "discipline": "Структуры и алгоритмы обработки данных",
    "lab_number": 2,
    "lab_title": "Методы поиска в массиве",
    "variant": "12",
    "teacher": "доц. Петров П. П.",
    "work_type": "Лабораторная работа",
}
# 196 символов — почти предел строкового поля (200).
LONG_TOPIC = (
    "Разработка и сравнительный анализ эффективности алгоритмов сортировки слиянием, "
    "быстрой сортировки и пирамидальной сортировки на массивах большого размера "
    "с замерами времени работы и объёма памяти"
)


LONG_NAME = {
    "last_name": "Константинопольская-Преображенская",
    "first_name": "Александра",
    "middle_name": "Вячеславовна",
}
LONG_TEACHER = "ст. преп. кафедры МКиИТ, к.т.н. Ахмедова-Здравомыслова Е. В."


def _max_length(words: str) -> str:
    """Слова, повторённые до 200 символов — предела полей профиля и строковых полей."""
    return (words * 20)[:200].strip()


@dataclass(frozen=True)
class TitleCase:
    profile: dict[str, str] = field(default_factory=dict)
    fields: dict[str, str | int] = field(default_factory=dict)
    # Строки первой страницы; пробелы и переводы строк — один пробел.
    expected: tuple[str, ...] = ()
    # Чего на первой странице быть не должно.
    absent: tuple[str, ...] = ()


TITLE_CASES = {
    # Длинная двойная фамилия и преподаватель с должностью и степенью: вместе не помещаются
    # в строку блока подписей.
    "long-name": TitleCase(
        profile=LONG_NAME,
        fields={"teacher": LONG_TEACHER},
        expected=("Константинопольская-Преображенская А. В.", "Ахмедова-Здравомыслова Е. В."),
    ),
    # Самый высокий титул из жизни: кафедра, дисциплина и тема — каждая на пределе поля,
    # длинные ФИО и преподаватель. ФИО и группа по 200 символов не бывают, их не проверяем.
    "max-lengths": TitleCase(
        profile=LONG_NAME
        | {"department": _max_length("Математическая кибернетика и информационные технологии ")},
        fields={
            "discipline": _max_length("Структуры и алгоритмы обработки данных "),
            "lab_title": _max_length("Очень длинная тема работы "),
            "teacher": LONG_TEACHER,
        },
    ),
    "yo": TitleCase(
        profile={"last_name": "Ёлкина", "first_name": "Алёна", "middle_name": "Фёдоровна"},
        # Кавычки внутри темы — часть темы, класс их не трогает.
        fields={"lab_title": "«Ёмкость» и «объём» хеш-таблиц", "teacher": "проф. Королёв Ё. Ё."},
        expected=("Ёлкина А. Ф.", "на тему ««Ёмкость» и «объём» хеш-таблиц»", "Королёв Ё. Ё."),
    ),
    "double-surname": TitleCase(
        profile={"last_name": "Петрова-Водкина", "first_name": "Анна", "middle_name": "Сергеевна"},
        expected=("Петрова-Водкина А. С.",),
    ),
    "no-middle-name": TitleCase(
        profile={"last_name": "Ли", "first_name": "Виктория", "middle_name": ""},
        expected=("Ли В.",),
    ),
    "special-chars": TitleCase(
        fields={
            "lab_title": 'Хеш-таблицы & деревья: 100% покрытие hash_map_put, #1 $5 {x} ~ ^ \\ "к"'
        },
        expected=("Хеш-таблицы & деревья: 100% покрытие hash_map_put, #1 $5 {x}",),
    ),
    "long-topic": TitleCase(
        fields={"lab_title": LONG_TOPIC},
        expected=("на тему «Разработка и сравнительный анализ",),
    ),
    # Студент ввёл как в методичке: со словом «Кафедра», в кавычках, с точкой.
    "quoted": TitleCase(
        profile={"department": "Кафедра «МКиИТ»"},
        fields={
            "discipline": "«Структуры и алгоритмы обработки данных».",
            "lab_title": '"Методы поиска в массиве."',
        },
        expected=(
            "Кафедра «МКиИТ»",
            "по дисциплине «Структуры и алгоритмы обработки данных» на тему",
            "на тему «Методы поиска в массиве» Вариант",
        ),
        # Прямые кавычки шрифт печатает как ”.
        absent=("««", "»»", "”"),
    ),
    # «Кафедра» внутри кавычек и заглавными, с двоеточием.
    "department-word": TitleCase(
        profile={"department": "«КАФЕДРА: МКиИТ»."},
        expected=("Кафедра «МКиИТ»",),
        absent=("КАФЕДРА", "««"),
    ),
    # Кавычки внутри значения и многоточие — часть текста: остаются.
    "kept-quotes": TitleCase(
        fields={
            "discipline": "Алгоритмы и структуры данных...",
            "lab_title": "«Быстрая» сортировка против «пирамидальной»",
        },
        expected=(
            "по дисциплине «Алгоритмы и структуры данных...»",
            "на тему ««Быстрая» сортировка против «пирамидальной»»",
        ),
    ),
}


@functools.cache
def _lab_template() -> Template:
    return load_templates(TEMPLATES_DIR)["mtuci-lab"]


def _page_text(pdf: bytes, page: int) -> str:
    return " ".join(extract_text(io.BytesIO(pdf), page_numbers=[page]).split())


@pytest.mark.parametrize("case", TITLE_CASES.values(), ids=TITLE_CASES.keys())
async def test_title_page_edge_case(compiler: CompilerClient, case: TitleCase) -> None:
    """Собирается без ошибок, не вылезает за поле и помещается на один лист."""
    template = _lab_template()
    profile = Profile(user_id=uuid.uuid4(), **(TITLE_PROFILE | case.profile))
    meta = render_meta(profile, template.manifest, TITLE_FIELDS | case.fields)
    files = {**template.files, META_FILE: meta}
    archive = pack_project([(path, text.encode()) for path, text in files.items()])

    result = await compiler.compile(archive, main=template.manifest.main, engine="xelatex")

    assert result.status == "ok", result.log.decode(errors="replace")[-3000:]
    assert result.pdf is not None
    assert b"Overfull \\hbox" not in result.log
    title, next_page = _page_text(result.pdf, 0), _page_text(result.pdf, 1)
    assert title.startswith("Министерство цифрового развития")
    assert "Москва" in title
    assert "Преподаватель" not in next_page
    for text in case.expected:
        assert text in title
    for text in case.absent:
        assert text not in title
