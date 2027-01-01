import sys
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pandas as pd
from django.test import TestCase
from djmoney.money import Money

from intake.distributors import acd, games_workshop, hobbytyme, kingsley, southern_hobby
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


class SouthernHobbyInvoicePdfImporterTests(TestCase):
    def setUp(self):
        self.partner = Partner.objects.create(name="Southern Hobby Invoice Partner", slug="southern-hobby-invoice")
        self.distributor = Distributor.objects.create(dist_name="Southern Hobby", currency="USD")

    def create_po(self, po_number="21075696-00"):
        return PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number=po_number,
        )

    @staticmethod
    def invoice_data():
        return (
            {
                "invoice_number": "21075696-00",
                "date": date(2026, 12, 21),
                "subtotal": Decimal("972.40"),
                "total": Decimal("981.75"),
            },
            [
                {
                    "distributor_code": "AT-16568",
                    "name": "DRAGON SHIELD 100CT BOX DUAL MT MTG MOX SAPPHIRE",
                    "ordered_quantity": 3,
                    "quantity": 2,
                    "unit_of_measure": "EACH",
                    "msrp": Decimal("24.99"),
                    "cost": Decimal("13.65"),
                    "subtotal": Decimal("27.30"),
                },
                {
                    "distributor_code": "UNKNOWN1",
                    "name": "Unknown Southern Hobby Product",
                    "ordered_quantity": 1,
                    "quantity": 1,
                    "unit_of_measure": "BOX",
                    "msrp": Decimal("4.99"),
                    "cost": Decimal("68.00"),
                    "subtotal": Decimal("68.00"),
                },
            ],
        )

    def test_parser_reads_summary_and_shipped_quantities_across_pages(self):
        page_one = [
            (440.9, 737.1, "Invoice Date"),
            (447.1, 724.0, "12/21/26"),
            (529.9, 737.1, "Invoice #"),
            (521.9, 724.0, "21075696-00"),
            (26.6, 467.7, "1 AT-16568"),
            (39.8, 454.9, "DRAGON SHIELD 100CT BOX DUAL MT MTG MOX SAPPHIRE"),
            (297.1, 467.7, "3"),
            (349.6, 467.7, "2"),
            (378.8, 467.7, "EACH"),
            (428.9, 467.7, "13.65"),
            (487.9, 467.7, "24.99"),
            (567.5, 467.7, "27.30"),
        ]
        page_two = [
            (26.6, 467.7, "2 BANGST09"),
            (39.8, 454.9, "GUNDAM CARD GAME ULTIMAT DECK DISPLAY"),
            (297.1, 467.7, "1"),
            (349.6, 467.7, "1"),
            (378.8, 467.7, "BOX"),
            (428.9, 467.7, "141.00"),
            (487.9, 467.7, "39.99"),
            (567.5, 467.7, "141.00"),
            (505.1, 250.2, "Total"),
            (563.0, 249.9, "972.40"),
            (475.3, 224.5, "Invoice Total"),
            (563.0, 224.2, "981.75"),
        ]

        summary, lines = southern_hobby.parse_invoice_layout([page_one, page_two])

        self.assertEqual(summary["invoice_number"], "21075696-00")
        self.assertEqual(summary["date"], date(2026, 12, 21))
        self.assertEqual(summary["subtotal"], Decimal("972.40"))
        self.assertEqual(summary["total"], Decimal("981.75"))
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["quantity"], 2)
        self.assertEqual(lines[0]["ordered_quantity"], 3)
        self.assertEqual(lines[0]["unit_of_measure"], "EACH")
        self.assertEqual(lines[1]["unit_of_measure"], "BOX")
        self.assertEqual(lines[1]["cost"], Decimal("141.00"))

    def test_parser_rejects_empty_invoice_layout_and_invalid_pdf(self):
        from io import BytesIO

        from pypdf.errors import PdfReadError

        with self.assertRaisesRegex(ValueError, "No invoice rows"):
            southern_hobby.parse_invoice_layout([])
        with self.assertRaises(PdfReadError):
            southern_hobby.extract_invoice_data(BytesIO(b"not a PDF"))

    def test_import_matches_by_code_preserves_po_values_and_is_idempotent(self):
        po = self.create_po()
        po.date = date(2026, 1, 1)
        po.subtotal = Money(Decimal("12.00"), "USD")
        po.save()
        po_line = POLine.objects.create(po=po, name="Dragon Shield", distributor_code="AT-16568")
        summary, rows = self.invoice_data()

        with patch.object(southern_hobby, "extract_invoice_data", return_value=(summary, rows)):
            imported_po, errors = southern_hobby.read_pdf_invoice("invoice.pdf")

        self.assertEqual(imported_po, po)
        self.assertEqual(len(errors), 1)
        invoice_lines = list(InvoiceLine.objects.filter(po=po).order_by("source_line_number"))
        self.assertEqual(len(invoice_lines), 2)
        self.assertEqual(invoice_lines[0].quantity, 2)
        self.assertEqual(invoice_lines[0].cost_per_item, Money(Decimal("13.6500"), "USD"))
        self.assertEqual(invoice_lines[0].msrp, Money(Decimal("24.99"), "USD"))
        self.assertEqual(invoice_lines[0].subtotal, Money(Decimal("27.30"), "USD"))
        self.assertIn(po_line, invoice_lines[0].purchase_order_lines.all())
        self.assertEqual(invoice_lines[1].name, "Unknown Southern Hobby Product")
        self.assertEqual(invoice_lines[1].quantity, 1)
        self.assertEqual(invoice_lines[1].cost_per_item, Money(Decimal("68.0000"), "USD"))
        self.assertEqual(po.date, date(2026, 1, 1))
        self.assertEqual(po.subtotal, Money(Decimal("12.00"), "USD"))
        po.refresh_from_db()
        self.assertEqual(po.amount_charged, Money(Decimal("981.75"), "USD"))
        po_line.refresh_from_db()
        self.assertEqual(po_line.expected_quantity, 3)

        invoice_lines[0].name = "Manually preserved invoice detail"
        invoice_lines[0].save()
        with patch.object(southern_hobby, "extract_invoice_data", return_value=(summary, rows)):
            southern_hobby.read_pdf_invoice("invoice.pdf")
        self.assertEqual(InvoiceLine.objects.filter(po=po).count(), 2)
        invoice_lines[0].refresh_from_db()
        self.assertEqual(invoice_lines[0].name, "Manually preserved invoice detail")

    def test_import_reports_ambiguous_purchase_order_code(self):
        po = self.create_po()
        POLine.objects.create(po=po, distributor_code="AT-16568")
        POLine.objects.create(po=po, distributor_code="AT-16568")
        summary, rows = self.invoice_data()

        with patch.object(southern_hobby, "extract_invoice_data", return_value=(summary, rows[:1])):
            _, errors = southern_hobby.read_pdf_invoice("ambiguous.pdf")

        self.assertEqual(len(errors), 1)
        self.assertIn("ambiguous", errors[0]["Processing Note"].lower())
        self.assertFalse(InvoiceLine.objects.get(po=po).purchase_order_lines.exists())

    def test_uploaded_invoice_uses_its_associated_purchase_order(self):
        from intake.models import PoInvoiceFile

        po = self.create_po(po_number="LOCAL-PO")
        invoice_file = PoInvoiceFile(distributor=self.distributor, po=po)
        invoice_file.pk = 123
        invoice_file.file = "unused.pdf"
        summary, rows = self.invoice_data()

        with patch.object(southern_hobby, "extract_invoice_data", return_value=(summary, rows[:1])):
            imported_po, _ = southern_hobby.read_pdf_invoice(invoice_file)

        self.assertEqual(imported_po, po)
        self.assertTrue(InvoiceLine.objects.filter(po=po).exists())

    def test_po_invoice_file_process_dispatches_southern_hobby(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        po = self.create_po()
        invoice_file = PoInvoiceFile.objects.create(
            distributor=self.distributor,
            po=po,
            file=SimpleUploadedFile("southern-hobby.pdf", b"pdf"),
            filename="southern-hobby.pdf",
        )

        with patch.object(southern_hobby, "read_pdf_invoice", return_value=(po, [])) as reader:
            invoice_file.process()

        reader.assert_called_once_with(invoice_file)
        invoice_file.refresh_from_db()
        self.assertTrue(invoice_file.processed)
        self.assertFalse(invoice_file.processing)

    def test_read_invoice_from_pdf_command_dispatches_southern_hobby(self):
        from intake.management.commands import ReadInvoiceFromPDF

        po = self.create_po()
        dists = MagicMock()
        dists.count.return_value = 1
        dists.first.return_value = self.distributor
        with patch.object(ReadInvoiceFromPDF.Distributor.objects, "filter", return_value=dists), \
                patch.object(ReadInvoiceFromPDF.os.path, "exists", return_value=True), \
                patch.object(southern_hobby, "read_pdf_invoice", return_value=(po, [])) as reader:
            ReadInvoiceFromPDF.Command().handle(distributor="Southern Hobby", invoice_file="invoice.pdf")

        reader.assert_called_once_with("invoice.pdf")