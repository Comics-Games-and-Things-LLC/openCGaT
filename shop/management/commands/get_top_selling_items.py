import csv
import datetime

from django.core.management.base import BaseCommand
from django.db.models import Sum
from tqdm import tqdm

from checkout.models import Cart
from openCGaT.management_util import email_report
from partner.models import Partner
from shop.models import Product
from shop.sales_metrics import get_days_in_stock, get_reporting_period, get_sales_in_period


class Command(BaseCommand):
    # Known bug: If a product is under multiple games, it will mark it as sold by the first game, and then not be
    # available to check for the second game. One way of solving this would be to reset the "sold" count between games.

    def add_arguments(self, parser):
        period = parser.add_mutually_exclusive_group()
        period.add_argument("--year", type=int)
        period.add_argument("--since")
        period.add_argument("--all", action="store_true")

    def handle(self, *args, **options):

        partner = Partner.objects.get(name__icontains="Valhalla")
        period_start, period_end = get_reporting_period(
            partner,
            year=options.get("year"),
            since=options.get("since"),
            all_time=options.get("all", False),
        )

        result_file = open(f"reports/sales_by_item_{datetime.datetime.today()}.csv", "w", encoding="utf-8")
        results_writer = csv.DictWriter(result_file,
                                        ["Publisher", "Game", "Product",
                                         "Sold (Total)", "Sold After Release",
                                         "Latest Cost", "Last Sold Price",
                                         "Days in Stock", "Sold in Period",
                                         "Sold in Period / Days in Stock"])
        results_writer.writeheader()

        for product in tqdm(Product.objects.filter(page_is_draft=False, release_date__isnull=False)):

            info = product.get_sold_info(partner)
            after_release_sales = info['sales'] \
                .filter(cart__date_submitted__gt=product.release_date) \
                .filter(cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED]).exclude(
                cancelled=True).aggregate(sum=Sum("quantity"))['sum']
            sold_in_period = get_sales_in_period(info["sales"], period_start, period_end)
            days_in_stock = get_days_in_stock(product, partner, period_start, period_end)

            # Things to add to this report:
            # turnover

            data = {
                "Publisher": product.publisher,
                "Product": product.name,
                "Sold (Total)": info["x_sold"],
                "Sold After Release": after_release_sales,
                "Days in Stock": round(days_in_stock, 2),
                "Sold in Period": sold_in_period,
                "Sold in Period / Days in Stock": round(sold_in_period / days_in_stock, 2)
                if days_in_stock > 0 else None,
            }
            if product.games:
                data["Game"] = product.games.first()  # Use first game if we have more than one.

            if info["po_lines"].exists():
                latest_purchase = info["po_lines"].exclude(cost_per_item__lte=0).first()
                if latest_purchase:
                    data["Latest Cost"] = latest_purchase.actual_cost

            if info['sales']:
                latest_sale = info["sales"].first()
                if latest_sale:
                    data["Last Sold Price"] = latest_sale.price_per_unit_at_submit


            results_writer.writerow(data)

        result_file.close()
        email_report("Sales By Item", [result_file.name])
        print("Done")
