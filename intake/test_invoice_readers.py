from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, mock_open, patch

from django.test import SimpleTestCase, TestCase

from intake.distributors import acd, games_workshop, hobbytyme, kingsley, southern_hobby
from intake.distributors.invoice_readers import InvoicePdfReader, get_pdf_reader
from intake.models import Distributor, PoInvoiceFile, PurchaseOrder
from partner.models import Partner


READER_MODULES = {
    "Southern Hobby": southern_hobby,
    "ACD": acd,
    "Hobbytyme": hobbytyme,
    "Kingsley": kingsley,
    "Games Workshop": games_workshop,
}


class InvoiceReaderInterfaceTests(SimpleTestCase):
    def test_distributor_modules_satisfy_reader_interface(self):
        for distributor_name, reader_module in READER_MODULES.items():
            with self.subTest(distributor=distributor_name):
                self.assertIsInstance(reader_module, InvoicePdfReader)

    def test_object_without_reader_does_not_satisfy_interface(self):
        self.assertNotIsInstance(object(), InvoicePdfReader)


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
        self.assertIsNone(get_pdf_reader(None))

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

    def test_po_invoice_file_clears_processing_for_unsupported_distributor(self):
        distributor = Distributor.objects.create(dist_name="Unsupported Distributor", currency="USD")
        invoice_file = PoInvoiceFile.objects.create(distributor=distributor, filename="invoice.pdf")

        invoice_file.process()

        invoice_file.refresh_from_db()
        self.assertFalse(invoice_file.processing)
        self.assertFalse(invoice_file.processed)
        self.assertIsNone(invoice_file.po)

    def test_po_invoice_file_preserves_existing_po_and_reports_issues(self):
        distributor = Distributor.objects.create(dist_name="ACD", currency="USD")
        existing_po = PurchaseOrder.objects.create(partner=self.partner, distributor=distributor, po_number="EXISTING")
        returned_po = PurchaseOrder.objects.create(partner=self.partner, distributor=distributor, po_number="RETURNED")
        invoice_file = PoInvoiceFile.objects.create(distributor=distributor, po=existing_po, filename="invoice.pdf")
        issues = [{"Item": "Example", "Processing Note": "Not found"}]
        report_path = 'reports/lines_that_could_not_be_processed.csv'

        with patch.object(acd, "read_pdf_invoice", return_value=(returned_po, issues)), \
                patch("intake.models.os.makedirs"), \
                patch("builtins.open", mock_open()) as report_file, \
                patch("openCGaT.management_util.email_report") as email_report:
            invoice_file.process()

        invoice_file.refresh_from_db()
        self.assertEqual(invoice_file.po, existing_po)
        self.assertTrue(invoice_file.processed)
        self.assertFalse(invoice_file.processing)
        report_file.assert_called_once_with(report_path, 'w', newline='')
        email_report.assert_called_once_with(
            f"{existing_po}: 1 lines that could not be processed or have issues", [report_path]
        )

    def test_po_invoice_file_saves_reader_po_when_not_already_set(self):
        distributor = Distributor.objects.create(dist_name="ACD", currency="USD")
        po = PurchaseOrder.objects.create(partner=self.partner, distributor=distributor, po_number="READER-PO")
        invoice_file = PoInvoiceFile.objects.create(distributor=distributor, filename="invoice.pdf")

        with patch.object(acd, "read_pdf_invoice", return_value=(po, [])):
            invoice_file.process()

        invoice_file.refresh_from_db()
        self.assertEqual(invoice_file.po, po)
        self.assertTrue(invoice_file.processed)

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

    def test_management_command_reports_reader_issues(self):
        from intake.management.commands import ReadInvoiceFromPDF

        distributor = Distributor(dist_name="ACD")
        dists = MagicMock()
        dists.count.return_value = 1
        dists.first.return_value = distributor
        issues = [{"Item": "Example", "Processing Note": "Not found"}]
        report_path = 'reports/lines_that_could_not_be_processed.csv'
        with patch.object(ReadInvoiceFromPDF.Distributor.objects, "filter", return_value=dists), \
                patch.object(ReadInvoiceFromPDF.os.path, "exists", return_value=True), \
                patch.object(acd, "read_pdf_invoice", return_value=("PO-1", issues)), \
                patch("builtins.open", mock_open()) as report_file, \
                patch.object(ReadInvoiceFromPDF, "email_report") as email_report:
            with redirect_stdout(StringIO()):
                ReadInvoiceFromPDF.Command().handle(distributor="ACD", invoice_file="invoice.pdf")

        report_file.assert_called_once_with(report_path, 'w', newline='')
        email_report.assert_called_once_with(
            "PO-1: 1 lines that could not be processed or have issues", [report_path]
        )