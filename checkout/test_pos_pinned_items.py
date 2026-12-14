from django.contrib.auth.models import User
from django.contrib.sites.models import Site
from django.test import TestCase, Client
from django.urls import reverse
from djmoney.money import Money

from checkout.models import Cart
from checkout.serializers import get_pos_props
from partner.models import Partner
from shop.forms import AddInventoryItemForm, AddMTOItemForm
from shop.models import Product, InventoryItem


class POSPinnedItemsTest(TestCase):
    def setUp(self):
        self.site = Site.objects.create(domain="test.com", name="test")
        self.partner = Partner.objects.create(name="Test Partner", slug="test-partner")
        self.other_partner = Partner.objects.create(name="Other Partner", slug="other-partner")
        self.user = User.objects.create_user(username="testuser", password="password")
        self.partner.administrators.add(self.user)

        self.pinned = self.make_item("Pinned Product", self.partner, pin=True)
        self.unpinned = self.make_item("Unpinned Product", self.partner, pin=False)
        self.other_pinned = self.make_item("Other Partner Product", self.other_partner, pin=True)

        self.client = Client()
        self.client.login(username="testuser", password="password")

    @staticmethod
    def make_item(name, partner, pin):
        product = Product.objects.create(name=name)
        return InventoryItem.objects.create(
            product=product,
            partner=partner,
            price=Money(10, "USD"),
            default_price=Money(10, "USD"),
            current_inventory=5,
            pin_at_pos=pin,
        )

    def make_cart(self):
        return Cart.objects.create(at_pos=True, payment_partner=self.partner, payment_method=Cart.PAY_IN_STORE,
                                   pickup_partner=self.partner, delivery_method=Cart.PICKUP_ALL, site=self.site)

    def test_pin_at_pos_defaults_to_false(self):
        product = Product.objects.create(name="Default Product")
        item = InventoryItem.objects.create(product=product, partner=self.partner,
                                            price=Money(1, "USD"), default_price=Money(1, "USD"))
        self.assertFalse(item.pin_at_pos)

    def test_pin_at_pos_available_in_item_forms(self):
        self.assertIn('pin_at_pos', AddInventoryItemForm(partner=None, product=None).fields)
        self.assertIn('pin_at_pos', AddMTOItemForm().fields)
        self.assertEqual(AddInventoryItemForm(partner=None, product=None).fields['pin_at_pos'].label, "Pin at POS")

    def test_pos_props_only_include_pinned_items_for_partner(self):
        props = get_pos_props(self.partner)
        self.assertEqual([i['id'] for i in props['pinned_items']], [self.pinned.id])
        self.assertEqual(props['pinned_items'][0]['name'], "Pinned Product")
        self.assertEqual(props['pinned_items'][0]['price'], 10.0)

    def test_pos_data_endpoint_includes_pinned_items(self):
        url = reverse('partner_cart_endpoint', kwargs={'partner_slug': self.partner.slug})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([i['id'] for i in response.json()['pinned_items']], [self.pinned.id])

    def test_add_pinned_item_to_cart(self):
        cart = self.make_cart()
        url = reverse('pos_add_pinned_item', kwargs={'partner_slug': self.partner.slug,
                                                     'cart_id': cart.id, 'item_id': self.pinned.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(cart.lines.filter(item=self.pinned).count(), 1)

    def test_cannot_add_unpinned_or_other_partner_item(self):
        cart = self.make_cart()
        for item in (self.unpinned, self.other_pinned):
            url = reverse('pos_add_pinned_item', kwargs={'partner_slug': self.partner.slug,
                                                         'cart_id': cart.id, 'item_id': item.id})
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(cart.lines.count(), 0)

    def test_search_finds_any_item_for_partner_only(self):
        url = reverse('pos_search_items', kwargs={'partner_slug': self.partner.slug})
        response = self.client.get(url, {'q': 'product'})
        self.assertEqual(response.status_code, 200)
        results = response.json()['results']
        self.assertEqual({i['id'] for i in results}, {self.pinned.id, self.unpinned.id})
        by_id = {i['id']: i for i in results}
        self.assertTrue(by_id[self.pinned.id]['pinned'])
        self.assertFalse(by_id[self.unpinned.id]['pinned'])

    def test_search_filters_by_name_and_handles_empty_query(self):
        url = reverse('pos_search_items', kwargs={'partner_slug': self.partner.slug})
        self.assertEqual([i['id'] for i in self.client.get(url, {'q': 'unpinned'}).json()['results']],
                         [self.unpinned.id])
        self.assertEqual(self.client.get(url, {'q': 'nothing matches'}).json()['results'], [])
        self.assertEqual(self.client.get(url, {'q': '  '}).json()['results'], [])

    def test_search_by_barcode(self):
        self.unpinned.product.barcode = "123456789"
        self.unpinned.product.save()
        url = reverse('pos_search_items', kwargs={'partner_slug': self.partner.slug})
        self.assertEqual([i['id'] for i in self.client.get(url, {'q': '123456789'}).json()['results']],
                         [self.unpinned.id])

    def test_add_any_item_to_cart(self):
        cart = self.make_cart()
        url = reverse('pos_add_any_item', kwargs={'partner_slug': self.partner.slug,
                                                  'cart_id': cart.id, 'item_id': self.unpinned.id})
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(cart.lines.filter(item=self.unpinned).count(), 1)

    def test_cannot_add_other_partner_item_via_search_add(self):
        cart = self.make_cart()
        url = reverse('pos_add_any_item', kwargs={'partner_slug': self.partner.slug,
                                                  'cart_id': cart.id, 'item_id': self.other_pinned.id})
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(cart.lines.count(), 0)

    def test_pin_and_unpin_item(self):
        pin_url = reverse('pos_pin_item', kwargs={'partner_slug': self.partner.slug, 'item_id': self.unpinned.id})
        response = self.client.post(pin_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['pinned'])
        self.unpinned.refresh_from_db()
        self.assertTrue(self.unpinned.pin_at_pos)

        unpin_url = reverse('pos_unpin_item', kwargs={'partner_slug': self.partner.slug, 'item_id': self.unpinned.id})
        self.assertFalse(self.client.post(unpin_url).json()['pinned'])
        self.unpinned.refresh_from_db()
        self.assertFalse(self.unpinned.pin_at_pos)

    def test_pin_requires_post_and_own_partner(self):
        url = reverse('pos_pin_item', kwargs={'partner_slug': self.partner.slug, 'item_id': self.unpinned.id})
        self.assertEqual(self.client.get(url).status_code, 405)
        other_url = reverse('pos_pin_item', kwargs={'partner_slug': self.partner.slug,
                                                    'item_id': self.other_pinned.id})
        self.assertEqual(self.client.post(other_url).status_code, 404)
