"""Исходное место из SyncTeX отправки и консервативный перенос по тексту."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.storage import BlobNotFoundError, Storage
from app.modules.auth.models import User
from app.modules.builds.compiler import CompilerClient, CompilerError
from app.modules.vkr_comments.schemas import Anchor, Chapter, Fragment, PdfPoint, Position, Target
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_submissions import service as submissions
from app.modules.vkr_submissions.snapshot_files import submitted_files


def unique_offset(content: str, phrase: str) -> int | None:
    start = content.find(phrase)
    if start < 0 or content.find(phrase, start + 1) >= 0:
        return None
    return start


def inside_word(content: str, offset: int) -> bool:
    return 0 < offset < len(content) and content[offset - 1].isalnum() and content[offset].isalnum()


def matches_edges(content: str, start: int, fragment: Fragment) -> bool:
    # Например, «метод» после замены на «методика» всё ещё встречается ровно один раз.
    return (
        inside_word(content, start) == fragment.inside_left
        and inside_word(content, start + len(fragment.phrase)) == fragment.inside_right
    )


def locate(fragment: Fragment, path: str, version: int, content: str) -> Position:
    """Вызывается только для того же UUID файла. Путь может измениться."""
    if version == fragment.version:
        line = fragment.line
    elif fragment.phrase not in content:
        return Position(state="changed")
    elif not fragment.unique or (start := unique_offset(content, fragment.phrase)) is None:
        return Position(state="ambiguous")
    elif not matches_edges(content, start, fragment):
        return Position(state="changed")
    else:
        line = content.count("\n", 0, start) + 1
    moved = (path, line) != (fragment.path, fragment.line)
    return Position(state="moved" if moved else "unchanged", path=path, line=line, version=version)


async def bind(
    session: AsyncSession,
    pid: UUID,
    sid: UUID,
    user: User,
    target: Target,
    storage: Storage,
    compiler: CompilerClient | None,
) -> Anchor:
    submission = await submissions.get_submission(session, pid, sid, user)
    outline = VkrOutline.model_validate(submission.outline)
    anchor = Anchor(target=target)
    if isinstance(target, Chapter):
        if not any(item.section_id == target.section_id for item in outline.sections):
            raise submissions.not_found()
        anchor.section_id = target.section_id
    if not isinstance(target, PdfPoint):
        return anchor

    pdf = await submissions.get_pdf(session, pid, sid, user, target.document)
    if pdf.pages is not None and target.page > pdf.pages:
        raise AppError(ErrorCode.VALIDATION_ERROR, "В этом PDF нет такой страницы", 422)
    if not pdf.synctex_sha256 or compiler is None:
        return anchor
    try:
        synctex = await storage.get(pdf.synctex_sha256)
        await session.close()
        result = await compiler.synctex_edit(synctex, page=target.page, x=target.x, y=target.y)
    except (BlobNotFoundError, CompilerError):
        return anchor
    source = result.source
    if source is None or source.line < 1:
        return anchor
    file = (await submitted_files(session, sid, [source.path])).get(source.path)
    if not file or file.info.role != "source" or not file.content or not file.file_id:
        return anchor
    if target.document == "main":
        chapters = [
            chapter.section_id
            for chapter in outline.sections
            if any(
                span.path == source.path and span.start_line <= source.line <= span.end_line
                for span in chapter.ranges
            )
        ]
        if len(chapters) == 1:
            anchor.section_id = chapters[0]
    lines = file.content.split("\n")
    if source.line > len(lines):
        return anchor
    line = lines[source.line - 1]
    phrase = target.quote or line.strip()
    if not phrase.strip() or len(phrase) > 2000 or phrase not in line:
        return anchor
    start = line.index(phrase)
    anchor.fragment = Fragment(
        inside_left=inside_word(line, start),
        inside_right=inside_word(line, start + len(phrase)),
        path=source.path,
        file_id=file.file_id,
        version=file.info.version,
        line=source.line,
        phrase=phrase,
        unique=unique_offset(file.content, phrase) is not None,
    )
    return anchor
