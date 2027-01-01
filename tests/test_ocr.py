import pymupdf
import pytest
from monopoly.pdf import MissingOCRError, PdfDocument

from webapp.parsing import add_ocr_layer, parse_document

pytest.importorskip("ocrmypdf")

ROWS = [
    ("08 Dec", "07 Dec", "TOAST BOX SINGAPORE SG", "12.40"),
    ("11 Dec", "10 Dec", "FAIRPRICE FINEST SINGAPORE SG", "1,284.95"),
    ("21 Dec", "20 Dec", "NETFLIX.COM SINGAPORE SG", "19.98"),
]


def create_hsbc_scan(producer: str) -> bytes:
    """Create a made-up HSBC statement that only has an image, like the ones from its website."""
    statement = pymupdf.open()
    page = statement.new_page()
    page.insert_text((30, 60), "HSBC VISA PLATINUM", fontsize=9)
    page.insert_text((30, 80), "Statement From 06 DEC 2025 to 05 JAN 2026", fontsize=9)
    for y, row in enumerate([("DATE", "DATE", "DESCRIPTION", "AMOUNT"), *ROWS]):
        for x, text in zip((30, 75, 120, 320), row, strict=True):
            page.insert_text((x, 120 + y * 18), text, fontsize=9)

    scan = pymupdf.open()
    scan_page = scan.new_page()
    scan_page.insert_image(scan_page.rect, pixmap=page.get_pixmap(dpi=300))
    scan.set_metadata({"producer": producer})
    return scan.tobytes()


@pytest.mark.parametrize("version", ["20.4", "24.4 "])
def test_scanned_statement(version):
    scan = create_hsbc_scan(f"OpenText Output Transformation Engine - {version}")
    with pytest.raises(MissingOCRError):
        parse_document(PdfDocument(file_bytes=scan))

    file = parse_document(add_ocr_layer(PdfDocument(file_bytes=scan)))
    assert file.metadata.bank_name == "Hsbc"
    assert [(tx.date, tx.description, tx.amount) for tx in file.transactions] == [
        ("2025-12-07", "TOAST BOX SINGAPORE SG", -12.40),
        ("2025-12-10", "FAIRPRICE FINEST SINGAPORE SG", -1284.95),
        ("2025-12-20", "NETFLIX.COM SINGAPORE SG", -19.98),
    ]
