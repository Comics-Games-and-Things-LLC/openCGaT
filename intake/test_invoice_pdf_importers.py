import sys
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pandas as pd
from django.test import TestCase
from djmoney.money import Money

from intake.distributors import acd, games_workshop, hobbytyme, kingsley
from intake.distributors.invoice_line_utils import get_invoice_source_key
from intake.models import Distributor, InvoiceLine, POLine, PoInvoiceFile, PurchaseOrder
from partner.models import Partner
from shop.models import Product


class InvoicePdfImporterTests(TestCase):
    def setUp(self):
        self.partner = Partner.objects.create(name="Invoice Import Partner", slug="invoice-import-partner")

    def create_po(self, distributor_name, currency="USD"):
        distributor = Distributor.objects.create(dist_name=distributor_name, currency=currency)
        return PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=distributor,
            po_number=f"PO-{distributor_name.replace(' ', '-')}",
        )

    def test_invoice_source_key_is_stable_for_the_same_path(self):
        self.assertEqual(
            get_invoice_source_key("invoices/vendor-invoice.pdf"),
            get_invoice_source_key("invoices/vendor-invoice.pdf"),
        )
        self.assertNotEqual(
            get_invoice_source_key("invoices/vendor-invoice.pdf"),
            get_invoice_source_key("invoices/another-invoice.pdf"),
        )

    def run_reader(self, reader, po, rows, source_key, **patches):
        table_reader = MagicMock(read_pdf=MagicMock(return_value=[MagicMock(df=pd.DataFrame(rows))]))
        with patch.dict(sys.modules, {"pypdf_table_extraction": table_reader}):
            if not patches:
                return reader.get_invoice_lines("unused.pdf", po, source_key=source_key)
            with patch.multiple(reader, **patches):
                return reader.get_invoice_lines("unused.pdf", po, source_key=source_key)

    def test_games_workshop_persists_matched_and_unmatched_rows_and_is_idempotent(self):
        po = self.create_po("Games Workshop")
        product = Product.objects.create(
            name="Games Workshop Product",
            barcode="5012345678901",
            publisher_short_sku="GW-001",
        )
        po_line = POLine.objects.create(po=po, name=product.name, barcode=product.barcode)
        rows = [
            ["Item #", "Description", "Short", "MSRP", "Unit", "Ship"],
            ["1", "Games Workshop Product", "GW-001", "25.00", "12.50", "2"],
            ["2", "Unknown Product", "GW-UNKNOWN", "10.00", "5.00", "1"],
        ]

        errors = self.run_reader(games_workshop, po, rows, "gw-source")
        invoice_lines = list(InvoiceLine.objects.filter(po=po).order_by("source_line_number"))

        self.assertEqual(len(invoice_lines), 2)
        self.assertEqual(invoice_lines[0].barcode, product.barcode)
        self.assertEqual(invoice_lines[0].quantity, 2)
        self.assertEqual(invoice_lines[0].msrp, Money(Decimal("25.00"), "USD"))
        self.assertEqual(invoice_lines[0].cost_per_item, Money(Decimal("12.5000"), "USD"))
        self.assertEqual(invoice_lines[0].subtotal, Money(Decimal("25.00"), "USD"))
        self.assertIn(po_line, invoice_lines[0].purchase_order_lines.all())
        self.assertIsNone(invoice_lines[1].barcode)
        self.assertTrue(errors)

        invoice_lines[0].name = "Manually preserved invoice detail"
        invoice_lines[0].save()
        self.run_reader(games_workshop, po, rows, "gw-source")

        self.assertEqual(InvoiceLine.objects.filter(po=po).count(), 2)
        invoice_lines[0].refresh_from_db()
        self.assertEqual(invoice_lines[0].name, "Manually preserved invoice detail")
        self.assertIn(po_line, invoice_lines[0].purchase_order_lines.all())

    def test_hobbytyme_persists_unmatched_rows_and_uses_distributor_currency(self):
        po = self.create_po("Hobbytyme")
        product = Product.objects.create(name="Hobbytyme Product", barcode="4901234567890")
        po_line = POLine.objects.create(po=po, name=product.name, barcode=product.barcode)
        rows = [
            ["LINE|QTY / UM|MFG / ITEM NO. and DESCRIPTION|RETAIL PRICE|FIRST COST|FINAL COST|EXT BEFORE DISCOUNT|Other Discount|Processing Note"],
            ["1", "2 EA", "TAM/87038 Hobbytyme Product", "10.00", "6.00", "5.00", "20.00", "", ""],
            ["2", "1 EA", "TAM/99999 Unknown Product", "8.00", "5.00", "4.00", "8.00", "", ""],
        ]
        barcode_lookup = lambda mfc_code, sku: product.barcode if sku == "87038" else None

        errors = self.run_reader(hobbytyme, po, rows, "hobby-source", find_barcode_from_sku=barcode_lookup)
        invoice_lines = list(InvoiceLine.objects.filter(po=po).order_by("source_line_number"))

        self.assertEqual(len(invoice_lines), 2)
        self.assertEqual(invoice_lines[0].distributor_code, "TAM/87038")
        self.assertEqual(invoice_lines[0].barcode, product.barcode)
        self.assertEqual(invoice_lines[0].quantity, 2)
        self.assertEqual(invoice_lines[0].msrp, Money(Decimal("10.00"), "USD"))
        self.assertEqual(invoice_lines[0].cost_per_item, Money(Decimal("5.0000"), "USD"))
        self.assertEqual(invoice_lines[0].subtotal, Money(Decimal("10.00"), "USD"))
        self.assertIn(po_line, invoice_lines[0].purchase_order_lines.all())
        self.assertEqual(invoice_lines[1].name, "Unknown Product")
        self.assertTrue(errors)

        self.run_reader(hobbytyme, po, rows, "hobby-source", find_barcode_from_sku=barcode_lookup)
        self.assertEqual(InvoiceLine.objects.filter(po=po).count(), 2)

    def test_hobbytyme_keeps_descriptive_data_for_unresolved_box_quantity(self):
        po = self.create_po("Hobbytyme")
        rows = [
            ["LINE|QTY / UM|MFG / ITEM NO. and DESCRIPTION|RETAIL PRICE|FIRST COST|FINAL COST|EXT BEFORE DISCOUNT|Other Discount|Processing Note"],
            ["1", "1 BX", "BAD/0001 Box Product", "", "", "", "", "", ""],
        ]

        errors = self.run_reader(hobbytyme, po, rows, "hobby-box-source", find_barcode_from_sku=lambda *args: None)

        invoice_line = InvoiceLine.objects.get(po=po)
        self.assertEqual(invoice_line.name, "Box Product")
        self.assertEqual(invoice_line.distributor_code, "BAD/0001")
        self.assertIsNone(invoice_line.quantity)
        self.assertIsNone(invoice_line.cost_per_item)
        self.assertTrue(errors)

    def test_kingsley_persists_matched_and_unmatched_rows_in_purchasing_currency(self):
        po = self.create_po("Kingsley", currency="GBP")
        product = Product.objects.create(
            name="Kingsley Product",
            barcode="5012345678902",
            publisher_sku="K-001",
        )
        po_line = POLine.objects.create(po=po, name=product.name, barcode=product.barcode)
        rows = [
            ["Item Name", "SKU", "HS\nCode", "COO", "Unit Price", "Quantity", "Total", "Total Tax", "Processing Note"],
            ["Kingsley Product", "K-001", "", "", "4.25", "2", "8.50", "0.00", ""],
            ["Unknown Product", "K-999", "", "", "3.00", "1", "3.00", "0.00", ""],
        ]

        errors = self.run_reader(kingsley, po, rows, "kingsley-source")
        invoice_lines = list(InvoiceLine.objects.filter(po=po).order_by("source_line_number"))

        self.assertEqual(len(invoice_lines), 2)
        self.assertEqual(invoice_lines[0].barcode, product.barcode)
        self.assertEqual(invoice_lines[0].quantity, 2)
        self.assertEqual(invoice_lines[0].cost_per_item, Money(Decimal("4.2500"), "GBP"))
        self.assertEqual(invoice_lines[0].subtotal, Money(Decimal("8.50"), "GBP"))
        self.assertIn(po_line, invoice_lines[0].purchase_order_lines.all())
        self.assertEqual(invoice_lines[1].name, "Unknown Product")
        self.assertTrue(errors)

        self.run_reader(kingsley, po, rows, "kingsley-source")
        self.assertEqual(InvoiceLine.objects.filter(po=po).count(), 2)

    def test_kingsley_quantity_errors_do_not_leak_to_the_next_row(self):
        invalid_line = kingsley.InvoiceLineInfo({
            "Quantity": "not-a-quantity",
            "Item Name": "Invalid Quantity Product",
            "SKU": "K-BAD",
            "Unit Price": "4.00",
            "Total": "4.00",
        })
        valid_line = kingsley.InvoiceLineInfo({
            "Quantity": "2",
            "Item Name": "Valid Quantity Product",
            "SKU": "K-GOOD",
            "Unit Price": "4.00",
            "Total": "8.00",
        })

        self.assertEqual(invalid_line.processing_error, "Could not parse quantity")
        self.assertIsNone(valid_line.processing_error)
        self.assertEqual(valid_line.quantity, 2)


class ACDInvoicePdfImporterTests(TestCase):
    def setUp(self):
        self.partner = Partner.objects.create(name="ACD Invoice Partner", slug="acd-invoice-partner")
        self.distributor = Distributor.objects.create(dist_name="ACD", currency="USD")

    def create_po(self, po_number="INV0001935422"):
        return PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number=po_number,
        )

    @staticmethod
    def invoice_data():
        return (
            {
                "invoice_number": "INV0001935422",
                "date": date(2026, 12, 21),
                "subtotal": Decimal("1627.72"),
                "total": Decimal("1633.22"),
            },
            [
                {
                    "distributor_code": "ACHTCPM3012",
                    "barcode": "850079602298",
                    "name": "Trench Crusade: Leper Pilgrims",
                    "quantity": 4,
                    "msrp": Decimal("39.99"),
                    "cost": Decimal("22.79"),
                    "subtotal": Decimal("91.16"),
                    "pricing": "SDI",
                },
                {
                    "distributor_code": "BAN2825399",
                    "barcode": "4573102743206",
                    "name": "Gundam Assemble: Deluxe Set 1",
                    "quantity": 20,
                    "msrp": Decimal("100.00"),
                    "cost": Decimal("66.15"),
                    "subtotal": Decimal("1323.00"),
                    "pricing": "NPI",
                },
                {
                    "distributor_code": "ULP16943",
                    "barcode": "074427169435",
                    "name": "Playmat: PKM: Dynamic: Eevee Evolutions",
                    "quantity": 1,
                    "msrp": Decimal("0.00"),
                    "cost": Decimal("17.00"),
                    "subtotal": Decimal("17.00"),
                    "pricing": "NPI",
                },
            ],
        )

    def test_parser_keeps_code_and_small_barcode_together_and_skips_barcode_art(self):
        page_one = [
            (395.75, 676.75, "Invoice number: INV0001935422"),
            (438.25, 664.25, "Date: 12/21/2026"),
            (19.55, 507.55, "ACHTCPM3012"),
            (107.20, 507.26, "850079602298"),
            (159.45, 507.55, "4"),
            (187.70, 507.55, "Trench Crusade: Leper Pilgrims"),
            (409.40, 507.55, "39.99"),
            (463.30, 507.55, "22.79"),
            (506.85, 507.55, "SDI"),
            (566.10, 507.55, "91.16"),
            (19.75, 491.35, "*850079602298*"),
            (324.00, 250.15, "Subtotal"),
            (490.95, 250.50, "1,627.72"),
            (324.00, 215.79, "Total"),
            (489.45, 216.90, "1,633.22"),
        ]
        page_two = [
            (19.55, 485.30, "BAN2825399"),
            (104.75, 485.01, "4573102743206"),
            (159.45, 485.30, "20"),
            (187.70, 485.30, "Gundam Assemble: Deluxe Set 1"),
            (404.40, 485.30, "100.00"),
            (463.30, 485.30, "66.15"),
            (506.85, 485.30, "NPI"),
            (553.60, 485.30, "1,323.00"),
            (19.75, 469.10, "*4573102743206*"),
            (19.55, 285.05, "ULP16943"),
            (104.75, 284.76, "074427169435"),
            (159.45, 285.05, "1"),
            (187.70, 285.05, "Playmat: PKM: Dynamic: Eevee Evolutions"),
            (414.40, 285.05, "0.00"),
            (463.30, 285.05, "17.00"),
            (506.85, 285.05, "NPI"),
            (566.10, 285.05, "17.00"),
        ]

        summary, lines = acd.parse_invoice_layout([page_one, page_two])

        self.assertEqual(summary["invoice_number"], "INV0001935422")
        self.assertEqual(summary["date"].isoformat(), "2026-12-21")
        self.assertEqual(len(lines), 3)
        self.assertEqual((lines[0]["distributor_code"], lines[0]["barcode"]), ("ACHTCPM3012", "850079602298"))
        self.assertEqual(lines[1]["quantity"], 20)
        self.assertEqual(lines[2]["barcode"], "074427169435")
        self.assertEqual(lines[2]["msrp"], Decimal("0.00"))

    def test_acd_import_saves_rows_matches_by_barcode_or_code_and_preserves_po_values(self):
        po = self.create_po()
        po.date = date(2026, 1, 1)
        po.subtotal = Money(Decimal("12.00"), "USD")
        po.save()
        barcode_line = POLine.objects.create(
            po=po,
            name="Trench Crusade",
            barcode="850079602298",
            cost_per_item=Money(Decimal("1.00"), "USD"),
            msrp_on_line=Money(Decimal("2.00"), "USD"),
        )
        code_line = POLine.objects.create(po=po, name="Code-only item", distributor_code="BAN2825399")
        summary, rows = self.invoice_data()
        rows[1]["barcode"] = None

        with patch.object(acd, "extract_invoice_data", return_value=(summary, rows)):
            imported_po, errors = acd.read_pdf_invoice("invoice.pdf")

        self.assertEqual(imported_po, po)
        self.assertEqual(len(errors), 1)
        invoice_lines = list(InvoiceLine.objects.filter(po=po).order_by("source_line_number"))
        self.assertEqual(len(invoice_lines), 3)
        self.assertEqual(invoice_lines[0].distributor_code, "ACHTCPM3012")
        self.assertEqual(invoice_lines[0].barcode, "850079602298")
        self.assertEqual(invoice_lines[0].quantity, 4)
        self.assertEqual(invoice_lines[0].msrp, Money(Decimal("39.99"), "USD"))
        self.assertEqual(invoice_lines[0].cost_per_item, Money(Decimal("22.7900"), "USD"))
        self.assertEqual(invoice_lines[0].subtotal, Money(Decimal("91.16"), "USD"))
        self.assertIn(barcode_line, invoice_lines[0].purchase_order_lines.all())
        self.assertIn(code_line, invoice_lines[1].purchase_order_lines.all())
        self.assertIsNone(invoice_lines[1].barcode)
        self.assertEqual(invoice_lines[2].barcode, "074427169435")
        self.assertEqual(po.date, date(2026, 1, 1))
        self.assertEqual(po.subtotal, Money(Decimal("12.00"), "USD"))
        po.refresh_from_db()
        self.assertEqual(po.amount_charged, Money(Decimal("1633.22"), "USD"))
        barcode_line.refresh_from_db()
        self.assertEqual(barcode_line.expected_quantity, 4)
        self.assertEqual(barcode_line.cost_per_item, Money(Decimal("1.00"), "USD"))

        with patch.object(acd, "extract_invoice_data", return_value=(summary, rows)):
            acd.read_pdf_invoice("invoice.pdf")
        self.assertEqual(InvoiceLine.objects.filter(po=po).count(), 3)

    def test_acd_import_reports_ambiguous_po_line_match(self):
        po = self.create_po()
        POLine.objects.create(po=po, barcode="850079602298")
        POLine.objects.create(po=po, barcode="850079602298")
        summary, rows = self.invoice_data()

        with patch.object(acd, "extract_invoice_data", return_value=(summary, rows[:1])):
            _, errors = acd.read_pdf_invoice("ambiguous.pdf")

        self.assertEqual(len(errors), 1)
        self.assertIn("ambiguous", errors[0]["Processing Note"].lower())
        invoice_line = InvoiceLine.objects.get(po=po)
        self.assertFalse(invoice_line.purchase_order_lines.exists())

    def test_acd_rejects_pdf_without_invoice_rows(self):
        with self.assertRaisesRegex(ValueError, "No invoice rows"):
            acd.parse_invoice_layout([[(395.75, 676.75, "Invoice number: INV0001935422")]])

    def test_acd_rejects_invalid_pdf(self):
        from io import BytesIO

        from pypdf.errors import PdfReadError

        with self.assertRaises(PdfReadError):
            acd.extract_invoice_data(BytesIO(b"not a PDF"))

    def test_po_invoice_file_process_dispatches_acd_invoice(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        po = self.create_po()
        invoice_file = PoInvoiceFile.objects.create(
            distributor=self.distributor,
            po=po,
            file=SimpleUploadedFile("acd.pdf", b"pdf"),
            filename="acd.pdf",
        )

        with patch.object(acd, "read_pdf_invoice", return_value=(po, [])) as reader:
            invoice_file.process()

        reader.assert_called_once_with(invoice_file)
        invoice_file.refresh_from_db()
        self.assertTrue(invoice_file.processed)
        self.assertFalse(invoice_file.processing)

    def test_read_invoice_from_pdf_command_dispatches_acd(self):
        from intake.management.commands import ReadInvoiceFromPDF

        po = self.create_po()
        dists = MagicMock()
        dists.count.return_value = 1
        dists.first.return_value = self.distributor
        with patch.object(ReadInvoiceFromPDF.Distributor.objects, "filter", return_value=dists), \
                patch.object(ReadInvoiceFromPDF.os.path, "exists", return_value=True), \
                patch.object(acd, "read_pdf_invoice", return_value=(po, [])) as reader:
            ReadInvoiceFromPDF.Command().handle(distributor="ACD", invoice_file="invoice.pdf")

        reader.assert_called_once_with("invoice.pdf")