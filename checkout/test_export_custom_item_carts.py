import csv
import os
import tempfile

from django.contrib.sites.models import Site
from django.core.management import call_command
from django.test import TestCase
from djmoney.money import Money

from checkout.models import Cart, CheckoutLine
from partner.models import Partner
from shop.models import CustomChargeItem, Product


class ExportCustomItemCartsTest(TestCase):
    def test_exports_cart_and_custom_item_names(self):
        site = Site.objects.create(domain="test.com", name="Test site")
        partner = Partner.objects.create(name="Test Partner")
        cart = Cart.objects.create(site=site, status=Cart.CANCELLED)
        empty_cart = Cart.objects.create(site=site, status=Cart.OPEN)

        for name in ("Personalized token", "Custom artwork"):
            product, _ = Product.objects.get_or_create(name="Custom Item or Service")
            item = CustomChargeItem.objects.create(
                product=product,
                partner=partner,
                price=Money(10, "USD"),
                default_price=Money(10, "USD"),
                description=name,
            )
            CheckoutLine.objects.create(cart=cart, item=item)

        with tempfile.TemporaryDirectory() as output_dir:
            output_path = os.path.join(output_dir, "custom_item_carts.csv")
            call_command("export_custom_item_carts", output=output_path)

            with open(output_path, newline="", encoding="utf-8") as csvfile:
                rows = list(csv.DictReader(csvfile))

        self.assertEqual(rows, [{
            "Cart ID": str(cart.id),
            "Status": Cart.CANCELLED,
            "Custom Item Names": "Personalized token; Custom artwork",
        }])
        self.assertNotEqual(cart.id, empty_cart.id)
