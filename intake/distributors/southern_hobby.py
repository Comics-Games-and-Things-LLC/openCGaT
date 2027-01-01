import datetime
import re
from decimal import Decimal, InvalidOperation

from intake.models import Distributor


def get_dist_object():
    return Distributor.objects.get(dist_name="Southern Hobby")


def extract_invoice_data(pdf_file):
    from io import BytesIO

    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTTextContainer
    from pypdf import PdfReader, PdfWriter

    if hasattr(pdf_file, "seek"):
        pdf_file.seek(0)
    reader = PdfReader(pdf_file)
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    normalized_pdf = BytesIO()
    writer.write(normalized_pdf)
    normalized_pdf.seek(0)

    pages = []
    for page in extract_pages(normalized_pdf):
        lines = []
        for element in page:
            if not isinstance(element, LTTextContainer):
                continue
            for text_line in element:
                text = text_line.get_text().strip()
                if text:
                    lines.append((text_line.x0, text_line.y0, text))
        pages.append(lines)
    return parse_invoice_layout(pages)


def parse_invoice_layout(pages):
    invoice_number = _southern_hobby_value_below(pages, "Invoice #", r"[A-Z0-9-]+")
    invoice_date_text = _southern_hobby_value_below(pages, "Invoice Date", r"\d{1,2}/\d{1,2}/\d{2,4}")
    invoice_date = None
    if invoice_date_text:
        for date_format in ("%m/%d/%y", "%m/%d/%Y"):
            try:
                invoice_date = datetime.datetime.strptime(invoice_date_text, date_format).date()
                break
            except ValueError:
                continue

    summary = {
        "invoice_number": invoice_number,
        "date": invoice_date,
        "subtotal": _southern_hobby_summary_amount(pages, "Total"),
        "total": _southern_hobby_summary_amount(pages, "Invoice Total"),
    }
    invoice_lines = []
    for page in pages:
        product_codes = sorted(
            (
                (x0, y0, match.group(1), match.group(2))
                for x0, y0, text in page
                if x0 < 100
                for match in [re.fullmatch(r"\s*(\d+)\s+([A-Z0-9][A-Z0-9/-]*)\s*", text.strip())]
                if match
            ),
            key=lambda line: -line[1],
        )
        for _, code_y, line_number, code in product_codes:
            row = [line for line in page if abs(line[1] - code_y) <= 2.5]
            descriptions = sorted(
                (
                    (y0, text.strip())
                    for x0, y0, text in page
                    if 25 <= x0 < 280 and 7 <= code_y - y0 <= 20
                ),
                key=lambda line: abs((code_y - line[0]) - 13),
            )
            description = descriptions[0][1] if descriptions else None
            invoice_lines.append({
                "line_number": int(line_number),
                "distributor_code": code,
                "name": description,
                "ordered_quantity": _southern_hobby_row_integer(row, 280, 325),
                "quantity": _southern_hobby_row_integer(row, 330, 375),
                "unit_of_measure": _southern_hobby_row_text(row, 375, 420),
                "cost": _southern_hobby_row_amount(row, 420, 480),
                "msrp": _southern_hobby_row_amount(row, 480, 545),
                "subtotal": _southern_hobby_row_amount(row, 545, float("inf")),
            })

    if not invoice_lines:
        raise ValueError("No invoice rows found in Southern Hobby PDF")
    return summary, invoice_lines


def _southern_hobby_value_below(pages, label, value_pattern):
    for page in pages:
        for label_x, label_y, text in page:
            if not re.fullmatch(label, text.strip(), re.IGNORECASE):
                continue
            values = sorted(
                (
                    (label_y - y0, value.strip())
                    for x0, y0, value in page
                    if 0 < label_y - y0 <= 24
                    and abs(x0 - label_x) <= 90
                    and re.fullmatch(value_pattern, value.strip(), re.IGNORECASE)
                ),
                key=lambda line: line[0],
            )
            if values:
                return values[0][1]
    return None


def _southern_hobby_summary_amount(pages, label):
    for page in pages:
        for label_x, label_y, text in page:
            if not re.fullmatch(label, text.strip(), re.IGNORECASE):
                continue
            for x0, y0, amount_text in page:
                if x0 > label_x and abs(y0 - label_y) <= 2.5:
                    amount = _southern_hobby_decimal(amount_text)
                    if amount is not None:
                        return amount
    return None


def _southern_hobby_row_text(row, min_x, max_x):
    return next(
        (text.strip() for x0, _, text in row if min_x <= x0 < max_x and text.strip()),
        None,
    )


def _southern_hobby_row_integer(row, min_x, max_x):
    value = _southern_hobby_row_text(row, min_x, max_x)
    if value is None or not re.fullmatch(r"\d+", value):
        return None
    return int(value)


def _southern_hobby_row_amount(row, min_x, max_x):
    for x0, _, text in row:
        if min_x <= x0 < max_x:
            amount = _southern_hobby_decimal(text)
            if amount is not None:
                return amount
    return None


def _southern_hobby_decimal(value):
    cleaned = str(value).strip().replace(",", "").replace("$", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def read_pdf_invoice(invoice_source):
    from intake.models import POLine, PoInvoiceFile, PurchaseOrder
    from intake.distributors.invoice_line_utils import (
        get_invoice_source_key,
        money_or_none,
        save_invoice_line,
    )

    source_key = get_invoice_source_key(invoice_source)
    if isinstance(invoice_source, PoInvoiceFile):
        pdf_file = invoice_source.file
        po = invoice_source.po
    else:
        pdf_file = invoice_source
        po = None

    summary, lines = extract_invoice_data(pdf_file)
    if po is None:
        if not summary["invoice_number"]:
            raise ValueError("Could not find a Southern Hobby invoice number to match to a purchase order")
        po = PurchaseOrder.objects.filter(
            po_number=summary["invoice_number"],
            distributor=get_dist_object(),
        ).first()
        if po is None:
            raise ValueError(f"Could not find a Southern Hobby purchase order for invoice {summary['invoice_number']}")

    currency = po.distributor.currency
    if summary["date"] and po.date is None:
        po.date = summary["date"]
    if summary["subtotal"] is not None and po.subtotal is None:
        po.subtotal = money_or_none(summary["subtotal"], currency)
    if summary["total"] is not None and po.amount_charged is None:
        po.amount_charged = money_or_none(summary["total"], "USD")
    po.save()

    lines_that_could_not_be_processed = []
    for source_line_number, line in enumerate(lines, start=1):
        cost = money_or_none(line["cost"], currency)
        msrp = money_or_none(line["msrp"], currency)
        subtotal = money_or_none(line["subtotal"], currency)
        invoice_line = save_invoice_line(
            po,
            source_key,
            source_line_number,
            name=line["name"],
            barcode=None,
            distributor_code=line["distributor_code"],
            quantity=line["quantity"],
            msrp=msrp,
            cost_per_item=cost,
            subtotal=subtotal,
        )

        issue = None
        if line["quantity"] is None:
            issue = "Could not parse shipped quantity"

        po_line = None
        if line["distributor_code"] and not issue:
            code_matches = list(
                POLine.objects.filter(po=po, distributor_code=line["distributor_code"])[:2]
            )
            if len(code_matches) == 1:
                po_line = code_matches[0]
            elif len(code_matches) > 1:
                issue = "Ambiguous purchase order line for distributor code"
            else:
                issue = "Could not find a purchase order line for distributor code"
        elif not issue:
            issue = "Could not parse distributor code"

        if issue:
            issue_line = line.copy()
            issue_line["Processing Note"] = issue
            lines_that_could_not_be_processed.append(issue_line)
        if po_line is None:
            continue

        if line["ordered_quantity"] is not None and not po_line.expected_quantity:
            po_line.expected_quantity = line["ordered_quantity"]
        if cost is not None and not po_line.cost_per_item:
            po_line.cost_per_item = cost
        if msrp is not None and not po_line.msrp_on_line:
            po_line.msrp_on_line = msrp
        if not po_line.line_number:
            po_line.line_number = line.get("line_number") or source_line_number
        po_line.save()
        invoice_line.purchase_order_lines.add(po_line)

    return po, lines_that_could_not_be_processed