from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

from django.test import TestCase

from intake.distributors import acd, games_workshop, hobbytyme, kingsley, southern_hobby
from intake.distributors.invoice_readers import get_pdf_reader
from intake.models import Distributor, PoInvoiceFile, PurchaseOrder
from partner.models import Partner


READER_MODULES = {
    "Southern Hobby": southern_hobby,
    "ACD": acd,
    "Hobbytyme": hobbytyme,
    "Kingsley": kingsley,
    "Games Workshop": games_workshop,
}


class InvoiceReaderRegistryTests(TestCase):
    def setUp(self):
        self.partner = Partner.objects.create(name="Invoice Reader Partner", slug="invoice-reader-partner")

    def test_registry_returns_each_distributor_reader(self):
        for distributor_name, reader_module in READER_MODULES.items():
            with self.subTest(distributor=distributor_name):
                distributor = Distributor(dist_name=distributor_name)
                self.assertIs(get_pdf_reader(distributor), reader_module.read_pdf_invoice)

    def test_registry_returns_none_for_unsupported_distributor(self):
        self.assertIsNone(get_pdf_reader(Distributor(dist_name="Unsupported Distributor")))

    def test_po_invoice_file_dispatches_each_supported_reader(self):
        for distributor_name, reader_module in READER_MODULES.items():
            with self.subTest(distributor=distributor_name):
                distributor = Distributor.objects.create(dist_name=distributor_name, currency="USD")
                po = PurchaseOrder.objects.create(
                    partner=self.partner,
                    distributor=distributor,
                    po_number=f"PO-{distributor_name.replace(' ', '-')}",
                )
                invoice_file = PoInvoiceFile.objects.create(
                    distributor=distributor,
                    po=po,
                    filename="invoice.pdf",
                )

                with patch.object(reader_module, "read_pdf_invoice", return_value=(po, [])) as reader:
                    invoice_file.process()

                reader.assert_called_once_with(invoice_file)
                invoice_file.refresh_from_db()
                self.assertTrue(invoice_file.processed)
                self.assertFalse(invoice_file.processing)

    def test_po_invoice_file_clears_processing_when_reader_fails(self):
        distributor = Distributor.objects.create(dist_name="ACD", currency="USD")
        invoice_file = PoInvoiceFile.objects.create(distributor=distributor, filename="invoice.pdf")

        with patch.object(acd, "read_pdf_invoice", side_effect=ValueError("invalid invoice")):
            with self.assertRaisesRegex(ValueError, "invalid invoice"):
                invoice_file.process()

        invoice_file.refresh_from_db()
        self.assertFalse(invoice_file.processing)
        self.assertFalse(invoice_file.processed)

    def test_management_command_dispatches_each_supported_reader(self):
        from intake.management.commands import ReadInvoiceFromPDF

        for distributor_name, reader_module in READER_MODULES.items():
            with self.subTest(distributor=distributor_name):
                distributor = Distributor(dist_name=distributor_name)
                dists = MagicMock()
                dists.count.return_value = 1
                dists.first.return_value = distributor
                with patch.object(ReadInvoiceFromPDF.Distributor.objects, "filter", return_value=dists), \
                        patch.object(ReadInvoiceFromPDF.os.path, "exists", return_value=True), \
                        patch.object(reader_module, "read_pdf_invoice", return_value=(None, [])) as reader:
                    with redirect_stdout(StringIO()):
                        ReadInvoiceFromPDF.Command().handle(distributor=distributor_name, invoice_file="invoice.pdf")

                reader.assert_called_once_with("invoice.pdf")

    def test_management_command_reports_unsupported_distributor(self):
        from intake.management.commands import ReadInvoiceFromPDF

        distributor = Distributor(dist_name="Unsupported Distributor")
        dists = MagicMock()
        dists.count.return_value = 1
        dists.first.return_value = distributor
        with patch.object(ReadInvoiceFromPDF.Distributor.objects, "filter", return_value=dists), \
                patch.object(ReadInvoiceFromPDF.os.path, "exists", return_value=True):
            output = StringIO()
            with redirect_stdout(output):
                ReadInvoiceFromPDF.Command().handle(distributor="Unsupported Distributor", invoice_file="invoice.pdf")

        self.assertIn("Not a supported distributor", output.getvalue())