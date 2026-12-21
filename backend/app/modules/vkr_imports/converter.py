"""Клиент изолированного Pandoc. В HTTP-теле передаются только байты документа."""

import asyncio
import base64
import binascii
import io
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile, ZipFile

import httpx
from pydantic import BaseModel, Field, JsonValue, ValidationError

from app.core.errors import AppError, ErrorCode
from app.modules.materials.convert import Failure, check_archive
from app.modules.projects.filetypes import check_binary
from app.modules.projects.service import MB, UPLOAD_FILE_MAX_BYTES
from app.modules.vkr_imports.schemas import VkrImportIssue

MAX_ARCHIVE_PARTS = 10_000
MAX_UNPACKED_BYTES = 200 * MB
MAX_RESPONSE_BYTES = 64 * MB
CONVERSION_TIMEOUT = 60


class ConversionError(Exception):
    """Безопасное сообщение об ошибке конвертации, без текста документа и логов Pandoc."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class ImageData(BaseModel):
    name: str = Field(pattern=r"^image-[1-9]\d{0,2}\.(png|jpg)$")
    mime: Literal["image/png", "image/jpeg"]
    data: str

    def bytes(self) -> bytes:
        try:
            raw = base64.b64decode(self.data, validate=True)
            extension = "png" if self.mime == "image/png" else "jpg"
            check_binary(f"image.{extension}", io.BytesIO(raw))
        except (ValueError, binascii.Error, AppError):
            raise ConversionError("Конвертер вернул повреждённое изображение.") from None
        if len(raw) > UPLOAD_FILE_MAX_BYTES:
            raise ConversionError("Изображение превышает допустимый размер.")
        return raw


class ConvertedDocx(BaseModel):
    blocks: list[JsonValue]
    images: dict[str, ImageData] = Field(default_factory=dict, max_length=100)
    issues: list[VkrImportIssue] = Field(default_factory=list, max_length=201)


def validate_docx(data: bytes, filename: str) -> None:
    if Path(filename).suffix.lower() != ".docx":
        raise AppError(ErrorCode.UNSUPPORTED_FILE_TYPE, "Загрузите документ Word .docx.", 415)
    if len(data) > UPLOAD_FILE_MAX_BYTES:
        raise AppError(ErrorCode.PAYLOAD_TOO_LARGE, "Документ Word больше 20 МБ.", 413)
    # Сначала проверка размера оглавления из штатной загрузки, затем лимиты materials.
    check_binary("document.docx", io.BytesIO(data))
    try:
        check_archive(data, MAX_UNPACKED_BYTES, MAX_ARCHIVE_PARTS)
        with ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names or len(set(names)) != len(names):
                raise BadZipFile
    except Failure:
        raise AppError(
            ErrorCode.PAYLOAD_TOO_LARGE, "Распакованный документ Word слишком велик.", 413
        ) from None
    except BadZipFile:
        raise AppError(ErrorCode.UNSUPPORTED_FILE_TYPE, "Документ Word повреждён.", 415) from None


async def convert(data: bytes, socket_path: Path) -> ConvertedDocx:
    transport = httpx.AsyncHTTPTransport(uds=str(socket_path), retries=0)
    try:
        async with (
            asyncio.timeout(CONVERSION_TIMEOUT + 5),
            httpx.AsyncClient(
                base_url="http://docx-converter", transport=transport, trust_env=False
            ) as client,
            client.stream(
                "POST", "/convert", content=data, timeout=CONVERSION_TIMEOUT + 5
            ) as response,
        ):
            if response.status_code == 422:
                raise ConversionError("Документ Word не удалось прочитать.")
            if response.status_code == 413:
                raise ConversionError("Объём данных после переноса слишком велик.")
            if response.status_code == 504:
                raise ConversionError("Документ Word не обработан за 60 секунд.")
            response.raise_for_status()
            output = bytearray()
            async for chunk in response.aiter_bytes():
                output += chunk
                if len(output) > MAX_RESPONSE_BYTES:
                    raise ConversionError("Объём данных после переноса слишком велик.")
        return await asyncio.to_thread(ConvertedDocx.model_validate_json, output)
    except httpx.ConnectError:
        raise ConversionError("Конвертер Word временно недоступен.", retryable=True) from None
    except (TimeoutError, httpx.TimeoutException):
        raise ConversionError("Документ Word не обработан за 60 секунд.") from None
    except (httpx.HTTPError, ValidationError):
        raise ConversionError("Конвертер Word не смог завершить обработку.") from None
