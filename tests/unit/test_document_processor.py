import pytest
import requests

from questions.document_processor import convert_documents_async, convert_to_markdown

pytestmark = [pytest.mark.integration, pytest.mark.internet]

DOCX_URL = "https://calibre-ebook.com/downloads/demos/demo.docx"
PPTX_URL = "https://filesamples.com/samples/document/pptx/sample3.pptx"
PDF_URL = "https://github.com/mozilla/pdf.js/raw/master/web/compressed.tracemonkey-pldi-09.pdf"


def download(url, path):
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    with open(path, "wb") as f:
        f.write(resp.content)


@pytest.fixture(scope="session")
def docx_file(tmp_path_factory):
    from docx import Document

    path = tmp_path_factory.mktemp("docs") / "sample.docx"
    doc = Document()
    doc.add_paragraph("Hello World")
    doc.save(path)
    return path


@pytest.fixture(scope="session")
def pptx_file(tmp_path_factory):
    from pptx import Presentation

    path = tmp_path_factory.mktemp("docs") / "sample.pptx"
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0])
    prs.save(path)
    return path


@pytest.fixture(scope="session")
def pdf_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("docs") / "sample.pdf"
    stream = b"BT /F1 24 Tf 72 700 Td (Hello World) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    path.write_bytes(out)
    return path


def test_docx_local(docx_file):
    md = convert_to_markdown(str(docx_file))
    assert md.strip()


def test_pptx_local(pptx_file):
    md = convert_to_markdown(str(pptx_file))
    assert md.strip()


def test_pdf_local(pdf_file):
    md = convert_to_markdown(str(pdf_file))
    assert "Hello World" in md


@pytest.mark.asyncio
async def test_convert_documents_async(docx_file, pptx_file):
    results = await convert_documents_async([str(docx_file), str(pptx_file)])
    assert len(results) == 2
    for text in results.values():
        assert text.strip()
