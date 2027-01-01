import csv
import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum
from django.utils import timezone
from tqdm import tqdm

from checkout.models import Cart
from openCGaT.management_util import email_report
from partner.models import Partner
from shop.models import InventoryItem, InventoryLog, Product


def get_reporting_period(partner, year=None, since=None, all_time=False, now=None):
    now = now or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now)
    now = timezone.localtime(now)

    if sum(value is not None and value is not False for value in (year, since, all_time)) > 1:
        raise CommandError("Choose only one of --year, --since, or --all.")

    if all_time:
        start = InventoryLog.objects.filter(
            item__partner=partner,
            after_quantity__isnull=False,
            timestamp__lte=now,
        ).order_by("timestamp", "pk").values_list("timestamp", flat=True).first()
        if start is None:
            raise CommandError("No inventory log with a known quantity exists for this partner.")
        return start, now

    if since is not None:
        since = str(since)
        if len(since) == 4 and since.isdigit():
            try:
                start_date = datetime.date(int(since), 1, 1)
            except ValueError as exc:
                raise CommandError(f"Invalid year for --since: {since}") from exc
        else:
            try:
                start_date = datetime.date.fromisoformat(since)
            except ValueError as exc:
                raise CommandError("--since must be a year or an ISO date (YYYY-MM-DD).") from exc
    else:
        if year is None:
            year = now.year - 1
        try:
            start_date = datetime.date(int(year), 1, 1)
        except (TypeError, ValueError) as exc:
            raise CommandError(f"Invalid year: {year}") from exc

    if start_date.year >= 9999:
        raise CommandError("The reporting period year is out of range.")

    start = timezone.make_aware(datetime.datetime.combine(start_date, datetime.time.min))
    if start > now:
        raise CommandError("The reporting period cannot start in the future.")

    if since is not None:
        end = now
    else:
        year_end = timezone.make_aware(datetime.datetime.combine(
            datetime.date(start_date.year + 1, 1, 1), datetime.time.min
        ))
        end = min(year_end, now)
    return start, end


def get_days_in_stock(product, partner, start, end):
    if end <= start:
        return 0

    intervals = []
    item_ids = InventoryItem.objects.filter(product=product, partner=partner).values_list("pk", flat=True)
    for item_id in item_ids:
        previous_log = InventoryLog.objects.filter(
            item_id=item_id,
            timestamp__lt=start,
        ).exclude(after_quantity__isnull=True).order_by("-timestamp", "-pk").first()
        in_stock = previous_log is not None and previous_log.after_quantity > 0
        interval_start = start if in_stock else None

        logs = InventoryLog.objects.filter(
            item_id=item_id,
            timestamp__gte=start,
            timestamp__lt=end,
        ).exclude(after_quantity__isnull=True).order_by("timestamp", "pk")
        for log in logs:
            log_in_stock = log.after_quantity > 0
            if in_stock and not log_in_stock:
                intervals.append((interval_start, log.timestamp))
                interval_start = None
            elif not in_stock and log_in_stock:
                interval_start = log.timestamp
            in_stock = log_in_stock

        if in_stock:
            intervals.append((interval_start, end))

    intervals.sort(key=lambda interval: interval[0])
    total = datetime.timedelta()
    if intervals:
        merged_start, merged_end = intervals[0]
        for interval_start, interval_end in intervals[1:]:
            if interval_start <= merged_end:
                merged_end = max(merged_end, interval_end)
            else:
                total += merged_end - merged_start
                merged_start, merged_end = interval_start, interval_end
        total += merged_end - merged_start
    return total.total_seconds() / datetime.timedelta(days=1).total_seconds()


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
            sold_in_period = info["sales"].filter(
                cart__date_submitted__gte=period_start,
                cart__date_submitted__lt=period_end,
                cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED],
            ).exclude(cancelled=True).aggregate(sum=Sum("quantity"))["sum"] or 0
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
