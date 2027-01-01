import datetime
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.forms import CheckboxInput
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from djmoney.money import Money

from checkout.models import Cart
from digitalitems.forms import AddEditDigital
from partner.models import Partner
from shop.forms import AddInventoryItemForm, AddMTOItemForm, FiltersForm
from shop.models import Product, InventoryItem, Publisher
from intake.models import Distributor, DistributorInventoryFile, DistributorInventoryLine, DistItem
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
