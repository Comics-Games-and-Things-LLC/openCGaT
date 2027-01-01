from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Protocol, runtime_checkable

if TYPE_CHECKING:
    from intake.models import Distributor, PoInvoiceFile, PurchaseOrder


@runtime_checkable
class InvoicePdfReader(Protocol):
    """Interface implemented by distributor modules that read PDF invoices.

    Return the purchase order and a list of invoice rows that need attention.
    Runtime checks only verify the method is present; static type checkers can
    check the signature of annotated implementations.
    """

    def read_pdf_invoice(
        self, invoice_source: str | PoInvoiceFile
    ) -> tuple[PurchaseOrder, list[dict[str, Any]]]:
        ...


def get_pdf_reader(
    distributor: Distributor | None,
) -> Callable[[str | PoInvoiceFile], tuple[PurchaseOrder, list[dict[str, Any]]]] | None:
    if distributor is None:
        return None

    from intake.distributors import acd, games_workshop, hobbytyme, kingsley, southern_hobby

    readers: dict[str, InvoicePdfReader] = {
        "Southern Hobby": southern_hobby,
        "ACD": acd,
        "Hobbytyme": hobbytyme,
        "Kingsley": kingsley,
        "Games Workshop": games_workshop,
    }
    reader_module = readers.get(distributor.dist_name)
    return reader_module.read_pdf_invoice if reader_module else None