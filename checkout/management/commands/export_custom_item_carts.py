import csv
import os
from collections import defaultdict

from django.core.management.base import BaseCommand

from checkout.models import Cart, CheckoutLine
from shop.models import CustomChargeItem


class Command(BaseCommand):
    help = "Export carts that contain custom items."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default="reports/custom_item_carts.csv",
            help="Path to the CSV output file.",
        )

    def handle(self, *args, **options):
        output_path = options["output"]
        custom_item_ids = CustomChargeItem.objects.values_list("pk", flat=True)
        lines = list(
            CheckoutLine.objects.filter(cart__isnull=False, item_id__in=custom_item_ids)
            .order_by("cart_id", "id")
            .values_list("cart_id", "item_id")
        )
        custom_items = CustomChargeItem.objects.in_bulk({item_id for _, item_id in lines})

        item_names_by_cart = defaultdict(list)
        for cart_id, item_id in lines:
            item_names_by_cart[cart_id].append(custom_items[item_id].description)

        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        with open(output_path, "w", newline="", encoding="utf-8") as csvfile:
            fieldnames = ["Cart ID", "Status", "Custom Item Names"]
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            carts = Cart.objects.filter(pk__in=item_names_by_cart).order_by("id")
            for cart in carts:
                names = dict.fromkeys(item_names_by_cart[cart.id])
                writer.writerow({
                    "Cart ID": cart.id,
                    "Status": cart.status,
                    "Custom Item Names": "; ".join(names),
                })

        self.stdout.write(f"Exported {len(item_names_by_cart)} carts to {output_path}")