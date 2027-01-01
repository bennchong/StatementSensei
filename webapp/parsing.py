"""
Statement parsing without any user interface.

Nothing here may import streamlit, so that scripts can reuse it.
"""

from monopoly.banks import BankDetector, banks
from monopoly.banks.hsbc import Hsbc
from monopoly.generic import GenericBank
from monopoly.identifiers import MetadataIdentifier
from monopoly.pdf import PdfDocument, PdfParser
from monopoly.pipeline import Pipeline
from monopoly.statements import BaseStatement, CreditStatement
from monopoly.statements.base import SafetyCheckError
from pydantic import SecretStr

from webapp.models import ProcessedFile, SafetyCheck, TransactionMetadata

# monopoly only knows about version 20.4, which HSBC used for statements from its website and app until it upgraded.
# The version is included since other banks could use the same software
HSBC_IDENTIFIER = [MetadataIdentifier(format="PDF 1.7", producer="OpenText Output Transformation Engine - 24.4")]
if HSBC_IDENTIFIER not in Hsbc.identifiers:
    Hsbc.identifiers.append(HSBC_IDENTIFIER)
    Hsbc.pdf_config.ocr_identifiers.append(HSBC_IDENTIFIER)


def build_pipeline(document: PdfDocument, password: str | None = None) -> tuple[Pipeline, PdfParser]:
    analyzer = BankDetector(document)
    bank = analyzer.detect_bank(banks) or GenericBank
    parser = PdfParser(bank, document)
    pipeline = Pipeline(parser, passwords=[SecretStr(password)])
    return pipeline, parser


def add_ocr_layer(document: PdfDocument) -> PdfDocument:
    analyzer = BankDetector(document)
    bank = analyzer.detect_bank(banks) or GenericBank
    # certain PDFs have strange formats that can break the OCR,
    # so they need to be cropped before further processing
    if cropbox := bank.pdf_config.page_bbox:
        for page in document:
            page.set_cropbox(cropbox)

    return PdfParser.apply_ocr(document)


def parse_document(document: PdfDocument, password: str | None = None) -> ProcessedFile:
    """
    Extract the transactions from an unlocked statement.

    Raises `MissingOCRError` if the PDF has no text, in which case the caller
    can retry with the result of `add_ocr_layer`.
    """
    file_name = document.name
    pipeline, parser = build_pipeline(document, password)

    # skip the pipeline's own safety check, since a failure should be reported
    # alongside the transactions, rather than prevent them from being returned
    statement = pipeline.extract(safety_check=False)
    metadata = TransactionMetadata(
        bank_name=parser.bank.__name__,
        file_name=file_name,
        statement_type=str(statement.statement_type),
        safety_check=run_safety_check(statement),
    )
    return ProcessedFile(
        transactions=pipeline.transform(statement),
        metadata=metadata,
        previous_balance_count=count_previous_balances(statement),
    )


def run_safety_check(statement: BaseStatement) -> SafetyCheck:
    if not statement.config.safety_check:
        return SafetyCheck.UNSUPPORTED
    try:
        statement.perform_safety_check()
    except SafetyCheckError:
        return SafetyCheck.FAILED
    return SafetyCheck.PASSED


def count_previous_balances(statement: BaseStatement) -> int:
    if isinstance(statement, CreditStatement):
        return len(statement.get_prev_month_balances())
    return 0
