import io
import shutil
import subprocess
import zipfile

import pymupdf
import pytest
from docx import Document as new_docx
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import parse_xml
from PIL import Image

from app.core.errors import ExtractionError
from app.models.segment import SegmentKind
from app.services.extraction.doc_loader import LegacyDocLoader
from app.services.extraction.docx_loader import DocxLoader
from app.services.extraction.html_loader import HtmlLoader
from app.services.extraction.image_loader import ImageLoader
from app.services.extraction.markdown_loader import MarkdownLoader
from app.services.extraction.pdf_loader import PdfLoader
from app.services.extraction.text_loader import TextLoader

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'


def _docx_bytes(doc) -> bytes:
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _sample_docx() -> bytes:
    doc = new_docx()
    doc.add_heading("Contrat de travail", level=1)
    doc.add_paragraph("Le présent contrat est conclu entre les parties.")
    doc.add_heading("Article 3", level=2)
    p = doc.add_paragraph("Le préavis est de ")
    p._p.append(parse_xml(f'<w:ins {W} w:id="1" w:author="x"><w:r><w:t>trente</w:t></w:r></w:ins>'))
    p._p.append(
        parse_xml(
            f'<w:del {W} w:id="2" w:author="x"><w:r><w:delText>quinze</w:delText></w:r></w:del>'
        )
    )
    p._p.append(parse_xml(f'<w:r {W}><w:t xml:space="preserve"> jours.</w:t></w:r>'))
    # Zone de texte : Word écrit la version moderne ET une copie VML de secours.
    box = doc.add_paragraph()
    box._p.append(
        parse_xml(
            f"<mc:AlternateContent {MC} {W}>"
            '<mc:Choice Requires="wps"><w:r><w:t>Encadré important</w:t></w:r></mc:Choice>'
            "<mc:Fallback><w:r><w:t>Encadré important</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent>"
        )
    )
    # Style français ("Titre 2"), comme dans un document LibreOffice localisé.
    doc.styles.add_style("Titre 2", WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph("Rémunération", style="Titre 2")
    table = doc.add_table(rows=3, cols=3)
    for i, h in enumerate(["Poste", "Salaire", "Prime"]):
        table.cell(0, i).text = h
    table.cell(1, 0).text, table.cell(1, 1).text, table.cell(1, 2).text = (
        "Analyste",
        "3000 €",
        "10 %",
    )
    merged = table.cell(2, 0).merge(table.cell(2, 2))
    merged.text = "Hors grille"
    return _docx_bytes(doc)


async def test_docx_sections_tables_tracked_changes() -> None:
    segments = await DocxLoader().load(_sample_docx(), "contrat.docx")
    by_section = {(s.locator.section, s.kind): s.text for s in segments}

    article = by_section[("Contrat de travail > Article 3", SegmentKind.TEXT)]
    assert "Le préavis est de trente jours." in article  # insertion gardée
    assert "quinze" not in article  # suppression ignorée
    assert article.count("Encadré important") == 1  # pas de doublon VML

    table = by_section[("Contrat de travail > Rémunération", SegmentKind.TABLE)]
    assert "Poste : Analyste | Salaire : 3000 € | Prime : 10 %" in table
    assert table.count("Hors grille") == 1  # cellule fusionnée lue une fois


async def test_docx_without_headings_is_grouped_by_paragraphs() -> None:
    doc = new_docx()
    for i in range(40):
        doc.add_paragraph(f"Paragraphe {i} " + "texte " * 20)
    segments = await DocxLoader().load(_docx_bytes(doc), "notes.docx")
    assert len(segments) > 1
    assert segments[0].locator.section.startswith("§ 1-")


async def test_docx_rejects_other_office_files_and_zip_bombs() -> None:
    xlsx = io.BytesIO()
    with zipfile.ZipFile(xlsx, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(ExtractionError, match="pas un document Word"):
        await DocxLoader().load(xlsx.getvalue(), "faux.docx")

    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w/>")
        z.writestr("word/big.bin", b"\x00" * (310 * 1024 * 1024))
    assert len(bomb.getvalue()) < 2 * 1024 * 1024
    with pytest.raises(ExtractionError, match="décompressé"):
        await DocxLoader().load(bomb.getvalue(), "bombe.docx")


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice absent")
async def test_legacy_doc_via_libreoffice(tmp_path) -> None:
    (tmp_path / "in.docx").write_bytes(_sample_docx())
    subprocess.run(
        [
            "soffice",
            f"-env:UserInstallation=file://{tmp_path / 'p'}",
            "--headless",
            "--convert-to",
            "doc",
            "--outdir",
            str(tmp_path),
            str(tmp_path / "in.docx"),
        ],
        check=True,
        capture_output=True,
        timeout=180,
    )
    content = (tmp_path / "in.doc").read_bytes()
    assert content.startswith(b"\xd0\xcf\x11\xe0")
    segments = await LegacyDocLoader(DocxLoader()).load(content, "ancien.doc")
    text = "\n".join(s.text for s in segments)
    assert "trente jours" in text and "Analyste" in text


async def test_markdown_sections_ignore_code_fences() -> None:
    md = b"# Install\n\nIntro\n\n## Linux\n\n```bash\n# pas un titre\napt install x\n```\n"
    segments = await MarkdownLoader().load(md, "a.md")
    assert [s.locator.section for s in segments] == ["Install", "Install > Linux"]
    assert "# pas un titre" in segments[1].text


async def test_text_loader_line_ranges() -> None:
    segments = await TextLoader().load(b"un\ndeux\n\ntrois\n", "a.txt")
    assert segments[0].locator.section == "lignes 1-4"


async def test_html_div_only_page_falls_back_to_visible_text() -> None:
    html = (
        b"<html><head><title>T</title><script>x=1</script></head>"
        b"<body><div><span>Contenu dans des div</span></div></body></html>"
    )
    segments = await HtmlLoader().load(html, "a.html")
    assert segments and "Contenu dans des div" in segments[0].text
    assert "x=1" not in segments[0].text


async def test_pdf_pages_and_ocr_fallback() -> None:
    class Ocr:
        def extract_text(self, image: bytes) -> str:
            return "texte reconnu"

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Bonjour, ceci est la page une du rapport.")
    doc.new_page()  # page "scannée" (vide)
    segments = await PdfLoader(Ocr()).load(doc.tobytes(), "r.pdf")
    assert [(s.locator.page, s.kind) for s in segments] == [
        (1, SegmentKind.TEXT),
        (2, SegmentKind.OCR),
    ]


async def test_image_size_is_checked_before_decoding() -> None:
    class Ocr:
        def extract_text(self, image: bytes) -> str:
            return ""

    # 8000 x 8000 = 64 Mpx : au-dessus de la limite (50), mais SOUS le seuil où Pillow
    # lève lui-même une erreur (2 x MAX_IMAGE_PIXELS) : c'est le trou corrigé.
    out = io.BytesIO()
    Image.new("1", (8000, 8000)).save(out, format="PNG")
    with pytest.raises(ExtractionError):
        await ImageLoader(Ocr()).load(out.getvalue(), "big.png")
