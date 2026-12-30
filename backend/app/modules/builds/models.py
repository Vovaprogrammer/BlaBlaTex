"""Сборки проектов (architecture.md 5). Файлы сборки лежат в Storage, здесь — их sha256."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, literal_values
from app.core.events import BuildDocument
from app.modules.builds.schemas import BuildStatus
from app.modules.projects.schemas import Engine

SHA256_LENGTH = 64

# Уникальные индексы, по именам которых сервис узнаёт, что у проекта уже есть такая сборка.
ONE_QUEUED_INDEX = "ix_builds_one_queued_per_document"
ONE_RUNNING_INDEX = "ix_builds_one_running_per_project"
# Условие индекса очереди: queue_build передаёт его в ON CONFLICT тем же текстом.
ONE_QUEUED_WHERE = "status = 'queued'"


class Build(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Одна сборка проекта: queued → running → ok | error | timeout.

    Итог пишется один раз, дальше строка не меняется: новая сборка — новая строка.
    """

    __tablename__ = "builds"
    __table_args__ = (
        CheckConstraint(f"status IN ({literal_values(BuildStatus)})", name="status"),
        CheckConstraint(f"engine IN ({literal_values(Engine)})", name="engine"),
        CheckConstraint(f"document IN ({literal_values(BuildDocument)})", name="document"),
        # Последняя сборка выбранного документа проекта.
        Index("ix_builds_project_document_created_at", "project_id", "document", "created_at"),
        # Кэш: успешная сборка проекта с теми же входными данными.
        Index("ix_builds_project_id_inputs_hash", "project_id", "inputs_hash"),
        # Одна ожидающая сборка каждого вида и одна выполняющаяся на проект.
        Index(
            ONE_QUEUED_INDEX,
            "project_id",
            "document",
            unique=True,
            postgresql_where=text(ONE_QUEUED_WHERE),
        ),
        Index(
            ONE_RUNNING_INDEX,
            "project_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    document: Mapped[BuildDocument] = mapped_column(String(16), server_default="main")
    status: Mapped[BuildStatus] = mapped_column(String(16))
    # До первой повторной отправки срок отсчитывается от created_at.
    last_retry_at: Mapped[datetime | None]
    engine: Mapped[Engine] = mapped_column(String(16))
    # Ключ кэша (architecture.md 6). null — до компилятора дело не дошло: например,
    # в проекте нет главного файла.
    inputs_hash: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    # Отпечаток редактируемых исходников карты на момент подготовки входов ВКР.
    vkr_source_revision: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    vkr_inputs_digest: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    pdf_sha256: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    log_sha256: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    synctex_sha256: Mapped[str | None] = mapped_column(String(SHA256_LENGTH))
    # Ошибки и предупреждения из лога — список BuildError (builds/schemas.py) в JSON.
    errors: Mapped[list[dict[str, str | int | None]]] = mapped_column(JSONB, default=list)
    pages: Mapped[int | None]
    duration_ms: Mapped[int | None]
    # Имя PDF для скачивания, без .pdf (architecture.md 9.1): по полям проекта и профилю на
    # момент, когда сборка читала файлы. null — сборка до B3.2: имя считается по данным сейчас.
    pdf_name: Mapped[str | None] = mapped_column(String(255))
    # Когда сборку начали; null — ещё в очереди. По нему находят зависшие сборки.
    started_at: Mapped[datetime | None]
