import csv
import datetime
import io
import tempfile
from pathlib import Path
from unittest.mock import patch

import pandas
from django.contrib.sites.models import Site
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from djmoney.money import Money

from checkout.models import Cart, CheckoutLine
from intake.management.commands.GWPaintSalesReport import Command, TRADE_WORKBOOK, _is_air_name
from partner.models import Partner
from shop.models import Category, InventoryItem, Product, Publisher


class GWPaintSalesReportTest(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.directory = Path(self.temp_dir.name)
        self.trade_path = self.directory / "trade.xlsx"
        self.tone_path = self.directory / "tone.xlsx"
        self.output_path = self.directory / "report.csv"

        self.site = Site.objects.create(domain="paint-report.test", name="Paint report")
        self.partner = Partner.objects.create(name="Paint report partner", slug="paint-report-partner", site=self.site)
        self.publisher = Publisher.objects.create(name="Games Workshop")
        self.hobby_category = Category.objects.create(name="Hobby Products")
        self.other_category = Category.objects.create(name="Other Products")

    def write_workbooks(self, trade_rows, tone_rows):
        pandas.DataFrame(trade_rows, columns=["Product", "Short Code", "Barcode", "Description"]).to_excel(
            self.trade_path, index=False, sheet_name="USA"
        )
        with pandas.ExcelWriter(self.tone_path) as writer:
            pandas.DataFrame(
                tone_rows, columns=["SSC", "Product Description", "SKU", "Individual Barcode", "Notes"]
            ).to_excel(
                writer, index=False, sheet_name="Paint"
            )

    def create_product(self, name, sku, shortcode, barcode, is_hobby=True):
        product = Product.objects.create(
            name=name,
            publisher=self.publisher,
            publisher_sku=sku,
            publisher_short_sku=shortcode,
            barcode=barcode,
        )
        product.categories.add(self.hobby_category if is_hobby else self.other_category)
        return product

    def create_product_in_category(self, name, sku, shortcode, barcode, category):
        product = self.create_product(name, sku, shortcode, barcode, is_hobby=False)
        product.categories.set([category])
        return product

    def create_inventory(self, product, quantity):
        return InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(5, "USD"),
            default_price=Money(5, "USD"),
            current_inventory=quantity,
        )

    def create_sale(self, inventory_item, quantity, date_submitted, status=Cart.PAID, cancelled=False):
        cart = Cart.objects.create(
            site=self.site,
            status=status,
            date_submitted=date_submitted,
        )
        return CheckoutLine.objects.create(cart=cart, item=inventory_item, quantity=quantity, cancelled=cancelled)

    def run_report(self):
        command = Command()
        command.stdout = io.StringIO()
        with patch("intake.management.commands.GWPaintSalesReport.email_report") as email_report:
            command.handle(
                trade_workbook=str(self.trade_path),
                tone_pro_workbook=str(self.tone_path),
                output=str(self.output_path),
            )
        email_report.assert_called_once_with(
            "GW paint sales and inventory by shortcode", [str(self.output_path)]
        )
        with self.output_path.open(newline="", encoding="utf-8") as report_file:
            return list(csv.DictReader(report_file))

    def test_merges_duplicate_shortcodes_and_aggregates_sales_and_inventory(self):
        first = self.create_product("Citadel Base Paint", "99189950001", "AB12", "100000000001")
        second = self.create_product("Tone Pro Paint", "TP-02", "AB12", "200000000002")
        first_inventory = self.create_inventory(first, 5)
        self.create_inventory(first, 7)
        second_inventory = self.create_inventory(second, 10)

        now = timezone.now()
        self.create_sale(first_inventory, 2, now - datetime.timedelta(days=10))
        self.create_sale(first_inventory, 3, now - datetime.timedelta(days=200), status=Cart.SUBMITTED)
        self.create_sale(second_inventory, 4, now - datetime.timedelta(days=20))
        self.create_sale(second_inventory, 50, now - datetime.timedelta(days=5), cancelled=True)
        self.create_sale(second_inventory, 70, now - datetime.timedelta(days=5), status=Cart.CANCELLED)
        self.create_sale(second_inventory, 90, now - datetime.timedelta(days=366))

        self.write_workbooks(
            [{"Product": "99189950001", "Short Code": "AB12", "Description": "Citadel Colour Base", "Barcode": "100000000001"}],
            [{"SSC": "AB12", "Product Description": "Tone Pro Red", "SKU": "TP-02", "Individual Barcode": "200000000002"},
             {"SSC": "AB12", "Product Description": "Tone Pro Red duplicate", "SKU": "TP-02", "Individual Barcode": "200000000002"}],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Short_Code"], "AB12")
        self.assertEqual(rows[0]["Product_Count"], "2")
        self.assertNotIn("Product_IDs", rows[0])
        shop_link_fields = [field for field in rows[0] if field.startswith("Shop_Manage_Link_")]
        self.assertEqual(shop_link_fields, ["Shop_Manage_Link_1", "Shop_Manage_Link_2"])
        products_by_name = sorted([first, second], key=lambda product: (product.name.lower(), product.id))
        expected_links = []
        for product in products_by_name:
            manage_path = reverse(
                "manage_product",
                kwargs={"partner_slug": self.partner.slug, "product_slug": product.slug},
            )
            expected_links.append(f'=hyperlink("https://{self.site.domain}{manage_path}","{product.name}")')
        self.assertEqual(
            [rows[0][field] for field in shop_link_fields],
            expected_links,
        )
        self.assertEqual(list(rows[0])[-2:], shop_link_fields)
        self.assertEqual(rows[0]["Sales_Last_12_Months"], "9")
        self.assertEqual(rows[0]["Current_Inventory"], "22")
        self.assertEqual(rows[0]["Sources"], "Tone Pro | Trade Range - Sept 2026 - Wk4")
        self.assertEqual(rows[0]["Source_Short_Codes"], "AB12")
        self.assertEqual(
            rows[0]["Source_Identifiers"],
            "Tone Pro: sku=TP-02, barcode=200000000002 | "
            "Trade Range - Sept 2026 - Wk4: code=99189950001, barcode=100000000001",
        )
        self.assertEqual(
            rows[0]["Source_Descriptions"],
            "Citadel Colour Base | Tone Pro Red | Tone Pro Red duplicate",
        )
        self.assertEqual(rows[0]["Exception_Flag"], "")

    def test_groups_shortcode_less_products_under_their_shared_source_shortcode(self):
        first = self.create_product("Paint Alpha", "99189950045", None, "100000000045")
        second = self.create_product("Paint Beta", "99189950046", None, "100000000046")
        first_inventory = self.create_inventory(first, 5)
        second_inventory = self.create_inventory(second, 7)
        now = timezone.now()
        self.create_sale(first_inventory, 2, now - datetime.timedelta(days=10))
        self.create_sale(second_inventory, 3, now - datetime.timedelta(days=20))

        self.write_workbooks(
            [
                {
                    "Product": first.publisher_sku,
                    "Short Code": "21-45",
                    "Description": "Citadel Colour: Paint Alpha (12ml)",
                    "Barcode": first.barcode,
                },
                {
                    "Product": second.publisher_sku,
                    "Short Code": "21-45",
                    "Description": "Citadel Colour: Paint Beta (12ml)",
                    "Barcode": second.barcode,
                },
                {
                    "Product": first.publisher_sku,
                    "Short Code": "21-45",
                    "Description": "Citadel Colour: Paint Alpha (12ml)",
                    "Barcode": first.barcode,
                },
            ],
            [],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Short_Code"], "21-45")
        self.assertEqual(rows[0]["Source_Short_Codes"], "21-45")
        self.assertEqual(rows[0]["Product_Count"], "2")
        self.assertEqual(rows[0]["Product_Names"], "Paint Alpha | Paint Beta")
        self.assertEqual(rows[0]["Sales_Last_12_Months"], "5")
        self.assertEqual(rows[0]["Current_Inventory"], "12")
        self.assertIn("MISSING_SHORT_CODE", rows[0]["Exception_Flag"])

    def test_shortcode_less_source_metadata_joins_a_known_code_group(self):
        product = self.create_product("Paint Gamma", "99189950047", None, "100000000047")
        self.write_workbooks(
            [
                {
                    "Product": product.publisher_sku,
                    "Short Code": None,
                    "Description": "Trade description",
                    "Barcode": product.barcode,
                }
            ],
            [
                {
                    "SSC": "21-45",
                    "Product Description": "Tone Pro description",
                    "SKU": product.publisher_sku,
                    "Individual Barcode": product.barcode,
                }
            ],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Short_Code"], "21-45")
        self.assertEqual(rows[0]["Product_Count"], "1")
        self.assertEqual(rows[0]["Product_Names"], product.name)
        self.assertEqual(rows[0]["Sources"], "Tone Pro | Trade Range - Sept 2026 - Wk4")
        self.assertEqual(rows[0]["Source_Descriptions"], "Tone Pro description | Trade description")
        self.assertIn("MISSING_SHORT_CODE", rows[0]["Exception_Flag"])

    def test_matches_paint_names_from_trade_and_tone_pro_descriptions(self):
        trade_product = self.create_product("Caliban Green", "CATALOG-TRADE", "NAME01", "100000000031")
        tone_product = self.create_product("Mephiston Red", "CATALOG-TONE", "NAME01", "100000000032")
        self.write_workbooks(
            [
                {
                    "Product": "99189950031",
                    "Short Code": None,
                    "Description": "Citadel Colour: Caliban Green (12ml)",
                    "Barcode": "900000000031",
                }
            ],
            [
                {
                    "SSC": None,
                    "Product Description": "Citadel Colour: MEPHISTON RED (12ml)",
                    "SKU": "UNKNOWN-TONE",
                    "Individual Barcode": "900000000032",
                }
            ],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Short_Code"], "NAME01")
        self.assertEqual(rows[0]["Product_Count"], "2")
        self.assertEqual(rows[0]["Product_Names"], f"{trade_product.name} | {tone_product.name}")
        self.assertEqual(rows[0]["Sources"], "Tone Pro | Trade Range - Sept 2026 - Wk4")

    def test_incidental_air_does_not_split_products_sharing_a_shortcode(self):
        fair_product = self.create_product("Fair Paint", "FAIR-SKU", "FAIR01", "100000000043")
        base_product = self.create_product("Base Paint", "BASE-SKU", "FAIR01", "100000000044")
        fair_inventory = self.create_inventory(fair_product, 5)
        base_inventory = self.create_inventory(base_product, 7)

        now = timezone.now()
        self.create_sale(fair_inventory, 2, now - datetime.timedelta(days=10))
        self.create_sale(base_inventory, 3, now - datetime.timedelta(days=20))
        self.write_workbooks(
            [
                {
                    "Product": "99189950043",
                    "Short Code": None,
                    "Description": "Citadel Colour: Fair Paint (12ml)",
                    "Barcode": fair_product.barcode,
                }
            ],
            [],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Short_Code"], "FAIR01")
        self.assertEqual(rows[0]["Product_Count"], "2")
        self.assertEqual(rows[0]["Product_Names"], "Base Paint | Fair Paint")
        self.assertEqual(rows[0]["Sales_Last_12_Months"], "5")
        self.assertEqual(rows[0]["Current_Inventory"], "12")
        shop_link_fields = [field for field in rows[0] if field.startswith("Shop_Manage_Link_")]
        self.assertEqual(shop_link_fields, ["Shop_Manage_Link_1", "Shop_Manage_Link_2"])
        products_by_name = sorted([fair_product, base_product], key=lambda product: (product.name.lower(), product.id))
        expected_links = []
        for product in products_by_name:
            manage_path = reverse(
                "manage_product",
                kwargs={"partner_slug": self.partner.slug, "product_slug": product.slug},
            )
            expected_links.append(f'=hyperlink("https://{self.site.domain}{manage_path}","{product.name}")')
        self.assertEqual(
            [rows[0][field] for field in shop_link_fields],
            expected_links,
        )

    def test_air_description_filters_identifier_matches_and_shortcode_expansion(self):
        air_product = self.create_product("Air Paint", "AIR-SKU", "SHARED", "100000000041")
        regular_product = self.create_product("Base Paint", "BASE-SKU", "SHARED", "100000000042")

        self.write_workbooks(
            [
                {
                    "Product": "99189950041",
                    "Short Code": None,
                    "Description": "Citadel Colour: aIr Paint (12ml)",
                    "Barcode": regular_product.barcode,
                }
            ],
            [],
        )
        air_rows = self.run_report()
        self.assertEqual(len(air_rows), 1)
        self.assertEqual(air_rows[0]["Product_Count"], "2")
        self.assertEqual(air_rows[0]["Product_Names"], "Air Paint | Base Paint")

        self.write_workbooks(
            [
                {
                    "Product": "99189950042",
                    "Short Code": None,
                    "Description": "Citadel Colour: Base Paint (12ml)",
                    "Barcode": air_product.barcode,
                }
            ],
            [],
        )
        regular_rows = self.run_report()
        self.assertEqual(len(regular_rows), 1)
        self.assertEqual(regular_rows[0]["Product_Count"], "2")
        self.assertEqual(regular_rows[0]["Product_Names"], "Air Paint | Base Paint")

        self.write_workbooks(
            [
                {
                    "Product": "99189950043",
                    "Short Code": None,
                    "Description": "Citadel Colour: Base Paint (12ml)",
                    "Barcode": air_product.barcode,
                }
            ],
            [
                {
                    "SSC": None,
                    "Product Description": "Citadel Colour: Air Paint (12ml)",
                    "SKU": "UNKNOWN-AIR",
                    "Individual Barcode": regular_product.barcode,
                }
            ],
        )
        mixed_rows = self.run_report()
        self.assertEqual(len(mixed_rows), 1)
        self.assertEqual(mixed_rows[0]["Product_Count"], "2")
        self.assertEqual(mixed_rows[0]["Product_Names"], "Air Paint | Base Paint")

    def test_air_name_classification_uses_word_boundaries(self):
        for name in ("air", "Citadel Colour: aIr Paint", "Citadel-Air", "Airbrush", "Citadel/Airbrush Paint"):
            with self.subTest(name=name):
                self.assertTrue(_is_air_name(name))

        for name in ("Fair Paint", "Hair Paint", "Chair Paint", "Airy Paint", "Airbrushes Paint"):
            with self.subTest(name=name):
                self.assertFalse(_is_air_name(name))

    def test_flags_products_without_shortcodes_and_unmatched_trade_rows(self):
        missing_code_product = self.create_product("Unlinked GW Paint", "99189950009", None, "900000000009")
        inventory = self.create_inventory(missing_code_product, 3)
        self.create_sale(inventory, 2, timezone.now() - datetime.timedelta(days=1))

        self.write_workbooks(
            [
                {"Product": "99189950009", "Short Code": "UNLINKED", "Description": "Citadel Paint", "Barcode": "900000000009"},
                {"Product": "99189950010", "Short Code": None, "Description": "Citadel Paint", "Barcode": "900000000010"},
                {"Product": "99129915011", "Short Code": None, "Description": "Citadel Paint Brush", "Barcode": "900000000011"},
            ],
            [{"SSC": None, "Product Description": "Tone Pro no code", "SKU": "UNKNOWN", "Individual Barcode": "800000000008"}],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 3)
        missing_code_row = next(row for row in rows if row["Short_Code"] == "UNLINKED")
        unmatched_rows = [row for row in rows if "NO_CATALOG_PRODUCT_MATCH" in row["Exception_Flag"]]
        self.assertEqual(missing_code_row["Product_Names"], "Unlinked GW Paint")
        self.assertEqual(missing_code_row["Sales_Last_12_Months"], "2")
        self.assertEqual(missing_code_row["Current_Inventory"], "3")
        self.assertEqual(missing_code_row["Source_Short_Codes"], "UNLINKED")
        self.assertEqual(missing_code_row["Source_Descriptions"], "Citadel Paint")
        self.assertIn("MISSING_SHORT_CODE", missing_code_row["Exception_Flag"])
        unlinked_code_row = next(row for row in rows if row["Short_Code"] == "UNLINKED")
        self.assertEqual(unlinked_code_row["Source_Short_Codes"], "UNLINKED")
        self.assertEqual(unlinked_code_row["Product_Count"], "1")
        self.assertEqual(len(unmatched_rows), 2)
        self.assertTrue(all(row["Product_Count"] == "0" for row in unmatched_rows))
        self.assertTrue(all("NO_CATALOG_PRODUCT_MATCH" in row["Exception_Flag"] for row in unmatched_rows))
        self.assertTrue(any("99189950010" in row["Source_Identifiers"] for row in unmatched_rows))
        self.assertEqual({row["Source_Descriptions"] for row in unmatched_rows}, {"Citadel Paint", "Tone Pro no code"})
        self.assertTrue(all("description=" not in row["Source_Identifiers"] for row in rows))
        self.assertTrue(all("shortcode=" not in row["Source_Identifiers"] for row in rows))

    def test_blank_descriptions_and_identifier_fallback_are_kept_separate(self):
        product = self.create_product("Catalog paint without description", "99189950012", "BLANK12", "900000000012")
        self.write_workbooks(
            [{"Product": "99189950012", "Short Code": None, "Description": None, "Barcode": None}],
            [{"SSC": None, "Product Description": None, "SKU": None, "Individual Barcode": None, "Notes": "keep row"}],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["Source_Descriptions"] == "" for row in rows))
        tone_row = next(row for row in rows if row["Sources"] == "Tone Pro")
        trade_row = next(row for row in rows if row["Sources"] == "Trade Range - Sept 2026 - Wk4")
        self.assertEqual(tone_row["Source_Identifiers"], "Tone Pro: row=2")
        self.assertEqual(tone_row["Source_Short_Codes"], "")
        self.assertEqual(trade_row["Source_Identifiers"], "Trade Range - Sept 2026 - Wk4: code=99189950012")
        self.assertEqual(trade_row["Product_Names"], product.name)

    def test_conflicting_source_and_catalog_shortcodes_are_separate(self):
        product = self.create_product("Catalog paint", "99189950020", "CATALOG20", "900000000020")
        self.write_workbooks(
            [
                {"Product": product.publisher_sku, "Short Code": "SOURCE20", "Description": "Citadel Paint", "Barcode": product.barcode},
                {"Product": "99189950021", "Short Code": "MISSING21", "Description": "Citadel Paint", "Barcode": "900000000021"},
            ],
            [],
        )

        rows = self.run_report()

        catalog_row = next(row for row in rows if row["Short_Code"] == "CATALOG20")
        source_row = next(row for row in rows if row["Short_Code"] == "SOURCE20")
        unmatched_row = next(row for row in rows if row["Short_Code"] == "MISSING21")
        self.assertEqual(catalog_row["Source_Short_Codes"], "SOURCE20")
        self.assertEqual(catalog_row["Product_Names"], "Catalog paint")
        self.assertNotIn("shortcode=", catalog_row["Source_Identifiers"])
        self.assertEqual(source_row["Source_Short_Codes"], "SOURCE20")
        self.assertEqual(source_row["Product_Count"], "0")
        self.assertEqual(unmatched_row["Source_Short_Codes"], "MISSING21")
        self.assertIn("NO_CATALOG_PRODUCT_MATCH", unmatched_row["Exception_Flag"])
        self.assertNotIn("shortcode=", unmatched_row["Source_Identifiers"])

    def test_shortcode_only_source_is_reported_in_its_own_column(self):
        self.write_workbooks(
            [],
            [{"SSC": "ONLY30", "Product Description": None, "SKU": None, "Individual Barcode": None}],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Source_Short_Codes"], "ONLY30")
        self.assertEqual(rows[0]["Source_Identifiers"], "Tone Pro: row=2")
        self.assertIn("NO_CATALOG_PRODUCT_MATCH", rows[0]["Exception_Flag"])

    def test_non_hobby_products_do_not_match_by_sku_or_name(self):
        self.create_product("Other SKU Paint", "OTHER-SKU", "OUTSKU", "900000000051", is_hobby=False)
        self.create_product("Other Name Paint", "OTHER-NAME", "OUTNAME", "900000000052", is_hobby=False)
        other_publisher = Publisher.objects.create(name="Other Paint Publisher")
        other_barcode_product = Product.objects.create(
            name="Other Barcode Paint",
            publisher=other_publisher,
            publisher_sku="OTHER-BARCODE-SKU",
            publisher_short_sku="OUTBAR",
            barcode="900000000053",
        )
        other_barcode_product.categories.add(self.other_category)
        self.write_workbooks(
            [
                {
                    "Product": "OTHER-SKU",
                    "Short Code": "OUTSKU",
                    "Description": "Citadel Paint",
                    "Barcode": "800000000051",
                },
                {
                    "Product": "99189950052",
                    "Short Code": "OUTNAME",
                    "Description": "Citadel Colour: Other Name Paint (12ml)",
                    "Barcode": "800000000052",
                },
            ],
            [
                {
                    "SSC": "OUTBAR",
                    "Product Description": "Other Publisher Paint",
                    "SKU": "OTHER-BARCODE-SKU",
                    "Individual Barcode": other_barcode_product.barcode,
                }
            ],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["Product_Count"] == "0" for row in rows))
        self.assertTrue(all(row["Product_Names"] == "" for row in rows))
        self.assertTrue(all("NO_CATALOG_PRODUCT_MATCH" in row["Exception_Flag"] for row in rows))

    def test_tone_pro_matches_hobby_products_but_excludes_non_hobby_products(self):
        hobby_product = self.create_product("Hobby Tone Pro Paint", "TONE-HOBBY", "TONE01", "900000000054")
        other_product = self.create_product(
            "Other Tone Pro Paint", "TONE-OTHER", "TONE02", "900000000055", is_hobby=False
        )
        self.write_workbooks(
            [],
            [{
                "SSC": None,
                "Product Description": "Citadel Colour: Hobby Tone Pro Paint (12ml)",
                "SKU": None,
                "Individual Barcode": other_product.barcode,
            }],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Product_Count"], "1")
        self.assertEqual(rows[0]["Short_Code"], "TONE01")
        self.assertEqual(rows[0]["Product_Names"], hobby_product.name)
        self.assertNotIn("NO_CATALOG_PRODUCT_MATCH", rows[0]["Exception_Flag"])

    def test_shortcode_expansion_excludes_non_hobby_products_from_metrics(self):
        hobby_product = self.create_product("Hobby Paint", "99189950061", "MIXED61", "900000000061")
        other_product = self.create_product("Other Paint", "OTHER-61", "MIXED61", "900000000062", is_hobby=False)
        hobby_inventory = self.create_inventory(hobby_product, 5)
        other_inventory = self.create_inventory(other_product, 11)
        now = timezone.now()
        self.create_sale(hobby_inventory, 2, now - datetime.timedelta(days=1))
        self.create_sale(other_inventory, 7, now - datetime.timedelta(days=1))
        self.write_workbooks(
            [
                {
                    "Product": hobby_product.publisher_sku,
                    "Short Code": "MIXED61",
                    "Description": "Citadel Paint",
                    "Barcode": hobby_product.barcode,
                }
            ],
            [],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Product_Count"], "1")
        self.assertEqual(rows[0]["Product_Names"], hobby_product.name)
        self.assertEqual(rows[0]["Sales_Last_12_Months"], "2")
        self.assertEqual(rows[0]["Current_Inventory"], "5")

    def test_descendant_categories_match_but_ancestors_siblings_and_other_trees_do_not(self):
        grandparent = Category.objects.create(name="Paint Catalog")
        parent = Category.objects.create(name="Paints", parent=grandparent)
        self.hobby_category.parent = parent
        self.hobby_category.save()
        child = Category.objects.create(name="Hobby Paint Child", parent=self.hobby_category)
        grandchild = Category.objects.create(name="Hobby Paint Grandchild", parent=child)
        sibling = Category.objects.create(name="Paint Sibling", parent=parent)

        parent_product = self.create_product_in_category(
            "Parent Paint", "PARENT-81", "PARENT81", "900000000081", parent
        )
        grandparent_product = self.create_product_in_category(
            "Grandparent Paint", "GRAND-82", "GRAND82", "900000000082", grandparent
        )
        child_product = self.create_product_in_category(
            "Child Paint", "CHILD-83", "CHILD83", "900000000083", child
        )
        grandchild_product = self.create_product_in_category(
            "Grandchild Paint", "GRANDCHILD-84", "GCHILD84", "900000000084", grandchild
        )
        sibling_product = self.create_product_in_category(
            "Sibling Paint", "SIBLING-85", "SIBLING85", "900000000085", sibling
        )
        unrelated_product = self.create_product_in_category(
            "Unrelated Paint", "UNRELATED-86", "UNREL86", "900000000086", self.other_category
        )
        products = [
            parent_product,
            grandparent_product,
            child_product,
            grandchild_product,
            sibling_product,
            unrelated_product,
        ]
        self.write_workbooks(
            [
                {
                    "Product": product.publisher_sku,
                    "Short Code": product.publisher_short_sku,
                    "Description": "Citadel Paint",
                    "Barcode": f"8000000000{index:02d}",
                }
                for index, product in enumerate(products, start=81)
            ],
            [],
        )

        rows = {row["Short_Code"]: row for row in self.run_report()}

        for shortcode, product in (("CHILD83", child_product), ("GCHILD84", grandchild_product)):
            self.assertEqual(rows[shortcode]["Product_Count"], "1")
            self.assertEqual(rows[shortcode]["Product_Names"], product.name)
        for shortcode in ("PARENT81", "GRAND82", "SIBLING85", "UNREL86"):
            self.assertEqual(rows[shortcode]["Product_Count"], "0")
            self.assertIn("NO_CATALOG_PRODUCT_MATCH", rows[shortcode]["Exception_Flag"])

    def test_multiple_hobby_trees_expand_descendant_products_once_and_aggregate_metrics(self):
        first_parent = Category.objects.create(name="First Paints")
        self.hobby_category.parent = first_parent
        self.hobby_category.save()

        second_grandparent = Category.objects.create(name="Second Catalog")
        second_parent = Category.objects.create(name="Second Paints", parent=second_grandparent)
        second_hobby_category = Category.objects.create(name="Hobby Products", parent=second_parent)
        second_child = Category.objects.create(name="Second Hobby Child", parent=second_hobby_category)

        direct_product = self.create_product_in_category(
            "Direct Paint", "DIRECT-87", "MIXED87", "900000000087", self.hobby_category
        )
        direct_product.categories.add(second_child)
        child_product = self.create_product_in_category(
            "Child Paint", "CHILD-88", "MIXED87", "900000000088", second_child
        )
        ancestor_product = self.create_product_in_category(
            "Ancestor Paint", "ANCESTOR-89", "MIXED87", "900000000089", second_parent
        )
        unrelated_product = self.create_product_in_category(
            "Unrelated Paint", "UNRELATED-90", "MIXED87", "900000000090", self.other_category
        )

        direct_inventory = self.create_inventory(direct_product, 5)
        ancestor_inventory = self.create_inventory(ancestor_product, 7)
        child_inventory = self.create_inventory(child_product, 11)
        unrelated_inventory = self.create_inventory(unrelated_product, 13)
        now = timezone.now()
        self.create_sale(direct_inventory, 2, now - datetime.timedelta(days=1))
        self.create_sale(ancestor_inventory, 3, now - datetime.timedelta(days=1))
        self.create_sale(child_inventory, 17, now - datetime.timedelta(days=1))
        self.create_sale(unrelated_inventory, 19, now - datetime.timedelta(days=1))
        self.write_workbooks(
            [
                {
                    "Product": direct_product.publisher_sku,
                    "Short Code": "MIXED87",
                    "Description": "Citadel Paint",
                    "Barcode": direct_product.barcode,
                }
            ],
            [],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Product_Count"], "2")
        self.assertEqual(rows[0]["Product_Names"], "Child Paint | Direct Paint")
        self.assertEqual(rows[0]["Sales_Last_12_Months"], "19")
        self.assertEqual(rows[0]["Current_Inventory"], "16")

    def test_missing_hobby_category_keeps_source_unmatched(self):
        product = self.create_product("Paint Without Category", "99189950071", "NOHOBBY", "900000000071")
        self.hobby_category.delete()
        self.write_workbooks(
            [
                {
                    "Product": product.publisher_sku,
                    "Short Code": "NOHOBBY",
                    "Description": "Citadel Paint",
                    "Barcode": product.barcode,
                }
            ],
            [],
        )

        rows = self.run_report()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Product_Count"], "0")
        self.assertIn("NO_CATALOG_PRODUCT_MATCH", rows[0]["Exception_Flag"])
        self.assertFalse(Category.objects.filter(name="Hobby Products").exists())

    def test_rejects_workbooks_with_missing_required_columns(self):
        pandas.DataFrame([{"Code": "1"}]).to_excel(self.trade_path, index=False, sheet_name="USA")
        with pandas.ExcelWriter(self.tone_path) as writer:
            pandas.DataFrame(
                [{"SSC": "AB12", "Product Description": "Tone Pro Red", "SKU": "TP-02", "Individual Barcode": "200"}]
            ).to_excel(writer, index=False, sheet_name="Paint")

        with self.assertRaisesMessage(CommandError, "Trade Range - Sept 2026 - Wk4 workbook is missing the required column"):
            Command().handle(
                trade_workbook=str(self.trade_path),
                tone_pro_workbook=str(self.tone_path),
                output=str(self.output_path),
            )

    def test_default_trade_workbook_is_week_four_range(self):
        self.assertEqual(TRADE_WORKBOOK, Path("intake/inventories/Trade Range - Sept 2026 - Wk4.xlsx"))