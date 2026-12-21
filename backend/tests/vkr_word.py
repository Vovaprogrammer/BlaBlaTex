"""Синтетический DOCX со структурами Word, которые использует импорт ВКР."""

import io
from base64 import b64decode
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE_DOI = "10.1234/fixture"
BODY_MARKER = "Синтетический пример импорта"
NOTE_MARKER = "Сноска из Word"
TABLE_MARKER = "Строка примера"
HEADING = "Анализ макета"
SUBHEADING = "Проверка данных"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
_OPENXML_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml"
_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGA"
    "WjR9awAAAABJRU5ErkJggg=="
)
_JPEG = b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAAQABABAREA/8QAFQAB"
    "AQAAAAAAAAAAAAAAAAAAAAT/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAA/AJwH/9k="
)


def _paragraph(text: str, properties: str = "") -> str:
    return f"<w:p>{properties}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"


def _heading(level: int, title: str) -> str:
    return _paragraph(title, f'<w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr>')


def _drawing(relation: str, number: int) -> str:
    return f"""<w:p><w:r><w:drawing><wp:inline>
      <wp:extent cx="360000" cy="360000"/>
      <wp:docPr id="{number}" name="Рисунок {number}" descr="Рисунок примера"/>
      <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
        <pic:pic>
          <pic:nvPicPr><pic:cNvPr id="{number}" name="Рисунок {number}"/>
            <pic:cNvPicPr/></pic:nvPicPr>
          <pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch>
            </pic:blipFill>
          <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="360000" cy="360000"/>
            </a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
        </pic:pic>
      </a:graphicData></a:graphic>
    </wp:inline></w:drawing></w:r></w:p>"""


def make_docx() -> bytes:
    """Собирает Word-файл с двумя главами, сноской, таблицей, формулой, PNG и JPEG."""
    list_props = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
    table_rows = "".join(
        "<w:tr>"
        + ("<w:trPr><w:tblHeader/></w:trPr>" if header else "")
        + "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="1700" w:type="dxa"/></w:tcPr>{_paragraph(text)}</w:tc>'
            for text in row
        )
        + "</w:tr>"
        for header, row in ((True, ("Параметр", "Значение")), (False, (TABLE_MARKER, "42")))
    )
    document = f"""<w:document xmlns:w="{_W}" xmlns:r="{_R}"
      xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
      xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
      xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
      <w:body>
        {_heading(1, HEADING)}
        {_paragraph(f"{BODY_MARKER}. Сверены источники [5] и [9].")}
        <w:p><w:r><w:rPr><w:b/><w:i/><w:highlight w:val="yellow"/></w:rPr>
          <w:t xml:space="preserve">Выделенный фрагмент </w:t></w:r>
          <w:r><w:footnoteReference w:id="1"/></w:r></w:p>
        {_heading(2, SUBHEADING)}
        {_paragraph("Первый шаг", list_props)}
        {_paragraph("Второй шаг", list_props)}
        <w:tbl><w:tblPr><w:tblW w:w="3400" w:type="dxa"/></w:tblPr>
          <w:tblGrid><w:gridCol w:w="1700"/><w:gridCol w:w="1700"/></w:tblGrid>
          {table_rows}</w:tbl>
        <w:p><m:oMath><m:r><m:t>x</m:t></m:r><m:r><m:t>+</m:t></m:r>
          <m:r><m:t>1</m:t></m:r></m:oMath></w:p>
        {_drawing("rIdPng", 1)}
        {_drawing("rIdJpeg", 2)}
        <w:p><w:r><w:pict/></w:r></w:p>
        {_heading(1, "Результаты проверки")}
        {_paragraph("Результат сохранён в рабочем проекте.")}
        {_heading(1, "Список использованных источников")}
        {_paragraph(f"[5] А. Пример. Синтетический источник. DOI {SOURCE_DOI}.")}
        <w:sectPr/>
      </w:body></w:document>"""
    styles = f"""<w:styles xmlns:w="{_W}">
      <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
        <w:name w:val="Normal"/></w:style>
      <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
        <w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
      <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
        <w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>
    </w:styles>"""
    numbering = f"""<w:numbering xmlns:w="{_W}">
      <w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/>
        <w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum>
      <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
    </w:numbering>"""
    footnotes = f"""<w:footnotes xmlns:w="{_W}">
      <w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>
      <w:footnote w:id="1">{_paragraph(NOTE_MARKER)}</w:footnote>
    </w:footnotes>"""
    members: dict[str, str | bytes] = {
        "[Content_Types].xml": f"""<Types xmlns="{_CT}">
          <Default Extension="rels"
            ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Default Extension="xml" ContentType="application/xml"/>
          <Default Extension="png" ContentType="image/png"/>
          <Default Extension="jpeg" ContentType="image/jpeg"/>
          <Override PartName="/word/document.xml" ContentType="{_OPENXML_MIME}.document.main+xml"/>
          <Override PartName="/word/styles.xml" ContentType="{_OPENXML_MIME}.styles+xml"/>
          <Override PartName="/word/numbering.xml" ContentType="{_OPENXML_MIME}.numbering+xml"/>
          <Override PartName="/word/footnotes.xml" ContentType="{_OPENXML_MIME}.footnotes+xml"/>
        </Types>""",
        "_rels/.rels": f"""<Relationships xmlns="{_RELS}">
          <Relationship Id="root" Type="{_R}/officeDocument" Target="word/document.xml"/>
        </Relationships>""",
        "word/_rels/document.xml.rels": f"""<Relationships xmlns="{_RELS}">
          <Relationship Id="styles" Type="{_R}/styles" Target="styles.xml"/>
          <Relationship Id="numbering" Type="{_R}/numbering" Target="numbering.xml"/>
          <Relationship Id="footnotes" Type="{_R}/footnotes" Target="footnotes.xml"/>
          <Relationship Id="rIdPng" Type="{_R}/image" Target="media/pixel.png"/>
          <Relationship Id="rIdJpeg" Type="{_R}/image" Target="media/photo.jpeg"/>
        </Relationships>""",
        "word/document.xml": document,
        "word/styles.xml": styles,
        "word/numbering.xml": numbering,
        "word/footnotes.xml": footnotes,
        "word/media/pixel.png": _PNG,
        "word/media/photo.jpeg": _JPEG,
    }
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for path, content in members.items():
            archive.writestr(ZipInfo(path), content, compress_type=ZIP_DEFLATED)
    return output.getvalue()
