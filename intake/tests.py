import datetime
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from djmoney.money import Money

from django.contrib.auth import get_user_model
from django.urls import reverse

from partner.models import Partner
from intake.distributors import acd, games_workshop
from intake.forms import POLineForm
from intake.management.commands.RunIntakeTasks import Command as RunIntakeTasksCommand
from intake.models import (
    Distributor,
    DistributorWarehouse,
    DistItem,
    DistributorInventoryFile,
    DistributorInventoryLine,
    InvoiceLine,
    ItemWarehouseAvailability,
    POLine,
    PurchaseOrder,
)
from shop.models import Product, Publisher, Category, InventoryItem
from game_info.models import Game

SAMPLE_ACD_HTML = """<!DOCTYPE html>
<html>
<head><title>Middleton Inventory</title></head>
<body>
<table>
<tr><td colspan="8"><b>9/13/2026 8:00:18 AM</b></td></tr>
<tr><td colspan="8">Middleton Inventory</td></tr>
<tr>
  <th>ItemID</th>
  <th>ShortDesc</th>
  <th>MSRP</th>
  <th>Product Type</th>
  <th>Status</th>
  <th>Street Date</th>
  <th>UPC</th>
  <th>MIDDLETON</th>
</tr>
<tr>
  <td>25C100000</td>
  <td>Beer Mug Dice</td>
  <td>25.00</td>
  <td>NPI</td>
  <td>Active</td>
  <td>10/00/25 EST</td>
  <td>850037822942</td>
  <td>Yes</td>
</tr>
<tr>
  <td>3D680004</td>
  <td>Dragon Shield Sleeves</td>
  <td>12.99</td>
  <td>Standard</td>
  <td>Active</td>
  <td></td>
  <td>5706569800040</td>
  <td></td>
</tr>
</table>
</body>
</html>
"""


class ACDInventoryTestCase(TestCase):
    def setUp(self):
        self.distributor, _ = Distributor.objects.get_or_create(dist_name="ACD")

    @patch("intake.distributors.acd.requests.get")
    def test_acd_update_inventory(self, mock_get):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_ACD_HTML.encode("utf-8")
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        # Create a product matching item1 by barcode
        product1 = Product.objects.create(name="Beer Mug Dice", barcode="850037822942")

        inv_file = acd.update_inventory()

        self.assertIsNotNone(inv_file)
        self.assertEqual(inv_file.distributor, self.distributor)
        self.assertEqual(inv_file.warehouse.warehouse_name, "Middleton")
        self.assertTrue(inv_file.processed)
        self.assertEqual(inv_file.line_count, 2)

        # Check DistItems
        item1 = DistItem.objects.get(distributor=self.distributor, dist_number="25C100000")
        self.assertEqual(item1.product, product1)
        self.assertEqual(item1.dist_name, "Beer Mug Dice")
        self.assertEqual(item1.msrp, Money(Decimal("25.00"), "USD"))
        # 25.00 * (1 - 0.47) = 13.25
        self.assertEqual(item1.dist_price, Money(Decimal("13.25"), "USD"))
        self.assertEqual(item1.dist_barcode, "850037822942")
        self.assertEqual(item1.expected, datetime.date(2025, 10, 1))
        self.assertTrue(item1.in_stock)

        item2 = DistItem.objects.get(distributor=self.distributor, dist_number="3D680004")
        self.assertEqual(item2.dist_name, "Dragon Shield Sleeves")
        self.assertEqual(item2.msrp, Money(Decimal("12.99"), "USD"))
        self.assertIsNone(item2.dist_price)
        self.assertEqual(item2.dist_barcode, "5706569800040")
        self.assertIsNone(item2.expected)
        self.assertIsNone(item2.in_stock)

        # Check ItemWarehouseAvailability
        avail1 = ItemWarehouseAvailability.objects.get(dist_item=item1, warehouse=inv_file.warehouse)
        self.assertTrue(avail1.in_stock)

        # Check DistributorInventoryLine
        lines = DistributorInventoryLine.objects.filter(inventory_file=inv_file)
        self.assertEqual(lines.count(), 2)

    @patch("intake.distributors.acd.requests.get")
    def test_update_acd_inventory_command(self, mock_get):
        mock_response = MagicMock()
        mock_response.content = SAMPLE_ACD_HTML.encode("utf-8")
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        call_command("update_acd_inventory")
        self.assertTrue(DistributorInventoryFile.objects.filter(distributor=self.distributor).exists())

    @patch("intake.management.commands.RunIntakeTasks.call_command")
    def test_run_intake_tasks_acd_inventory(self, mock_call_command):
        # No existing inventory file -> should call update_acd_inventory
        RunIntakeTasksCommand.recurring_logic()
        mock_call_command.assert_any_call("update_acd_inventory")

        mock_call_command.reset_mock()
        # With fresh inventory file -> should not call update_acd_inventory
        DistributorInventoryFile.objects.create(
            distributor=self.distributor,
            update_date=timezone.now(),
            processed=True,
        )
        RunIntakeTasksCommand.recurring_logic()
        calls = [c[0][0] for c in mock_call_command.call_args_list]
        self.assertNotIn("update_acd_inventory", calls)


class IntakeDistItemsTestCase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="admin", password="password")
        self.partner = Partner.objects.create(name="Test Partner", slug="test-partner")
        self.partner.administrators.add(self.user)
        self.distributor = Distributor.objects.create(dist_name="ACD")
        self.client.force_login(self.user)

    def test_intake_view_loads_dist_records_by_product(self):
        product = Product.objects.create(name="Awesome Board Game", barcode="123456789012")
        dist_item = DistItem.objects.create(
            distributor=self.distributor,
            dist_number="ABG-001",
            dist_name="Awesome Board Game (Dist)",
            msrp=Money(Decimal("49.99"), "USD"),
            map=Money(Decimal("39.99"), "USD"),
            product=product,
            dist_barcode="different-or-none"
        )

        response = self.client.get(
            reverse("intake_item", kwargs={"partner_slug": self.partner.slug, "barcode": "123456789012"})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("dist_items", response.context)
        self.assertIn(dist_item, response.context["dist_items"])
        self.assertContains(response, "Awesome Board Game (Dist)")
        self.assertContains(response, "Distributor Records:")
        self.assertContains(response, "$49.99")


class InvoiceLineTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="invoice-admin", password="password")
        self.partner = Partner.objects.create(name="Invoice Test Partner", slug="invoice-test-partner")
        self.partner.administrators.add(self.user)
        self.distributor = Distributor.objects.create(dist_name="Invoice Distributor", currency="USD")
        self.po = PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number="INVOICE-PO-1",
        )
        self.other_po = PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number="INVOICE-PO-2",
        )
        self.client.force_login(self.user)

    def create_invoice_line(self, po, **kwargs):
        defaults = {
            "name": "Invoice Product",
            "barcode": "123456789012",
            "distributor_code": "INV-001",
            "quantity": 4,
            "msrp": Money(Decimal("24.99"), "USD"),
            "cost_per_item": Money(Decimal("12.5000"), "USD"),
            "subtotal": Money(Decimal("50.00"), "USD"),
        }
        defaults.update(kwargs)
        return InvoiceLine.objects.create(po=po, **defaults)

    def line_edit_url(self, po=None, line=None):
        po = po or self.po
        kwargs = {"partner_slug": self.partner.slug, "po_id": po.po_number}
        if line:
            kwargs["po_line_id"] = line.pk
            return reverse("edit_po_line", kwargs=kwargs)
        return reverse("add_po_line", kwargs=kwargs)

    def line_post_data(self, **kwargs):
        data = {
            "name": "Manually adjusted product name",
            "distributor_code": "MANUAL-CODE",
            "line_number": "1",
            "expected_quantity": "9",
            "received_quantity": "0",
        }
        data.update(kwargs)
        return data

    def test_edit_page_offers_only_invoice_lines_unlinked_within_this_po(self):
        linked_line = POLine.objects.create(po=self.po, name="Already linked")
        linked_invoice_line = self.create_invoice_line(self.po, name="Already linked invoice")
        linked_invoice_line.purchase_order_lines.add(linked_line)

        available_invoice_line = self.create_invoice_line(self.po, name="Available invoice")
        invoice_line_linked_to_other_po = self.create_invoice_line(self.po, name="Linked elsewhere")
        other_po_line = POLine.objects.create(po=self.other_po, name="Other PO line")
        invoice_line_linked_to_other_po.purchase_order_lines.add(other_po_line)
        self.create_invoice_line(self.other_po, name="Different PO invoice")

        response = self.client.get(self.line_edit_url())

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(
            response.context["invoice_lines"],
            [available_invoice_line, invoice_line_linked_to_other_po],
        )

    def test_edit_page_renders_invoice_data_for_prefill(self):
        invoice_line = self.create_invoice_line(
            self.po, source_line_number=7, cost_per_item=Money(Decimal("12.5000"), "GBP"),
            subtotal=Money(Decimal("50.00"), "GBP"),
        )

        response = self.client.get(self.line_edit_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "invoice-line-selector")
        self.assertContains(response, "invoice-line-data")
        self.assertContains(response, invoice_line.name)
        self.assertContains(response, invoice_line.barcode)
        self.assertContains(response, invoice_line.distributor_code)
        self.assertContains(response, '"quantity": 4')
        self.assertContains(response, '"source_line_number": 7')
        self.assertContains(response, '"amount": "24.99"')
        self.assertContains(response, '"currency": "USD"')
        self.assertContains(response, '"currency": "GBP"')

    def test_subtotal_calculates_cost_in_its_purchasing_currency(self):
        form = POLineForm(data={
            "expected_quantity": "2",
            "received_quantity": "0",
            "subtotal_0": "20.00",
            "subtotal_1": "GBP",
            "cost_per_item_0": "",
            "cost_per_item_1": "USD",
        }, po=self.po)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["cost_per_item"], Money(Decimal("10.0000"), "GBP"))

    def test_subtotal_requires_a_nonzero_quantity_to_calculate_cost(self):
        form = POLineForm(data={
            "expected_quantity": "0",
            "received_quantity": "0",
            "subtotal_0": "20.00",
            "subtotal_1": "GBP",
            "cost_per_item_0": "",
            "cost_per_item_1": "USD",
        }, po=self.po)

        self.assertFalse(form.is_valid())
        self.assertIn("expected_quantity", form.errors)

    def test_selected_invoice_line_links_on_save_but_keeps_manual_values(self):
        invoice_line = self.create_invoice_line(self.po)

        response = self.client.post(
            self.line_edit_url(),
            self.line_post_data(invoice_line=str(invoice_line.pk)),
        )

        self.assertEqual(response.status_code, 302)
        line = POLine.objects.get(po=self.po)
        self.assertEqual(line.name, "Manually adjusted product name")
        self.assertEqual(line.distributor_code, "MANUAL-CODE")
        self.assertEqual(line.expected_quantity, 9)
        self.assertIn(line, invoice_line.purchase_order_lines.all())

    def test_edit_without_invoice_selection_keeps_existing_relationships(self):
        line = POLine.objects.create(po=self.po, name="Existing line", expected_quantity=2)
        invoice_line = self.create_invoice_line(self.po, name="Existing invoice")
        invoice_line.purchase_order_lines.add(line)

        response = self.client.post(self.line_edit_url(line=line), self.line_post_data())

        self.assertEqual(response.status_code, 302)
        line.refresh_from_db()
        self.assertEqual(line.name, "Manually adjusted product name")
        self.assertIn(line, invoice_line.purchase_order_lines.all())

    def test_invoice_line_from_another_po_is_rejected_and_error_is_rendered(self):
        line = POLine.objects.create(po=self.po, name="Current order line")
        invoice_line = self.create_invoice_line(self.other_po, name="Other order invoice")

        response = self.client.post(
            self.line_edit_url(line=line),
            self.line_post_data(invoice_line=str(invoice_line.pk)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("invoice_line", response.context["form"].errors)
        self.assertContains(response, "Select a valid choice")

    def test_line_from_another_po_cannot_be_edited_through_this_order(self):
        line = POLine.objects.create(po=self.other_po, name="Other order line")

        response = self.client.get(self.line_edit_url(line=line))

        self.assertEqual(response.status_code, 404)


class GamesWorkshopTestCase(TestCase):
    def test_update_product_information(self):
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        game, _ = Game.objects.get_or_create(name="Warhammer 40k")
        faction, _ = game.factions.get_or_create(name="Space Marines")
        product = Product.objects.create(name="Space Marine Intercessors", barcode="5011921123456",
                                         release_date=datetime.date.today())

        msrp = Money(Decimal("60.00"), "USD")
        maprice = Money(Decimal("51.00"), "USD")
        short_code = "48-75"
        sku = "99120101190"

        games_workshop.update_product_information(
            factions=[faction],
            games=[game],
            maprice=maprice,
            msrp=msrp,
            product=product,
            publisher=publisher,
            short_code=short_code,
            sku=sku,
        )

        product.refresh_from_db()
        self.assertEqual(product.publisher, publisher)
        self.assertEqual(product.publisher_short_sku, short_code)
        self.assertEqual(product.publisher_sku, sku)
        self.assertEqual(product.msrp, msrp)
        self.assertEqual(product.map, maprice)
        self.assertTrue(product.all_retail)
        self.assertFalse(product.page_is_draft)
        self.assertIn(game, product.games.all())
        self.assertIn(faction, product.factions.all())

    def test_update_product_information_with_short_code_alone(self):
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        game, _ = Game.objects.get_or_create(name="Warhammer 40k")
        faction, _ = game.factions.get_or_create(name="Space Marines")
        product = Product.objects.create(
            name="Space Marine Intercessors",
            barcode="5011921123456",
            publisher=publisher,
            publisher_sku="99120101190",
            publisher_short_sku="48-75",
            msrp=Money(Decimal("60.00"), "USD"),
            map=Money(Decimal("51.00"), "USD"),
            release_date=datetime.date.today(),
        )
        product.games.add(game)
        product.factions.add(faction)

        new_msrp = Money(Decimal("65.00"), "USD")
        new_map = Money(Decimal("55.25"), "USD")

        games_workshop.update_product_information(
            factions=[],
            games=[],
            maprice=new_map,
            msrp=new_msrp,
            product=product,
            publisher=publisher,
            short_code="48-75",
            sku=None,
        )

        product.refresh_from_db()
        self.assertEqual(product.msrp, new_msrp)
        self.assertEqual(product.map, new_map)
        self.assertEqual(product.publisher_sku, "99120101190")
        self.assertEqual(product.publisher_short_sku, "48-75")
        self.assertIn(game, product.games.all())
        self.assertIn(faction, product.factions.all())

    def test_get_product_information_from_product_code_handles_none_and_invalid(self):
        self.assertEqual(games_workshop.get_product_information_from_product_code(None), ([], [], []))
        self.assertEqual(games_workshop.get_product_information_from_product_code(""), ([], [], []))
        self.assertEqual(games_workshop.get_product_information_from_product_code("123"), ([], [], []))

    @patch("openCGaT.management_util.EmailMessage")
    def test_import_records_updates_msrp_by_short_code_alone(self, mock_email):
        import pandas as pd
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        product = Product.objects.create(
            name="Space Marine Intercessors",
            barcode="5011921123456",
            publisher=publisher,
            publisher_short_sku="48-75",
            msrp=Money(Decimal("60.00"), "USD"),
            map=Money(Decimal("51.00"), "USD"),
            release_date=datetime.date.today(),
        )

        df = pd.DataFrame([
            {
                "Short Code": "48-75",
                "New US Retail Price": 65.00,
            }
        ])

        with patch("pandas.ExcelFile"), patch("pandas.read_excel", return_value=df), patch("os.listdir", return_value=["USA PRICE RISE.xlsx"]), patch("os.path.exists", return_value=True):
            games_workshop.import_records()

        product.refresh_from_db()
        self.assertEqual(product.msrp, Money(Decimal("65.00"), "USD"))
        self.assertEqual(product.map, Money(Decimal("55.25"), "USD"))
        self.assertFalse(product.page_is_draft)

        distributor = Distributor.objects.get(dist_name="Games Workshop")
        dist_item = DistItem.objects.get(distributor=distributor, dist_number="48-75")
        self.assertEqual(dist_item.msrp, Money(Decimal("65.00"), "USD"))
        self.assertEqual(dist_item.product, product)

    @patch("openCGaT.management_util.EmailMessage")
    def test_import_records_us_price_adjustment_file(self, mock_email):
        import pandas as pd
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        product = Product.objects.create(
            name="Space Marine Intercessors",
            barcode="5011921123456",
            publisher=publisher,
            publisher_short_sku="48-75",
            msrp=Money(Decimal("60.00"), "USD"),
            map=Money(Decimal("51.00"), "USD"),
            release_date=datetime.date.today(),
        )

        df = pd.DataFrame([
            {
                "Short Code": "48-75",
                "New US Retail Price": 65.00,
            }
        ])

        with patch("pandas.ExcelFile") as mock_excel_file, patch("pandas.read_excel", return_value=df) as mock_read_excel, patch("os.listdir", return_value=["US Price Adjustment File - 09.08.xlsx"]), patch("os.path.exists", return_value=True):
            games_workshop.import_records()
            mock_read_excel.assert_called_once()
            _, kwargs = mock_read_excel.call_args
            self.assertEqual(kwargs.get("sheet_name"), "USD Pricelist")
            self.assertEqual(kwargs.get("header"), 3)

        product.refresh_from_db()
        self.assertEqual(product.msrp, Money(Decimal("65.00"), "USD"))

    def test_get_pack_quantity_from_name(self):
        from intake.distributors.games_workshop import get_pack_quantity_from_name
        self.assertEqual(get_pack_quantity_from_name("Base: Abaddon Black (6PK)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Layer: Auric Armour Gold (6-pack)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Citadel Shade: Nuln Oil 6 PK"), 6)
        self.assertEqual(get_pack_quantity_from_name("Contrast Paint: Flesh Tearers Red (6-pk)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Contrast Paint Medium 6 pack"), 6)
        self.assertEqual(get_pack_quantity_from_name("Technical Paint 6pk"), 6)
        self.assertEqual(get_pack_quantity_from_name("Spray Paint (3PK)"), 3)
        self.assertEqual(get_pack_quantity_from_name("Dice Set (12-pack)"), 12)
        self.assertEqual(get_pack_quantity_from_name("Pack of 4 Markers"), 4)
        self.assertEqual(get_pack_quantity_from_name("Base: Abaddon Black (12ml)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Citadel Shade: Nuln Oil (18ml)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Citadel Technical: Typhus Corrosion (24ml)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Layer: Auric Armour Gold 12 ml"), 6)
        self.assertEqual(get_pack_quantity_from_name("Contrast Paint: Baal Red 18ML"), 6)
        self.assertEqual(get_pack_quantity_from_name("Technical Paint 24 ML"), 6)
        # Test specific Games Workshop formats
        self.assertEqual(get_pack_quantity_from_name("CONTRAST: LEVIATHAN PURPLE (18ML) (6PK)"), 6)
        self.assertEqual(get_pack_quantity_from_name("CONTRAST: LUXION PURPLE (18ML) (6 PACK)"), 6)
        self.assertEqual(get_pack_quantity_from_name("DRY: ASTORATH RED (6-PACK)"), 6)
        self.assertEqual(get_pack_quantity_from_name("DRY: HOETH BLUE (X6)"), 6)
        self.assertEqual(get_pack_quantity_from_name("L: KAKOPHONI PURPLE 12ML JUC X6"), 6)
        self.assertEqual(get_pack_quantity_from_name("L: SONS OF HORUS GREEN 12ML JUC X6"), 6)
        self.assertEqual(get_pack_quantity_from_name("L: PHALANX YELLOW 12ML JUC X6"), 6)
        self.assertEqual(get_pack_quantity_from_name("LAYER: CASTELLAX BRONZE (12ML) (6-PACK)"), 6)
        self.assertEqual(get_pack_quantity_from_name("Dice Set (x12)"), 12)
        self.assertEqual(get_pack_quantity_from_name("Item X3"), 3)
        self.assertIsNone(get_pack_quantity_from_name("Citadel Spray: Chaos Black (400ml)"))
        self.assertIsNone(get_pack_quantity_from_name("Space Marine Backpack"))
        self.assertIsNone(get_pack_quantity_from_name("Jetpack Assault Squad"))
        self.assertIsNone(get_pack_quantity_from_name("Space Marine Intercessors"))
        self.assertIsNone(get_pack_quantity_from_name(None))

    @patch("openCGaT.management_util.EmailMessage")
    def test_import_records_pack_quantity_price_division_and_barcode_retention(self, mock_email):
        import pandas as pd
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        product = Product.objects.create(
            name="Base: Abaddon Black",
            barcode="5011921000001",
            publisher=publisher,
            publisher_short_sku="28-01",
            msrp=Money(Decimal("4.00"), "USD"),
            map=Money(Decimal("3.40"), "USD"),
            release_date=datetime.date.today(),
        )

        df = pd.DataFrame([
            {
                "Description": "Base: Abaddon Black (6PK)",
                "Short Code": "28-01",
                "Barcode": "5011921999999",
                "New US Retail Price": 27.00,
                "New US Trade Price": 13.50,
            }
        ])

        with patch("pandas.ExcelFile"), patch("pandas.read_excel", return_value=df), patch("os.listdir", return_value=["USA PRICE RISE.xlsx"]), patch("os.path.exists", return_value=True):
            games_workshop.import_records()

        product.refresh_from_db()
        # Barcode must NOT be updated to the 6PK barcode (5011921999999)
        self.assertEqual(product.barcode, "5011921000001")
        # MSRP should be divided by quantity (27.00 / 6 = 4.50)
        self.assertEqual(product.msrp, Money(Decimal("4.50"), "USD"))
        # MAP should be 85% of divided MSRP (4.50 * 0.85 = 3.825 -> 3.83)
        self.assertEqual(product.map, Money(Decimal("3.83"), "USD"))

        distributor = Distributor.objects.get(dist_name="Games Workshop")
        dist_item = DistItem.objects.get(distributor=distributor, dist_barcode="5011921999999")
        self.assertEqual(dist_item.quantity_per_pack, 6)
        self.assertEqual(dist_item.product, product)
        self.assertEqual(dist_item.msrp, Money(Decimal("4.50"), "USD"))
        self.assertEqual(dist_item.dist_price, Money(Decimal("2.25"), "USD"))

    @patch("openCGaT.management_util.EmailMessage")
    def test_import_records_pack_quantity_variations(self, mock_email):
        import pandas as pd
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        product = Product.objects.create(
            name="Citadel Spray: Chaos Black",
            barcode=None,
            publisher=publisher,
            publisher_short_sku="65-01",
            msrp=Money(Decimal("18.00"), "USD"),
            map=Money(Decimal("15.30"), "USD"),
            release_date=datetime.date.today(),
        )

        df = pd.DataFrame([
            {
                "Description": "Citadel Spray: Chaos Black (3-pack)",
                "Short Code": "65-01",
                "Barcode": "5011921888888",
                "New US Retail Price": 60.00,
            }
        ])

        with patch("pandas.ExcelFile"), patch("pandas.read_excel", return_value=df), patch("os.listdir", return_value=["USA PRICE RISE.xlsx"]), patch("os.path.exists", return_value=True):
            games_workshop.import_records()

        product.refresh_from_db()
        # Product barcode should remain None (not updated to 3-pack barcode)
        self.assertIsNone(product.barcode)
        # MSRP divided by 3 (60.00 / 3 = 20.00)
        self.assertEqual(product.msrp, Money(Decimal("20.00"), "USD"))
        self.assertEqual(product.map, Money(Decimal("17.00"), "USD"))

    def test_read_new_release_summary_pack_quantity(self):
        import io
        import pandas as pd
        distributor = Distributor.objects.get_or_create(dist_name="Games Workshop")[0]
        partner = Partner.objects.create(name="Valhalla Hobby", slug="valhalla-hobby")

        df = pd.DataFrame([
            {
                "Product Name": "Contrast: Baal Red (6PK)",
                "Short Sales Code": "29-01",
                "Complete Barcode": "5011921777777",
                "US/$": 36.00,
                "Global Pack Code": "99189960001",
                "Format": "Single",
                "Release Date": None,
                "Order From": None,
            }
        ])
        excel_buffer = io.BytesIO()
        df.to_excel(excel_buffer, index=False)
        excel_buffer.seek(0)

        inv_file = DistributorInventoryFile.objects.create(
            distributor=distributor,
            file=SimpleUploadedFile("new_releases.xlsx", excel_buffer.read()),
        )

        games_workshop.read_new_release_summary(inv_file)

        product = Product.objects.get(publisher_short_sku="29-01")
        # Barcode must not be set to the 6PK barcode
        self.assertIsNone(product.barcode)
        # MSRP should be 36.00 / 6 = 6.00
        self.assertEqual(product.msrp, Money(Decimal("6.00"), "USD"))
        self.assertEqual(product.map, Money(Decimal("5.10"), "USD"))

        dist_item = DistItem.objects.get(distributor=distributor, dist_barcode="5011921777777")
        self.assertEqual(dist_item.quantity_per_pack, 6)
        self.assertEqual(dist_item.product, product)

    def test_read_new_release_summary_creates_products_without_updating_existing(self):
        import io
        import pandas as pd

        distributor = Distributor.objects.get_or_create(dist_name="Games Workshop")[0]
        publisher = Publisher.objects.get_or_create(name="Games Workshop")[0]
        old_by_sku = Product.objects.create(
            name="Existing Product By SKU",
            barcode="5000000000001",
            publisher=publisher,
            publisher_short_sku="old-code",
            msrp=Money(Decimal("12.00"), "USD"),
            map=Money(Decimal("10.20"), "USD"),
            release_date=datetime.date(2020, 1, 1),
        )
        old_by_barcode = Product.objects.create(
            name="Existing Product By Barcode",
            barcode="5000000000002",
            publisher=publisher,
            publisher_short_sku="code-sku",
            msrp=Money(Decimal("15.00"), "USD"),
            map=Money(Decimal("12.75"), "USD"),
            release_date=datetime.date(2021, 1, 1),
        )
        dataframe = pd.DataFrame([
            {
                "Product Name": "new product with existing SKU",
                "Short Sales Code": "old-code",
                "Complete Barcode": "5000000000003",
                "US/$": 36.00,
                "Global Pack Code": "",
                "Format": "Single",
                "Release Date": None,
                "Order From": None,
            },
            {
                "Product Name": "New Product With Existing Barcode",
                "Short Sales Code": "new-code",
                "Complete Barcode": "5000000000002",
                "US/$": 48.00,
                "Global Pack Code": "",
                "Format": "Single",
                "Release Date": None,
                "Order From": None,
            },
        ])
        excel_buffer = io.BytesIO()
        dataframe.to_excel(excel_buffer, index=False)
        excel_buffer.seek(0)
        inv_file = DistributorInventoryFile.objects.create(
            distributor=distributor,
            file=SimpleUploadedFile("new_releases.xlsx", excel_buffer.read()),
        )

        games_workshop.read_new_release_summary(inv_file)

        new_by_sku = Product.objects.get(name="New Product With Existing Sku")
        old_by_sku.refresh_from_db()
        old_by_barcode.refresh_from_db()
        self.assertEqual(old_by_sku.name, "Existing Product By SKU")
        self.assertEqual(old_by_sku.msrp, Money(Decimal("12.00"), "USD"))
        self.assertEqual(old_by_sku.replaced_by, new_by_sku)
        self.assertEqual(old_by_barcode.name, "Existing Product By Barcode")
        self.assertEqual(old_by_barcode.msrp, Money(Decimal("15.00"), "USD"))
        self.assertIsNone(old_by_barcode.replaced_by)

        self.assertEqual(new_by_sku.publisher_short_sku, "old-code")
        self.assertEqual(new_by_sku.barcode, "5000000000003")
        new_by_barcode = Product.objects.get(name="New Product With Existing Barcode")
        self.assertEqual(new_by_barcode.publisher_short_sku, "new-code")
        self.assertIsNone(new_by_barcode.barcode)

    @patch("intake.distributors.games_workshop.mail_admins")
    def test_read_new_release_summary_continues_after_product_creation_failure(self, mock_mail_admins):
        import io
        import pandas as pd

        distributor = Distributor.objects.get_or_create(dist_name="Games Workshop")[0]
        dataframe = pd.DataFrame([
            {
                "Product Name": "product that fails",
                "Short Sales Code": "broken",
                "Complete Barcode": "5000000000004",
                "US/$": 36.00,
                "Global Pack Code": "",
                "Format": "Single",
                "Release Date": None,
                "Order From": None,
            },
            {
                "Product Name": "product after failure",
                "Short Sales Code": "working",
                "Complete Barcode": "5000000000005",
                "US/$": 48.00,
                "Global Pack Code": "",
                "Format": "Single",
                "Release Date": None,
                "Order From": None,
            },
        ])
        excel_buffer = io.BytesIO()
        dataframe.to_excel(excel_buffer, index=False)
        excel_buffer.seek(0)
        inv_file = DistributorInventoryFile.objects.create(
            distributor=distributor,
            file=SimpleUploadedFile("new_releases.xlsx", excel_buffer.read()),
        )

        original_create_product = games_workshop.create_product

        def fail_for_one_product(barcode, factions, games, name, short_code):
            if short_code == "broken":
                raise RuntimeError("Unable to create product")
            return original_create_product(barcode, factions, games, name, short_code)

        with patch("intake.distributors.games_workshop.create_product", side_effect=fail_for_one_product):
            games_workshop.read_new_release_summary(inv_file)

        self.assertFalse(Product.objects.filter(publisher_short_sku="broken").exists())
        successful_product = Product.objects.get(name="Product After Failure")
        failed_dist_item = DistItem.objects.get(distributor=distributor, dist_barcode="5000000000004")
        successful_dist_item = DistItem.objects.get(distributor=distributor, dist_barcode="5000000000005")
        self.assertIsNone(failed_dist_item.product)
        self.assertEqual(successful_dist_item.product, successful_product)
        self.assertEqual(inv_file.line_count, 2)
        mock_mail_admins.assert_called_once()
        self.assertIn("product that fails", mock_mail_admins.call_args.args[1])
        self.assertIn("Unable to create product", mock_mail_admins.call_args.args[1])

    @patch("openCGaT.management_util.EmailMessage")
    def test_hide_products_logic(self, mock_email):
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        partner, _ = Partner.objects.get_or_create(name="Valhalla Hobby", slug="valhalla-hobby-test")
        hobby_cat, _ = Category.objects.get_or_create(name="Hobby Products")

        today = datetime.date.today()
        yesterday = today - datetime.timedelta(days=1)
        future = today + datetime.timedelta(days=7)

        # 1. Product with inventory on hand (> 0), not in trade range, past release date -> should be hidden
        prod_with_stock = Product.objects.create(
            name="Old Box With Stock",
            publisher=publisher,
            publisher_short_sku="99-01",
            release_date=yesterday,
            page_is_draft=False,
        )
        item1 = InventoryItem.objects.create(
            product=prod_with_stock,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item1.current_inventory = 3
        item1.save()

        # 2. Product sold out (inventory == 0), not in trade range, past release date -> should be hidden
        prod_sold_out = Product.objects.create(
            name="Old Sold Out Box",
            publisher=publisher,
            publisher_short_sku="99-02",
            release_date=yesterday,
            page_is_draft=False,
        )
        item2 = InventoryItem.objects.create(
            product=prod_sold_out,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item2.current_inventory = 0
        item2.save()

        # 3. Product with future release date (> today), 0 stock, not in trade range -> should NOT be hidden
        prod_future_preorder = Product.objects.create(
            name="Future Preorder Box",
            publisher=publisher,
            publisher_short_sku="99-03",
            release_date=future,
            page_is_draft=False,
        )
        item3 = InventoryItem.objects.create(
            product=prod_future_preorder,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item3.current_inventory = 0
        item3.save()

        # 4. Product in trade range (in checked_short_codes) -> should NOT be hidden
        prod_in_trade_range = Product.objects.create(
            name="Current Range Box",
            publisher=publisher,
            publisher_short_sku="99-04",
            release_date=yesterday,
            page_is_draft=False,
        )

        # 5. Product with category 'Hobby Products' -> should NOT be hidden
        prod_hobby = Product.objects.create(
            name="Citadel Brush",
            publisher=publisher,
            publisher_short_sku="99-05",
            release_date=yesterday,
            page_is_draft=False,
        )
        prod_hobby.categories.add(hobby_cat)

        # 6. Product from another publisher with discounted price -> should NOT be reset
        other_publisher, _ = Publisher.objects.get_or_create(name="Other Publisher")
        other_prod = Product.objects.create(
            name="Other Publisher Product",
            publisher=other_publisher,
            publisher_short_sku="OP-01",
            release_date=yesterday,
            page_is_draft=False,
        )
        other_item = InventoryItem.objects.create(
            product=other_prod,
            partner=partner,
            price=Money(5, "USD"),
            default_price=Money(10, "USD"),
        )

        checked_short_codes = ["99-04"]
        log_file = games_workshop.hide_products(checked_short_codes, publisher)
        log_file.close()

        prod_with_stock.refresh_from_db()
        prod_sold_out.refresh_from_db()
        prod_future_preorder.refresh_from_db()
        prod_in_trade_range.refresh_from_db()
        prod_hobby.refresh_from_db()
        item1.refresh_from_db()
        other_item.refresh_from_db()

        self.assertTrue(prod_with_stock.page_is_draft)
        self.assertTrue(prod_sold_out.page_is_draft)
        self.assertFalse(prod_future_preorder.page_is_draft)
        self.assertFalse(prod_in_trade_range.page_is_draft)
        self.assertFalse(prod_hobby.page_is_draft)

        # Check log file content
        with open(log_file.name, "r") as f:
            content = f.read()
        self.assertIn("Hid Old Box With Stock, which we had 3", content)
        self.assertIn("Hid Old Sold Out Box, since there was no stock", content)
        self.assertNotIn("Future Preorder Box", content)
        self.assertNotIn("Current Range Box", content)
        self.assertNotIn("Citadel Brush", content)

    def test_unhide_products_logic(self):
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        other_publisher, _ = Publisher.objects.get_or_create(name="Other Publisher")
        partner, _ = Partner.objects.get_or_create(name="Valhalla Hobby", slug="valhalla-hobby-test")
        yesterday = datetime.date.today() - datetime.timedelta(days=1)

        # 1. In stock, in file, draft -> should be unhidden
        prod_in_stock_in_file_draft = Product.objects.create(
            name="Draft In Stock In File",
            publisher=publisher,
            publisher_short_sku="88-01",
            release_date=yesterday,
            page_is_draft=True,
        )
        item1 = InventoryItem.objects.create(
            product=prod_in_stock_in_file_draft,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item1.current_inventory = 2
        item1.save()

        # 2. Out of stock, in file, draft -> should remain draft
        prod_no_stock_in_file_draft = Product.objects.create(
            name="Draft No Stock In File",
            publisher=publisher,
            publisher_short_sku="88-02",
            release_date=yesterday,
            page_is_draft=True,
        )
        item2 = InventoryItem.objects.create(
            product=prod_no_stock_in_file_draft,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item2.current_inventory = 0
        item2.save()

        # 3. In stock, not in file, draft -> should remain draft
        prod_in_stock_not_in_file_draft = Product.objects.create(
            name="Draft In Stock Not In File",
            publisher=publisher,
            publisher_short_sku="88-03",
            release_date=yesterday,
            page_is_draft=True,
        )
        item3 = InventoryItem.objects.create(
            product=prod_in_stock_not_in_file_draft,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item3.current_inventory = 5
        item3.save()

        # 4. Other publisher, in stock, in file, draft -> should remain draft
        other_prod = Product.objects.create(
            name="Other Pub Draft In Stock",
            publisher=other_publisher,
            publisher_short_sku="88-01",
            release_date=yesterday,
            page_is_draft=True,
        )
        other_item = InventoryItem.objects.create(
            product=other_prod,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        other_item.current_inventory = 3
        other_item.save()

        checked_short_codes = ["88-01", "88-02"]
        games_workshop.unhide_products(checked_short_codes, publisher)

        prod_in_stock_in_file_draft.refresh_from_db()
        prod_no_stock_in_file_draft.refresh_from_db()
        prod_in_stock_not_in_file_draft.refresh_from_db()
        other_prod.refresh_from_db()

        self.assertFalse(prod_in_stock_in_file_draft.page_is_draft)
        self.assertTrue(prod_no_stock_in_file_draft.page_is_draft)
        self.assertTrue(prod_in_stock_not_in_file_draft.page_is_draft)
        self.assertTrue(other_prod.page_is_draft)

    @patch("openCGaT.management_util.EmailMessage")
    def test_gwhide_management_command(self, mock_email):
        import pandas as pd
        publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
        partner, _ = Partner.objects.get_or_create(name="Valhalla Hobby", slug="valhalla-hobby-test")
        yesterday = datetime.date.today() - datetime.timedelta(days=1)

        prod_in_range = Product.objects.create(
            name="GW Product In Range",
            publisher=publisher,
            publisher_short_sku="50-01",
            release_date=yesterday,
            page_is_draft=False,
        )
        item_in_range = InventoryItem.objects.create(
            product=prod_in_range,
            partner=partner,
            price=Money(15, "USD"),
            default_price=Money(20, "USD"),
        )
        prod_not_in_range = Product.objects.create(
            name="GW Product Out Of Range",
            publisher=publisher,
            publisher_short_sku="50-02",
            release_date=yesterday,
            page_is_draft=False,
        )
        prod_draft_in_range_with_stock = Product.objects.create(
            name="GW Draft Product In Range With Stock",
            publisher=publisher,
            publisher_short_sku="50-03",
            release_date=yesterday,
            page_is_draft=True,
        )
        item_draft_in_range = InventoryItem.objects.create(
            product=prod_draft_in_range_with_stock,
            partner=partner,
            price=Money(30, "USD"),
            default_price=Money(30, "USD"),
        )
        item_draft_in_range.current_inventory = 4
        item_draft_in_range.save()

        prod_draft_in_range_no_stock = Product.objects.create(
            name="GW Draft Product In Range No Stock",
            publisher=publisher,
            publisher_short_sku="50-04",
            release_date=yesterday,
            page_is_draft=True,
        )
        item_draft_no_stock = InventoryItem.objects.create(
            product=prod_draft_in_range_no_stock,
            partner=partner,
            price=Money(30, "USD"),
            default_price=Money(30, "USD"),
        )
        item_draft_no_stock.current_inventory = 0
        item_draft_no_stock.save()

        df = pd.DataFrame([
            {
                "Short Code": "50-01",
                "Product Name": "GW Product In Range",
            },
            {
                "Short Code": "50-03",
                "Product Name": "GW Draft Product In Range With Stock",
            },
            {
                "Short Code": "50-04",
                "Product Name": "GW Draft Product In Range No Stock",
            }
        ])

        with patch("pandas.ExcelFile"), patch("pandas.read_excel", return_value=df), patch("os.listdir", return_value=["Trade Range 2026.xlsx"]), patch("os.path.exists", return_value=True):
            call_command("GWHide")

        prod_in_range.refresh_from_db()
        prod_not_in_range.refresh_from_db()
        prod_draft_in_range_with_stock.refresh_from_db()
        prod_draft_in_range_no_stock.refresh_from_db()
        item_in_range.refresh_from_db()

        self.assertFalse(prod_in_range.page_is_draft)
        self.assertTrue(prod_not_in_range.page_is_draft)
        self.assertFalse(prod_draft_in_range_with_stock.page_is_draft)
        self.assertTrue(prod_draft_in_range_no_stock.page_is_draft)
        self.assertEqual(item_in_range.price, Money(20, "USD"))
        mock_email.return_value.send.assert_called_once()


class GetImageEndpointTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="adminuser", password="password")
        self.partner = Partner.objects.create(name="Sticker Partner", slug="sticker-partner")
        self.partner.administrators.add(self.user)
        self.product = Product.objects.create(name="Sticker Item", barcode="123456789012")
        self.item = InventoryItem.objects.create(
            product=self.product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD")
        )
        self.client.login(username="adminuser", password="password")

    def test_get_image_returns_png(self):
        url = reverse('get_image', kwargs={'partner_slug': self.partner.slug, 'item_id': self.item.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(len(response.content) > 0)

    def test_get_image_unauthorized_partner_fails(self):
        other_partner = Partner.objects.create(name="Other Partner", slug="other-partner")
        url = reverse('get_image', kwargs={'partner_slug': other_partner.slug, 'item_id': self.item.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
