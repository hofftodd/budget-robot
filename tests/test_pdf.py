import io

import pytest
from pypdf import PdfReader, PdfWriter

from budget_robot.parsers import ParseError, kind_of
from budget_robot.parsers.pdf import extract_pages


def test_kind():
    assert kind_of("Bill.PDF") == "pdf"
    assert kind_of("scan", "application/pdf") == "pdf"


def test_text_by_page(make_pdf):
    pages = extract_pages(make_pdf([["Example Water District", "Amount due   42.10"], ["Page two text here, enough"]]))
    assert len(pages) == 2
    assert "Amount due" in pages[0] and "42.10" in pages[0]
    assert pages[1].startswith("Page two")


def test_scanned_pages_go_through_ocr(make_pdf):
    scanned = make_pdf([[], ["A page that already has its text"]])
    seen = []

    def ocr(data):
        seen.append(data)
        return make_pdf([["Text found by OCR on the scanned page"], ["A page that already has its text"]])

    pages = extract_pages(scanned, ocr)
    assert seen == [scanned]
    assert pages[0] == "Text found by OCR on the scanned page"


def test_no_text_at_all(make_pdf):
    with pytest.raises(ParseError, match="No text"):
        extract_pages(make_pdf([[]]), ocr=lambda data: None)


def test_not_a_pdf():
    with pytest.raises(ParseError, match="Not a PDF"):
        extract_pages(b"hello")
    with pytest.raises(ParseError, match="Can't read"):
        extract_pages(b"%PDF-1.4\nnot really")


def test_password_protected(make_pdf):
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf([["Example Bank statement text"]]))))
    writer.encrypt("not-the-real-one", algorithm="AES-256")
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(ParseError, match="password"):
        extract_pages(buf.getvalue())


def test_empty_user_password_opens(make_pdf):
    """Many banks encrypt PDFs with no password needed to open them."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf([["Example Bank statement text"]]))))
    writer.encrypt("", owner_password="owner", algorithm="AES-128")
    buf = io.BytesIO()
    writer.write(buf)
    assert extract_pages(buf.getvalue())[0] == "Example Bank statement text"
