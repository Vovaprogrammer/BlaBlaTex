"""Поиск и привязка текущей карты ВКР к выбранной сборке."""

from uuid import UUID

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.builds.service import latest_build
from app.modules.projects.service import get_project
from app.modules.projects.tools import read_lines
from app.modules.vkr_outline.index import SourceFile, index_outline
from app.modules.vkr_outline.pdf import resolve_page
from app.modules.vkr_outline.schemas import VkrPage
from app.modules.vkr_outline.search import search_outline
from app.modules.vkr_outline.service import get_outline
from tests.build_worker import BuildWorker
from tests.helpers import CreateProject


def test_search_uses_deepest_ranges_and_filters_before_limit() -> None:
    main = "main.tex"
    files = {
        main: SourceFile(
            "\\chapter{Один}\n\\input{shared}\n\\chapter{Два}\n"
            "\\section{Детали}\n\\input{shared}\n\\input{inside}\n",
            1,
        ),
        "shared.tex": SourceFile("Подстрока_100%.\n", 2),
        "inside.tex": SourceFile("Текст другого файла.\nПодстрока_100%.\n", 3),
        "aaa.tex": SourceFile("Не подключён: подстрока_100%.", 4),
    }
    outline = index_outline(main, files)
    first, second = outline.sections
    child = second.children[0]
    matches = search_outline(main, files, "ПОДСТРОКА_100%", 50)
    assert [item.path for item in matches.items] == ["inside.tex", "shared.tex"]
    shared = matches.items[1]
    assert [(item.chapter_id, item.section_id) for item in shared.locations] == [
        (first.section_id, first.section_id),
        (second.section_id, child.section_id),
    ]

    scoped = search_outline(
        main,
        files,
        "подстрока_100%",
        1,
        section_id=first.section_id,
        source_revision=matches.source_revision,
    )
    assert [item.path for item in scoped.items] == ["shared.tex"]
    source = scoped.items[0].locations[0].source
    result = read_lines(
        source.path, source.version, files[source.path].content, source.start_line, source.end_line
    )
    assert result.text == "1\tПодстрока_100%."


def test_scoped_search_stops_before_indented_sibling_heading() -> None:
    main = "main.tex"
    files = {main: SourceFile("\\chapter{Первая}\nТекст.\n  \\chapter{Соседняя}\n", 1)}
    outline = index_outline(main, files)
    first, second = outline.sections
    assert first.ranges[0].end_line == 2
    result = search_outline(
        main,
        files,
        "Соседняя",
        50,
        section_id=first.section_id,
        source_revision=outline.source_revision,
    )
    assert result.items == []
    unscoped = search_outline(main, files, "Соседняя", 50)
    assert [loc.section_id for loc in unscoped.items[0].locations] == [second.section_id]


async def test_page_rejects_nearby_text_and_stale_sources_and_uses_cache(
    user_client: AsyncClient,
    create_project: CreateProject,
    build_worker: BuildWorker,
    db_session: AsyncSession,
) -> None:
    pid = (await create_project("test-vkr"))["id"]
    url = f"/api/v1/projects/{pid}"
    path = "chapters/intro.tex"
    project = await get_project(db_session, UUID(pid))
    assert project is not None
    outline = await get_outline(db_session, project)
    heading = outline.sections[0].heading
    section_id = outline.sections[0].section_id

    for _ in range(2):
        response = await user_client.post(f"{url}/builds")
        assert response.status_code == 202, response.text
        await build_worker.run()
    build = await latest_build(db_session, UUID(pid), status="ok")
    assert build is not None and build.vkr_source_revision == outline.source_revision
    assert len(build_worker.fake.requests) == 1

    fake = build_worker.fake
    fake.synctex_answers = {
        "view": {"boxes": [{"page": 1, "x": 50, "y": 60, "width": 15, "height": 10}]},
        "edit": {"source": {"path": path, "line": heading.end_line + 1}},
    }

    async def current_page() -> VkrPage:
        return await resolve_page(
            build_worker.storage,
            fake.client(),
            build,
            outline,
            section_id=section_id,
            source_revision=outline.source_revision,
        )

    assert (await current_page()).status == "unavailable"
    fake.synctex_answers["edit"]["source"]["line"] = heading.start_line
    assert (await current_page()).first_page == 1

    # Оба заголовка могли попасть на разные страницы, но SyncTeX видит одну строку.
    outline.sections.append(outline.sections[0].model_copy(update={"section_id": "same-line"}))
    calls = len(fake.synctex_requests)
    assert (await current_page()).status == "unavailable"
    assert len(fake.synctex_requests) == calls
    outline.sections.pop()

    revision = build.vkr_source_revision
    build.vkr_source_revision = None
    assert (await current_page()).status == "unavailable"
    build.vkr_source_revision = revision

    source = await user_client.get(f"{url}/files/{path}")
    edited = await user_client.put(
        f"{url}/files/{path}",
        content="\\chapter{Изменённый заголовок}\n",
        headers={"If-Match": source.headers["etag"], "Content-Type": "text/plain"},
    )
    assert edited.status_code == 200, edited.text
    current = await get_outline(db_session, project)
    stale = await resolve_page(
        build_worker.storage,
        fake.client(),
        build,
        current,
        section_id=current.sections[0].section_id,
        source_revision=current.source_revision,
    )
    assert (stale.status, stale.first_page) == ("stale", None)
