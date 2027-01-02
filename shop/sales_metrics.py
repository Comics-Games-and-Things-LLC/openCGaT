import datetime

from django.core.management.base import CommandError
from django.db.models import IntegerField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from checkout.models import Cart, CheckoutLine
from shop.models import InventoryItem, InventoryLog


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


def get_product_reporting_period(product, partner, now=None):
    now = now or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now)
    now = timezone.localtime(now)

    start = InventoryLog.objects.filter(
        item__product=product,
        item__partner=partner,
        after_quantity__isnull=False,
        timestamp__lte=now,
    ).order_by("timestamp", "pk").values_list("timestamp", flat=True).first()
    if start is None:
        return None
    return start, now


def get_days_in_stock(product, partner, start, end):
    if end <= start:
        return 0

    last_known_quantity = InventoryLog.objects.filter(
        item_id=OuterRef("pk"),
        timestamp__lt=start,
        after_quantity__isnull=False,
    ).order_by("-timestamp", "-pk").values("after_quantity")[:1]
    inventory_items = InventoryItem.objects.filter(product=product, partner=partner).annotate(
        last_known_quantity=Subquery(last_known_quantity)
    ).values_list("pk", "last_known_quantity")
    stocked_items = {
        item_id
        for item_id, quantity in inventory_items.iterator(chunk_size=2000)
        if quantity is not None and quantity > 0
    }

    period_logs = InventoryLog.objects.filter(
        item__product=product,
        item__partner=partner,
        timestamp__gte=start,
        timestamp__lt=end,
        after_quantity__isnull=False,
    ).order_by("timestamp", "pk").values_list("item_id", "timestamp", "after_quantity")

    elapsed_seconds = 0
    current_time = start
    for item_id, timestamp, quantity in period_logs.iterator(chunk_size=2000):
        if stocked_items and timestamp > current_time:
            elapsed_seconds += (timestamp - current_time).total_seconds()
        if quantity > 0:
            stocked_items.add(item_id)
        else:
            stocked_items.discard(item_id)
        current_time = timestamp

    if stocked_items:
        elapsed_seconds += (end - current_time).total_seconds()
    return elapsed_seconds / datetime.timedelta(days=1).total_seconds()


def get_sales_in_period(sales, start, end):
    return sales.filter(
        cart__date_submitted__gte=start,
        cart__date_submitted__lt=end,
        cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED],
    ).exclude(cancelled=True).aggregate(sum=Sum("quantity"))["sum"] or 0


def annotate_sales_last_12_months(queryset, partner, product_outer_ref="pk", now=None):
    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=365)
    sales = CheckoutLine.objects.filter(
        item__product_id=OuterRef(product_outer_ref),
        item__partner=partner,
        cart__date_submitted__gte=cutoff,
        cart__date_submitted__lte=now,
        cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED],
        cancelled=False,
    ).order_by().values("item__product_id").annotate(total=Sum("quantity")).values("total")[:1]
    return queryset.annotate(
        sold_last_12_months=Coalesce(
            Subquery(sales, output_field=IntegerField()),
            Value(0),
            output_field=IntegerField(),
        )
    )