import hashlib
import os
from decimal import Decimal, InvalidOperation

from djmoney.money import Money


def get_invoice_source_key(invoice_source):
    from intake.models import PoInvoiceFile

    if isinstance(invoice_source, PoInvoiceFile):
        source = f"uploaded-invoice:{invoice_source.pk}"
    else:
        path = os.fspath(invoice_source.name if hasattr(invoice_source, "name") else invoice_source)
        source = f"invoice-path:{os.path.abspath(path)}"
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def decimal_or_none(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    cleaned = str(value).strip().replace(",", "").replace("$", "").replace("£", "")
    if not cleaned or cleaned in {"-", "*"}:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def money_or_none(value, currency):
    amount = decimal_or_none(value)
    if amount is None:
        return None
    return Money(amount, currency)


def save_invoice_line(po, source_key, source_line_number, **values):
    from intake.models import InvoiceLine

    invoice_line, _ = InvoiceLine.objects.get_or_create(
        po=po,
        source_key=source_key,
        source_line_number=source_line_number,
        defaults=values,
    )
    return invoice_line