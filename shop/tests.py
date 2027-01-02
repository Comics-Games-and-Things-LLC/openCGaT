import datetime
from types import SimpleNamespace
from unittest.mock import mock_open, patch

from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.core.management.base import CommandError
from django.forms import CheckboxInput
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from djmoney.money import Money

from checkout.models import Cart, CheckoutLine
from digitalitems.forms import AddEditDigital
from partner.models import Partner
from shop.forms import AddInventoryItemForm, AddMTOItemForm, BulkEditItemsForm, FiltersForm, ProductsForm
from shop.management.commands.get_top_selling_items import get_days_in_stock, get_reporting_period
from shop.models import Product, InventoryItem, InventoryLog, Publisher
from shop.sales_metrics import get_product_reporting_period
from intake.models import Distributor, DistributorInventoryFile, DistributorInventoryLine, DistItem
from shop.views import manage_product_list, product_list
from shop.views_api import item_list_filter


class ItemCreationFormTests(SimpleTestCase):

    def test_shipping_fee_exemption_is_available_for_physical_items_only(self):
        inventory_form = AddInventoryItemForm(partner=None, product=None)
        mto_form = AddMTOItemForm()
        digital_form = AddEditDigital(partner=SimpleNamespace(default_download_all=False))

        for form in (inventory_form, mto_form):
            self.assertIn('shipping_fee_exempt', form.fields)
            self.assertEqual(form.fields['shipping_fee_exempt'].label, 'Exempt from shipping fee')
            self.assertIsInstance(form.fields['shipping_fee_exempt'].widget, CheckboxInput)

        self.assertNotIn('shipping_fee_exempt', digital_form.fields)


class ProductSlugTests(TestCase):

    def test_new_product_has_no_previous_slugs(self):
        product = Product.objects.create(name="New Product")

        self.assertFalse(product.previous_slugs.exists())

    def test_rename_saves_previous_slug(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Renamed Product"
        product.save()

        self.assertEqual(product.slug, "renamed-product")
        self.assertEqual(list(product.previous_slugs.values_list('slug', flat=True)), ['original-product'])

    def test_unchanged_save_does_not_duplicate_previous_slug(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Renamed Product"
        product.save()
        product.save()

        self.assertEqual(product.previous_slugs.count(), 1)

    def test_all_distinct_previous_slugs_are_preserved(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Renamed Product"
        product.save()
        product.name = "Final Product"
        product.save()
        product.name = "Renamed Product"
        product.save()

        self.assertCountEqual(
            product.previous_slugs.values_list('slug', flat=True),
            ['original-product', 'renamed-product', 'final-product'],
        )

    def test_name_only_update_fields_saves_slug_history(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Renamed Product"
        product.save(update_fields=["name"])
        product.refresh_from_db()

        self.assertEqual(product.slug, "renamed-product")
        self.assertTrue(product.previous_slugs.filter(slug="original-product").exists())

    def test_unrelated_update_fields_does_not_change_slug_history(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Unsaved Name"
        product.page_is_template = True
        product.save(update_fields=["page_is_template"])
        product.refresh_from_db()

        self.assertEqual(product.name, "Original Product")
        self.assertEqual(product.slug, "original-product")
        self.assertFalse(product.previous_slugs.exists())

    def test_copy_style_new_save_does_not_inherit_previous_slug(self):
        product = Product.objects.create(name="Original Product")
        product.name = "Renamed Product"
        product.save()
        product.pk = None
        product.name = "Copied Product"
        product.save()

        self.assertEqual(product.slug, "copied-product")
        self.assertFalse(product.previous_slugs.exists())


class ProductSlugRedirectTests(TestCase):

    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="product-admin", password="password")
        self.other_user = User.objects.create_user(username="other-user", password="password")
        self.partner = Partner.objects.create(name="Slug Test Partner")
        self.partner.administrators.add(self.user)

    def create_visible_product(self, name):
        product = Product.objects.create(
            name=name,
            partner=self.partner,
            release_date=datetime.date.today(),
            visible_on_release=True,
            page_is_draft=False,
        )
        InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        return product

    def test_public_previous_slug_redirects_permanently_and_keeps_query_string(self):
        product = self.create_visible_product("Original Public Product")
        old_slug = product.slug
        product.name = "Renamed Public Product"
        product.save()

        response = self.client.get(reverse("product_detail", kwargs={"product_slug": old_slug}) + "?source=old")

        expected_url = reverse("product_detail", kwargs={"product_slug": product.slug}) + "?source=old"
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], expected_url)

    def test_management_previous_slug_redirects_to_canonical_management_page(self):
        product = self.create_visible_product("Original Managed Product")
        old_slug = product.slug
        product.name = "Renamed Managed Product"
        product.save()
        self.client.force_login(self.user)

        response = self.client.get(reverse("manage_product", kwargs={
            "partner_slug": self.partner.slug,
            "product_slug": old_slug,
        }))

        expected_url = reverse("manage_product", kwargs={
            "partner_slug": self.partner.slug,
            "product_slug": product.slug,
        })
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], expected_url)

    def test_management_previous_slug_still_checks_partner_permissions(self):
        product = self.create_visible_product("Original Protected Product")
        old_slug = product.slug
        product.name = "Renamed Protected Product"
        product.save()
        self.client.force_login(self.other_user)

        response = self.client.get(reverse("manage_product", kwargs={
            "partner_slug": self.partner.slug,
            "product_slug": old_slug,
        }))

        self.assertEqual(response.status_code, 403)

    def test_current_slug_takes_precedence_over_another_products_previous_slug(self):
        old_product = self.create_visible_product("Reused Product Name")
        old_slug = old_product.slug
        old_product.name = "Renamed Reused Product"
        old_product.save()
        current_product = self.create_visible_product("Reused Product Name")

        response = self.client.get(reverse("product_detail", kwargs={"product_slug": old_slug}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["product"], current_product)

    def test_duplicate_previous_slugs_resolve_to_lowest_product_id(self):
        first_product = self.create_visible_product("Shared Historical Slug")
        first_product.name = "First Renamed Product"
        first_product.save()
        second_product = self.create_visible_product("Shared Historical Slug")
        second_product.name = "Second Renamed Product"
        second_product.save()

        response = self.client.get(reverse("product_detail", kwargs={"product_slug": "shared-historical-slug"}))

        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            reverse("product_detail", kwargs={"product_slug": first_product.slug}),
        )

    def test_unknown_slug_returns_not_found(self):
        response = self.client.get(reverse("product_detail", kwargs={"product_slug": "not-a-product"}))

        self.assertEqual(response.status_code, 404)

    def test_previous_slug_resolves_on_non_detail_product_endpoint(self):
        product = self.create_visible_product("Original Endpoint Product")
        old_slug = product.slug
        product.name = "Renamed Endpoint Product"
        product.save()
        self.client.force_login(self.user)

        response = self.client.get(reverse("why_visible", kwargs={
            "partner_slug": self.partner.slug,
            "product_slug": old_slug,
        }))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"reason": product.visibility_reason})

    def test_hidden_product_previous_slug_does_not_redirect(self):
        product = Product.objects.create(name="Hidden Original Product")
        old_slug = product.slug
        product.name = "Hidden Renamed Product"
        product.save()

        response = self.client.get(reverse("product_detail", kwargs={"product_slug": old_slug}))

        self.assertEqual(response.status_code, 403)


class StatusTestCases(TestCase):

    @staticmethod
    def create_base_product():
        site, _ = Site.objects.get_or_create(name="Test site")
        partner, _ = Partner.objects.get_or_create(name="Test Partner")
        product = Product.objects.create(name=f"Test Product - {datetime.datetime.now()}",
                                         release_date=datetime.date.today(),
                                         visible_on_release=True,
                                         purchasable_on_release=True,
                                         preorder_or_secondary_release_date=datetime.date.today(),
                                         visible_on_preorder_secondary=True,
                                         purchasable_on_preorder_secondary=True,
                                         page_is_draft=False,
                                         )
        product.save()
        item = InventoryItem.objects.create(product=product, partner=partner,
                                            price=Money(5, "USD"),
                                            default_price=Money(5, "USD"),
                                            )
        cart = Cart.objects.create(site=site, email="Test@comicsgamesandthings.com", status=Cart.OPEN)
        cart.delivery_method = cart.PICKUP_ALL
        line, _ = cart.add(item)
        return product, item, line

    def test_status_preorder_allocated(self):
        # Arrange
        product, item, line = self.create_base_product()
        product.release_date = datetime.date.today() + datetime.timedelta(days=1)
        product.save()
        item.preallocated = True
        item.preallocated_inventory = 1
        item.save()

        # Assert
        button_status = item.button_status()
        self.assertEqual(button_status["text"], "Preorder")
        self.assertEqual(button_status["enabled"], True)

        self.assertEqual(line.status_text, "Preorder")

        # Act
        line.cart.submit()

        # Assert
        self.assertEqual(line.status_text, "Submitted", "Text after submit")

    def test_status_preorder_underallocated(self):
        # Arrange
        product, item, line = self.create_base_product()
        product.release_date = datetime.date.today() + datetime.timedelta(days=1)
        product.save()
        item.preallocated = True
        item.preallocated_inventory = 1
        item.save()

        line.quantity = 2
        line.save()

        # Assert
        button_status = item.button_status()
        self.assertEqual(button_status["text"], "Preorder")
        self.assertEqual(button_status["enabled"], True)

        self.assertEqual(line.status_text, "1 preallocated \n1 will be preordered")

        # Act
        line.cart.submit()

        # Assert
        self.assertEqual(line.status_text, "Submitted", "Text after submit")

    def test_status_preorder_no_allocation(self):
        # Arrange
        product, item, line = self.create_base_product()
        product.release_date = datetime.date.today() + datetime.timedelta(days=1)
        product.save()
        item.preallocated = True
        item.preallocated_inventory = 0
        item.save()

        line.quantity = 1
        line.save()

        # Assert
        button_status = item.button_status()
        self.assertEqual(button_status["text"], "Pre-orders Sold Out")
        self.assertEqual(button_status["enabled"], False)

        self.assertEqual(line.status_text, "1 will be preordered")

        # Act
        line.cart.submit()

        # Assert
        self.assertEqual(line.status_text, "Submitted", "Text after submit")


class FilterDistributorStockTest(TestCase):
    def setUp(self):
        self.partner = Partner.objects.create(name="Test Partner", slug="test-partner")
        self.distributor = Distributor.objects.create(dist_name="Hobbytyme", currency='USD')
        self.publisher = Publisher.objects.create(name="Test Publisher")
        self.publisher.available_through_distributors.add(self.distributor)

        self.product_in_stock = Product.objects.create(name="In Stock Product", barcode="12345",
                                                       publisher=self.publisher)
        self.item_in_stock = InventoryItem.objects.create(product=self.product_in_stock, partner=self.partner,
                                                          price=Money(10, "USD"), default_price=Money(10, "USD"))

        self.product_out_of_stock = Product.objects.create(name="Out of Stock Product", barcode="67890",
                                                           publisher=self.publisher)
        self.item_out_of_stock = InventoryItem.objects.create(product=self.product_out_of_stock, partner=self.partner,
                                                              price=Money(10, "USD"), default_price=Money(10, "USD"))

        self.dist_item_in_stock = DistItem.objects.create(distributor=self.distributor, dist_barcode="OTHER1",
                                                          dist_number="D12345", in_stock=True,
                                                          product=self.product_in_stock)
        self.dist_item_out_of_stock = DistItem.objects.create(distributor=self.distributor, dist_barcode="OTHER2",
                                                              dist_number="D67890", in_stock=False,
                                                              product=self.product_out_of_stock)

        self.inventory_file = DistributorInventoryFile.objects.create(distributor=self.distributor,
                                                                      update_date=datetime.datetime.now())
        DistributorInventoryLine.objects.create(inventory_file=self.inventory_file, dist_item=self.dist_item_in_stock,
                                                in_stock=True)
        DistributorInventoryLine.objects.create(inventory_file=self.inventory_file, dist_item=self.dist_item_out_of_stock,
                                                in_stock=False)

    def test_filter_in_stock_at_distributor(self):
        # When filter is off, both items are returned
        items = item_list_filter(managing_partner=self.partner)
        self.assertEqual(items.count(), 2)

        # When filter is on, only the in-stock item is returned
        items = item_list_filter(managing_partner=self.partner, distributor=self.distributor,
                                 in_stock_at_distributor=FiltersForm.CONFIRMED_IN_STOCK)
        self.assertEqual(items.count(), 1)
        self.assertEqual(items.first().product, self.product_in_stock)

    def test_filter_in_stock_at_distributor_default_hobbytyme(self):
        # If no distributor is selected, it should default to Hobbytyme
        items = item_list_filter(managing_partner=self.partner, in_stock_at_distributor=FiltersForm.CONFIRMED_IN_STOCK)
        self.assertEqual(items.count(), 1)
        self.assertEqual(items.first().product, self.product_in_stock)

    def test_filter_in_stock_at_distributor_acd(self):
        acd_distributor = Distributor.objects.create(dist_name="ACD", currency='USD')
        # Note: self.publisher is NOT added to acd_distributor.available_through_distributors

        acd_dist_item_in_stock = DistItem.objects.create(
            distributor=acd_distributor, dist_barcode="12345", dist_number="ACD123", in_stock=True
        )
        acd_dist_item_in_stock.set_product_from_sku()
        self.assertEqual(acd_dist_item_in_stock.product, self.product_in_stock)

        acd_dist_item_out_of_stock = DistItem.objects.create(
            distributor=acd_distributor, dist_barcode="67890", dist_number="ACD678", in_stock=False
        )
        acd_dist_item_out_of_stock.set_product_from_sku()
        self.assertEqual(acd_dist_item_out_of_stock.product, self.product_out_of_stock)

        acd_inventory_file = DistributorInventoryFile.objects.create(
            distributor=acd_distributor, update_date=datetime.datetime.now()
        )
        DistributorInventoryLine.objects.create(
            inventory_file=acd_inventory_file, dist_item=acd_dist_item_in_stock, in_stock=True
        )
        DistributorInventoryLine.objects.create(
            inventory_file=acd_inventory_file, dist_item=acd_dist_item_out_of_stock, in_stock=False
        )

        # When filtering by ACD distributor alone (without in_stock_at_distributor), publisher filter excludes items
        items_dist_only = item_list_filter(
            managing_partner=self.partner,
            distributor=acd_distributor,
        )
        self.assertEqual(items_dist_only.count(), 0)

        # When filtering by ACD distributor and confirmed in stock, publisher availability filter is removed
        items = item_list_filter(
            managing_partner=self.partner,
            distributor=acd_distributor,
            in_stock_at_distributor=FiltersForm.CONFIRMED_IN_STOCK,
        )
        self.assertEqual(items.count(), 1)
        self.assertEqual(items.first().product, self.product_in_stock)

        # When filtering by ACD distributor and in-stock & unknown
        items_unknown = item_list_filter(
            managing_partner=self.partner,
            distributor=acd_distributor,
            in_stock_at_distributor=FiltersForm.IN_STOCK_AND_UNKNOWN,
        )
        self.assertEqual(items_unknown.count(), 1)
        self.assertEqual(items_unknown.first().product, self.product_in_stock)


class ProductDistItemsTemplateTestCase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="admin", password="password")
        self.partner = Partner.objects.create(name="Test Partner", slug="test-partner")
        self.partner.administrators.add(self.user)
        self.distributor = Distributor.objects.create(dist_name="ACD")
        self.client.force_login(self.user)

    def test_manage_product_renders_dist_item_info_template(self):
        product = Product.objects.create(name="Awesome Board Game", slug="awesome-board-game", barcode="123456789012")
        dist_item = DistItem.objects.create(
            distributor=self.distributor,
            dist_number="ABG-001",
            dist_name="Awesome Board Game (Dist)",
            msrp=Money(49.99, "USD"),
            map=Money(39.99, "USD"),
            product=product,
            in_stock=True,
        )

        response = self.client.get(
            reverse("manage_product", kwargs={"partner_slug": self.partner.slug, "product_slug": product.slug})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("dist_items", response.context)
        self.assertIn(dist_item, response.context["dist_items"])
        self.assertContains(response, "Distributor Records:")
        self.assertContains(response, "Awesome Board Game (Dist)")
        self.assertContains(response, "In Stock: Yes")
        self.assertContains(response, "$49.99")

    def test_manage_product_shows_partner_scoped_stock_metrics(self):
        product = Product.objects.create(
            name="Stock Metrics Product",
            slug="stock-metrics-product",
            release_date=datetime.date(2020, 1, 1),
            visible_on_release=True,
            page_is_draft=False,
        )
        item = InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        other_partner = Partner.objects.create(name="Other Partner", slug="other-partner")
        other_item = InventoryItem.objects.create(
            product=product,
            partner=other_partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        period_start = timezone.make_aware(datetime.datetime(2025, 1, 1))
        period_end = timezone.make_aware(datetime.datetime(2025, 1, 3))
        InventoryLog.objects.create(item=item, timestamp=period_start, after_quantity=1)
        InventoryLog.objects.create(item=item, timestamp=timezone.make_aware(datetime.datetime(2025, 1, 2)),
                                    after_quantity=0)
        InventoryLog.objects.create(item=other_item, timestamp=period_start, after_quantity=5)
        site, _ = Site.objects.get_or_create(domain="example.com", defaults={"name": "Test Site"})
        cart = Cart.objects.create(site=site, status=Cart.SUBMITTED, date_submitted=period_start)
        CheckoutLine.objects.create(item=item, cart=cart, quantity=4)
        end_boundary_cart = Cart.objects.create(
            site=site,
            status=Cart.SUBMITTED,
            date_submitted=period_end,
        )
        CheckoutLine.objects.create(item=item, cart=end_boundary_cart, quantity=3)
        other_cart = Cart.objects.create(site=site, status=Cart.SUBMITTED, date_submitted=period_start)
        CheckoutLine.objects.create(item=other_item, cart=other_cart, quantity=20)

        with patch("shop.views.get_product_reporting_period", return_value=(period_start, period_end)):
            response = self.client.get(reverse("manage_product", kwargs={
                "partner_slug": self.partner.slug,
                "product_slug": product.slug,
            }))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stock_metrics_period_start"], period_start)
        self.assertEqual(response.context["stock_metrics_period_end"], period_end)
        self.assertEqual(response.context["days_in_stock"], 1)
        self.assertEqual(response.context["sold_in_period"], 4)
        self.assertEqual(response.context["sales_per_stock_day"], 4)
        self.assertContains(response, "Reporting period:")
        self.assertContains(response, "2025-01-01 00:00:00")
        self.assertContains(response, "2025-01-03 00:00:00")
        self.assertContains(response, "end exclusive")
        self.assertContains(response, "4 sold in period")
        self.assertContains(response, "1.00 days in stock")
        self.assertContains(response, "Sales per in-stock day:")

    def test_manage_product_shows_rolling_last_12_month_stock_metrics(self):
        product = Product.objects.create(
            name="Rolling Stock Metrics Product",
            release_date=datetime.date(2020, 1, 1),
            visible_on_release=True,
            page_is_draft=False,
        )
        item = InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        other_partner = Partner.objects.create(name="Other Rolling Partner", slug="other-rolling-partner")
        other_item = InventoryItem.objects.create(
            product=product,
            partner=other_partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        window_start = timezone.make_aware(datetime.datetime(2025, 1, 1))
        now = timezone.make_aware(datetime.datetime(2026, 1, 1))
        InventoryLog.objects.create(
            item=item,
            timestamp=timezone.make_aware(datetime.datetime(2024, 12, 31)),
            after_quantity=1,
        )
        InventoryLog.objects.create(
            item=item,
            timestamp=timezone.make_aware(datetime.datetime(2025, 1, 2)),
            after_quantity=0,
        )

        site, _ = Site.objects.get_or_create(domain="example.com", defaults={"name": "Test Site"})
        included_cart = Cart.objects.create(site=site, status=Cart.SUBMITTED, date_submitted=window_start)
        CheckoutLine.objects.create(item=item, cart=included_cart, quantity=4)
        before_window_cart = Cart.objects.create(
            site=site,
            status=Cart.SUBMITTED,
            date_submitted=window_start - datetime.timedelta(microseconds=1),
        )
        CheckoutLine.objects.create(item=item, cart=before_window_cart, quantity=3)
        end_boundary_cart = Cart.objects.create(site=site, status=Cart.SUBMITTED, date_submitted=now)
        CheckoutLine.objects.create(item=item, cart=end_boundary_cart, quantity=7)
        other_partner_cart = Cart.objects.create(site=site, status=Cart.SUBMITTED, date_submitted=window_start)
        CheckoutLine.objects.create(item=other_item, cart=other_partner_cart, quantity=20)

        with patch("shop.views.timezone.now", return_value=now):
            response = self.client.get(reverse("manage_product", kwargs={
                "partner_slug": self.partner.slug,
                "product_slug": product.slug,
            }))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["x_sold_last_12_months"], 4)
        self.assertEqual(response.context["days_in_stock_last_12_months"], 1)
        self.assertEqual(response.context["sales_per_stock_day_last_12_months"], 4)
        self.assertRegex(
            response.content.decode(),
            r"(?s)<p>\s*Last 12 months: 4.*?1\.00 days in stock;.*?Sales per in-stock day:\s*4\.00.*?</p>",
        )

    def test_manage_product_shows_zero_sales_rate_with_stock_history(self):
        product = Product.objects.create(name="No Sales Stock History", page_is_draft=False)
        item = InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        now = timezone.make_aware(datetime.datetime(2026, 1, 1))
        InventoryLog.objects.create(
            item=item,
            timestamp=timezone.make_aware(datetime.datetime(2024, 12, 31)),
            after_quantity=1,
        )

        with patch("shop.views.timezone.now", return_value=now):
            response = self.client.get(reverse("manage_product", kwargs={
                "partner_slug": self.partner.slug,
                "product_slug": product.slug,
            }))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["x_sold_last_12_months"], 0)
        self.assertEqual(response.context["days_in_stock_last_12_months"], 365)
        self.assertEqual(response.context["sales_per_stock_day_last_12_months"], 0)
        self.assertRegex(
            response.content.decode(),
            r"(?s)<p>\s*Last 12 months: 0.*?365\.00 days in stock;.*?Sales per in-stock day:\s*0\.00.*?</p>",
        )

    def test_public_product_does_not_render_management_stock_metrics(self):
        product = Product.objects.create(
            name="Public Stock Metrics Product",
            partner=self.partner,
            release_date=datetime.date(2020, 1, 1),
            visible_on_release=True,
            page_is_draft=False,
        )
        InventoryItem.objects.create(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )

        response = self.client.get(reverse("product_detail", kwargs={"product_slug": product.slug}))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("sold_in_period", response.context)
        self.assertNotContains(response, "Sales per in-stock day:")

    def test_manage_product_marks_ratio_unavailable_without_stock_history(self):
        product = Product.objects.create(name="No Stock History Product", page_is_draft=False)

        response = self.client.get(reverse("manage_product", kwargs={
            "partner_slug": self.partner.slug,
            "product_slug": product.slug,
        }))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["stock_metrics_period_start"])
        self.assertIsNone(response.context["stock_metrics_period_end"])
        self.assertIsNone(response.context["days_in_stock"])
        self.assertIsNone(response.context["sold_in_period"])
        self.assertIsNone(response.context["sales_per_stock_day"])
        self.assertContains(response, "Reporting period unavailable (no recorded inventory history)")
        self.assertContains(response, "Last 12 months: 0")
        self.assertContains(response, "days in stock unavailable (no recorded inventory history)")


class TopSellingItemsPeriodTests(TestCase):
    @staticmethod
    def at(year, month, day, hour=0, minute=0):
        return timezone.make_aware(datetime.datetime(year, month, day, hour, minute))

    def setUp(self):
        self.partner = Partner.objects.create(name="Valhalla")

    def create_item(self, name):
        product = Product.objects.create(name=name, release_date=datetime.date(2020, 1, 1), page_is_draft=False)
        item = InventoryItem(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item.save(skip_log=True)
        return product, item

    @staticmethod
    def add_log(item, timestamp, after_quantity):
        return InventoryLog.objects.create(item=item, timestamp=timestamp, after_quantity=after_quantity)

    def test_product_period_uses_earliest_known_log_for_product_and_partner(self):
        product, item = self.create_item("Product period")
        _, other_product_item = self.create_item("Other product period")
        other_partner = Partner.objects.create(name="Another shop")
        _, other_partner_item = self.create_item("Other partner period")
        other_partner_item.partner = other_partner
        other_partner_item.save(skip_log=True)
        now = self.at(2026, 6, 15, 12)

        self.add_log(item, self.at(2023, 5, 6, 9), None)
        self.add_log(item, self.at(2023, 5, 7, 10), 0)
        self.add_log(item, self.at(2024, 1, 1), 4)
        self.add_log(item, self.at(2027, 1, 2), 5)
        self.add_log(other_product_item, self.at(2020, 1, 1), 8)
        self.add_log(other_partner_item, self.at(2019, 1, 1), 9)

        self.assertEqual(
            get_product_reporting_period(product, self.partner, now=now),
            (self.at(2023, 5, 7, 10), now),
        )

    def test_product_period_is_missing_without_known_nonfuture_logs(self):
        product, item = self.create_item("Unknown product period")
        now = self.at(2026, 6, 15, 12)
        self.add_log(item, self.at(2025, 1, 1), None)
        self.add_log(item, self.at(2027, 1, 1), 1)

        self.assertIsNone(get_product_reporting_period(product, self.partner, now=now))

    def test_default_and_selected_year_use_calendar_boundaries(self):
        now = self.at(2025, 6, 15, 12)

        start, end = get_reporting_period(self.partner, now=now)
        self.assertEqual((start, end), (self.at(2024, 1, 1), self.at(2025, 1, 1)))

        start, end = get_reporting_period(self.partner, year=2025, now=now)
        self.assertEqual((start, end), (self.at(2025, 1, 1), now))

    def test_since_accepts_iso_dates_and_years(self):
        now = self.at(2025, 6, 15, 12)

        start, end = get_reporting_period(self.partner, since="2024-03-15", now=now)
        self.assertEqual((start, end), (self.at(2024, 3, 15), now))

        start, end = get_reporting_period(self.partner, since="2023", now=now)
        self.assertEqual((start, end), (self.at(2023, 1, 1), now))

    def test_all_starts_with_first_known_inventory_log_for_partner(self):
        _, item = self.create_item("All-time stock")
        _, other_partner_item = self.create_item("Other partner stock")
        other_partner = Partner.objects.create(name="Another shop")
        other_partner_item.partner = other_partner
        other_partner_item.save(skip_log=True)

        self.add_log(item, self.at(2020, 2, 1), 0)
        self.add_log(item, self.at(2020, 3, 1), None)
        self.add_log(item, self.at(2020, 4, 1), 2)
        self.add_log(other_partner_item, self.at(2019, 1, 1), 5)

        start, end = get_reporting_period(self.partner, all_time=True, now=self.at(2025, 1, 1))

        self.assertEqual(start, self.at(2020, 2, 1))
        self.assertEqual(end, self.at(2025, 1, 1))

    def test_invalid_or_future_periods_and_empty_all_history_raise_command_error(self):
        now = self.at(2025, 6, 15, 12)
        for options in (
            {"year": 2026},
            {"since": "2025-06-16"},
            {"year": 2024, "since": "2024"},
            {"all_time": True, "since": "2024"},
            {"since": "not-a-date"},
        ):
            with self.subTest(options=options), self.assertRaises(CommandError):
                get_reporting_period(self.partner, now=now, **options)

        with self.assertRaises(CommandError):
            get_reporting_period(self.partner, all_time=True, now=now)

    def test_days_in_stock_carries_preperiod_state_unions_overlaps_and_counts_restocks(self):
        product, item_one = self.create_item("Multiple stock periods")
        item_two = InventoryItem(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item_two.save(skip_log=True)
        item_unknown = InventoryItem(
            product=product,
            partner=self.partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )
        item_unknown.save(skip_log=True)
        start, end = self.at(2025, 1, 1), self.at(2025, 1, 6)

        self.add_log(item_one, self.at(2024, 12, 31), 4)
        self.add_log(item_one, self.at(2025, 1, 2, 12), 0)
        self.add_log(item_one, self.at(2025, 1, 4), 2)
        self.add_log(item_one, self.at(2025, 1, 5), 0)

        self.add_log(item_two, self.at(2025, 1, 2), 1)
        self.add_log(item_two, self.at(2025, 1, 3, 12), 0)

        self.add_log(item_unknown, self.at(2024, 12, 31), None)

        self.assertEqual(get_days_in_stock(product, self.partner, start, end), 3.5)

    def test_days_in_stock_uses_a_constant_number_of_queries(self):
        product, _ = self.create_item("Query bounded stock history")
        start, end = self.at(2025, 1, 1), self.at(2025, 1, 6)

        with CaptureQueriesContext(connection) as one_item_queries:
            get_days_in_stock(product, self.partner, start, end)

        for index in range(50):
            item = InventoryItem(
                product=product,
                partner=self.partner,
                price=Money(10, "USD"),
                default_price=Money(10, "USD"),
            )
            item.save(skip_log=True)
            self.add_log(item, self.at(2025, 1, 2), 1)
            self.add_log(item, self.at(2025, 1, 4), 0)

        with CaptureQueriesContext(connection) as multiple_item_queries:
            get_days_in_stock(product, self.partner, start, end)

        self.assertEqual(len(one_item_queries), 2)
        self.assertEqual(len(multiple_item_queries), len(one_item_queries))

    def test_report_outputs_period_sales_and_leaves_zero_duration_ratio_blank(self):
        product, item = self.create_item("Period sales")
        zero_product, _ = self.create_item("No recorded stock")
        self.add_log(item, self.at(2025, 1, 1), 1)
        self.add_log(item, self.at(2025, 1, 2), 0)

        site, _ = Site.objects.get_or_create(domain="example.com", defaults={"name": "Test Site"})
        for status, quantity, cancelled, day in (
            (Cart.SUBMITTED, 3, False, 1),
            (Cart.PAID, 50, True, 1),
            (Cart.CANCELLED, 100, False, 1),
        ):
            cart = Cart.objects.create(
                site=site,
                status=status,
                date_submitted=self.at(2025, 1, day, 12),
            )
            CheckoutLine.objects.create(item=item, cart=cart, quantity=quantity, cancelled=cancelled)

        boundary_cart = Cart.objects.create(
            site=site,
            status=Cart.SUBMITTED,
            date_submitted=self.at(2026, 1, 1),
        )
        CheckoutLine.objects.create(item=item, cart=boundary_cart, quantity=7)

        open_mock = mock_open()
        with patch("builtins.open", open_mock), \
                patch("shop.management.commands.get_top_selling_items.email_report"), \
                patch("shop.management.commands.get_top_selling_items.tqdm", side_effect=lambda values: values):
            from shop.management.commands.get_top_selling_items import Command
            Command().handle(year=2025)

        csv_text = "".join(call.args[0] for call in open_mock().write.call_args_list)
        rows = [line.split(",") for line in csv_text.strip().splitlines()]
        header = rows[0]
        product_row = next(row for row in rows[1:] if row[2] == product.name)
        zero_row = next(row for row in rows[1:] if row[2] == zero_product.name)

        self.assertIn("Days in Stock", header)
        self.assertIn("Sold in Period", header)
        self.assertIn("Sold in Period / Days in Stock", header)
        self.assertEqual(product_row[header.index("Days in Stock")], "1.0")
        self.assertEqual(product_row[header.index("Sold in Period")], "3")
        self.assertEqual(product_row[header.index("Sold in Period / Days in Stock")], "3.0")
        self.assertEqual(zero_row[header.index("Sold in Period / Days in Stock")], "")


class ManageSoldLast12MonthsTests(TestCase):
    @staticmethod
    def at(year, month, day, hour=0, minute=0):
        return timezone.make_aware(datetime.datetime(year, month, day, hour, minute))

    def setUp(self):
        self.partner = Partner.objects.create(name="Sales Partner", slug="sales-partner")
        self.other_partner = Partner.objects.create(name="Other Sales Partner", slug="other-sales-partner")
        self.site, _ = Site.objects.get_or_create(domain="sales.example.com", defaults={"name": "Sales Test"})
        self.now = self.at(2026, 1, 1, 12)

        self.product_a = Product.objects.create(name="Sales A", page_is_draft=False)
        self.item_a1 = self.create_item(self.product_a, self.partner)
        self.item_a2 = self.create_item(self.product_a, self.partner)
        self.other_item_a = self.create_item(self.product_a, self.other_partner)

        self.product_b = Product.objects.create(name="Sales B", page_is_draft=False)
        self.item_b = self.create_item(self.product_b, self.partner)
        self.product_c = Product.objects.create(name="Sales C", page_is_draft=False)
        self.item_c = self.create_item(self.product_c, self.partner)
        self.product_zero = Product.objects.create(name="Sales Zero", page_is_draft=False)
        self.item_zero = self.create_item(self.product_zero, self.partner)
        self.product_no_items = Product.objects.create(name="Sales No Items", page_is_draft=False)

        cutoff = self.now - datetime.timedelta(days=365)
        self.add_sale(self.item_a1, 3, Cart.SUBMITTED, self.now - datetime.timedelta(days=1))
        self.add_sale(self.item_a2, 2, Cart.PAID, cutoff)
        self.add_sale(self.item_a1, 1, Cart.COMPLETED, self.now)
        self.add_sale(self.item_a1, 11, Cart.COMPLETED, cutoff - datetime.timedelta(microseconds=1))
        self.add_sale(self.item_a1, 13, Cart.SUBMITTED, self.now + datetime.timedelta(minutes=1))
        self.add_sale(self.item_a1, 17, Cart.PAID, self.now, cancelled=True)
        self.add_sale(self.item_a1, 19, Cart.CANCELLED, self.now)
        self.add_sale(self.other_item_a, 100, Cart.COMPLETED, self.now)
        self.add_sale(self.item_b, 7, Cart.COMPLETED, self.now)
        self.add_sale(self.item_c, 6, Cart.PAID, self.now)

    @staticmethod
    def create_item(product, partner):
        return InventoryItem.objects.create(
            product=product,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
        )

    def add_sale(self, item, quantity, status, date_submitted, cancelled=False):
        cart = Cart.objects.create(site=self.site, status=status, date_submitted=date_submitted)
        return CheckoutLine.objects.create(item=item, cart=cart, quantity=quantity, cancelled=cancelled)

    def test_manage_item_list_filters_and_sorts_by_partner_product_sales(self):
        with patch("shop.sales_metrics.timezone.now", return_value=self.now):
            ascending = list(item_list_filter(
                managing_partner=self.partner,
                order_by=FiltersForm.SORT_SOLD_LAST_12_MONTHS,
            ).values_list("product__name", "pk"))
            descending = list(item_list_filter(
                managing_partner=self.partner,
                order_by=FiltersForm.SORT_SOLD_LAST_12_MONTHS_DESC,
            ).values_list("product__name", "pk"))
            matching = list(item_list_filter(
                managing_partner=self.partner,
                min_sold_last_12_months=6,
                max_sold_last_12_months=6,
            ).values_list("product__name", "pk"))
            zero_sales = list(item_list_filter(
                managing_partner=self.partner,
                min_sold_last_12_months=0,
                max_sold_last_12_months=0,
            ).values_list("product__name", flat=True))

        self.assertEqual([name for name, _ in ascending], ["Sales Zero", "Sales C", "Sales A", "Sales A", "Sales A", "Sales B"])
        self.assertEqual([name for name, _ in descending], ["Sales B", "Sales A", "Sales A", "Sales A", "Sales C", "Sales Zero"])
        self.assertEqual([name for name, _ in matching], ["Sales A", "Sales A", "Sales A", "Sales C"])
        self.assertEqual(zero_sales, ["Sales Zero"])

    def test_management_forms_expose_nonnegative_sales_filters_but_public_form_does_not(self):
        public_form = FiltersForm(manage=False)
        manage_form = FiltersForm(manage=True)
        bulk_form = BulkEditItemsForm(manage=True)
        products_form = ProductsForm(manage=True)

        for field in ("min_sold_last_12_months", "max_sold_last_12_months"):
            self.assertNotIn(field, public_form.fields)
            self.assertIn(field, manage_form.fields)
            self.assertIn(field, bulk_form.fields)
            self.assertIn(field, products_form.fields)

        invalid_form = FiltersForm({"min_sold_last_12_months": "-1"}, manage=True)
        self.assertFalse(invalid_form.is_valid())
        self.assertIn("min_sold_last_12_months", invalid_form.errors)
        self.assertIn(
            FiltersForm.SORT_SOLD_LAST_12_MONTHS,
            [choice[0] for choice in manage_form.fields["order_by"].choices],
        )
        self.assertNotIn(
            FiltersForm.SORT_SOLD_LAST_12_MONTHS,
            [choice[0] for choice in public_form.fields["order_by"].choices],
        )

    def test_manage_product_view_applies_sales_bounds_before_pagination(self):
        request = RequestFactory().get("/", {
            "min_sold_last_12_months": "5",
            "max_sold_last_12_months": "7",
            "order_by": FiltersForm.SORT_SOLD_LAST_12_MONTHS_DESC,
            "page_size": "2",
            "page_number": "2",
        })

        with patch("shop.views.get_partner_or_401", return_value=self.partner), \
                patch("shop.sales_metrics.timezone.now", return_value=self.now):
            response = manage_product_list(request, self.partner.slug)

        self.assertEqual([product.name for product in response.context_data["page"]], ["Sales C"])
        self.assertEqual(response.context_data["page"].paginator.count, 3)

    def test_manage_item_view_passes_sales_bounds_to_shared_filter(self):
        request = RequestFactory().get("/", {
            "min_sold_last_12_months": "6",
            "max_sold_last_12_months": "7",
            "order_by": FiltersForm.SORT_SOLD_LAST_12_MONTHS_DESC,
        })

        with patch("shop.views.get_partner_or_401", return_value=self.partner), \
                patch("shop.sales_metrics.timezone.now", return_value=self.now):
            response = product_list(request, self.partner.slug)

        self.assertEqual(response.context_data["page"].paginator.count, 5)
        self.assertTrue(response.context_data["manage"])

    def test_products_without_items_filter_as_zero_sales(self):
        request = RequestFactory().get("/", {
            "min_sold_last_12_months": "0",
            "max_sold_last_12_months": "0",
        })

        with patch("shop.views.get_partner_or_401", return_value=self.partner), \
                patch("shop.sales_metrics.timezone.now", return_value=self.now):
            response = manage_product_list(request, self.partner.slug)

        names = {product.name for product in response.context_data["page"]}
        self.assertEqual(names, {"Sales Zero", "Sales No Items"})
        self.assertEqual(response.context_data["page"].paginator.count, 2)
