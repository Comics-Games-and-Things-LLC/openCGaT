from django.contrib.postgres.search import SearchQuery
from django.db.models import F, Q, Exists, OuterRef
from moneyed import Money

from dist_backorders.models import BackorderReport
from intake.models import Distributor, DistributorInventoryFile, DistributorInventoryLine
from shop.forms import FiltersForm
from shop.models import Item
from shop.sales_metrics import annotate_sales_last_12_months


def item_list_filter(managing_partner=None,
                     search_query="",
                     filter_partner_slug=None,
                     price_low=None,
                     price_high=None,
                     categories_to_include=None,
                     filter_partner=None,
                     in_stock_only=False,
                     out_of_stock_only=False,
                     sold_out_only=False,
                     restock_alert_only=False,
                     featured_products_only=None,
                     only_templates=False,
                     publisher=None,
                     game=None,
                     faction=None,
                     distributor=None,
                     is_draft=None,
                     has_barcode=None,
                     missing_image=False,
                     collection=None,
                     order_by=None,
                     price_not_default=None,
                     has_in_store_only_price=None,
                     min_qty=None,
                     max_qty=None,
                     min_sold_last_12_months=None,
                     max_sold_last_12_months=None,
                     min_date=None,
                     max_date=None,
                     exclude_backorders=False,
                     in_stock_at_distributor=None,
                     ):
    if categories_to_include is None:
        categories_to_include = []
    if order_by is None or order_by == "":
        order_by = "-release_date"
    if price_low is None:
        price_low = Money(0, 'USD')
    if price_high is None:
        price_high = Money(float('inf'), 'USD')

    displayed_items = Item.objects.apply_generic_filters(partner_slug=filter_partner_slug,
                                                         price_low=price_low, price_high=price_high,
                                                         featured=featured_products_only)
    if not managing_partner:
        displayed_items = displayed_items.filter_listed()

    if restock_alert_only:
        displayed_items = displayed_items.filter(inventoryitem__enable_restock_alert=True,
                                                 inventoryitem__current_inventory__lte=F(
                                                     'inventoryitem__low_inventory_alert_threshold'))
    elif in_stock_only:
        displayed_items = displayed_items.filter(
            inventoryitem__current_inventory__gte=1)
    elif out_of_stock_only:
        displayed_items = displayed_items.filter(
            inventoryitem__current_inventory__lte=0, inventoryitem__allow_backorders=True)
    elif sold_out_only:
        displayed_items = displayed_items.filter(
            inventoryitem__current_inventory__lte=0).exclude(inventoryitem__allow_backorders=True)

    if min_qty:
        displayed_items = displayed_items.filter(
            inventoryitem__current_inventory__gte=min_qty)
    if max_qty:
        displayed_items = displayed_items.filter(
            inventoryitem__current_inventory__lte=max_qty)

    sales_sort = order_by.lstrip("-") == FiltersForm.SORT_SOLD_LAST_12_MONTHS
    if managing_partner and (min_sold_last_12_months is not None or max_sold_last_12_months is not None or sales_sort):
        displayed_items = annotate_sales_last_12_months(displayed_items, managing_partner, product_outer_ref="product_id")
        if min_sold_last_12_months is not None:
            displayed_items = displayed_items.filter(sold_last_12_months__gte=min_sold_last_12_months)
        if max_sold_last_12_months is not None:
            displayed_items = displayed_items.filter(sold_last_12_months__lte=max_sold_last_12_months)

    # Don't apply these filters unless there is a value, otherwise we'll be doing a search for blanks.
    if len(categories_to_include) != 0:
        displayed_items = displayed_items.filter(
            product__categories__in=categories_to_include)
    if publisher:
        displayed_items = displayed_items.filter(product__publisher=publisher)
    if game:
        displayed_items = displayed_items.filter(product__games=game)
    if faction:
        displayed_items = displayed_items.filter(product__factions=faction)
    if distributor and not in_stock_at_distributor:
        displayed_items = displayed_items.filter(product__publisher__available_through_distributors=distributor)

    if is_draft is not None:
        displayed_items = displayed_items.filter(product__page_is_draft=is_draft)
        if is_draft:
            # Templates are drafts so we have to exclude them as well.
            displayed_items = displayed_items.filter(product__page_is_template=False)

    if has_barcode is not None:
        displayed_items = displayed_items.filter(product__barcode__isnull=not has_barcode)

    if missing_image:
        displayed_items = displayed_items.filter(product__primary_image__isnull=True)

    if collection:
        displayed_items = displayed_items.filter(product__in_collection=collection)

    if price_not_default:
        displayed_items = displayed_items.exclude(price=F('default_price'))

    if has_in_store_only_price:
        displayed_items = displayed_items.exclude(in_store_only_price__isnull=True)

    if min_date:
        displayed_items = displayed_items.filter(product__release_date__gte=min_date)
    if max_date:
        displayed_items = displayed_items.filter(product__release_date__lte=max_date)

    if exclude_backorders:
        latest_report_query = BackorderReport.objects.filter(distributor__dist_name="Hobbytyme").order_by('-retrieved')
        if managing_partner:
            latest_report_query = latest_report_query.filter(partner=managing_partner)
        elif filter_partner_slug:
            latest_report_query = latest_report_query.filter(partner__slug=filter_partner_slug)

        latest_report = latest_report_query.first()
        if latest_report:
            backordered_product_ids = latest_report.lines.filter(product__isnull=False).values_list('product_id',
                                                                                                    flat=True)
            displayed_items = displayed_items.exclude(product_id__in=backordered_product_ids)

    target_distributor = distributor
    if not target_distributor:
        target_distributor = Distributor.objects.filter(dist_name="Hobbytyme").first()
    if target_distributor:
        latest_inventory = DistributorInventoryFile.objects.filter(distributor=target_distributor).order_by(
            '-update_date').first()
        if latest_inventory:
            displayed_items = displayed_items.annotate(
                dist_in_stock=Exists(DistributorInventoryLine.objects.filter(
                    inventory_file=latest_inventory,
                    dist_item__product_id=OuterRef('product_id'),
                    in_stock=True
                )),
                dist_out_of_stock=Exists(DistributorInventoryLine.objects.filter(
                    inventory_file=latest_inventory,
                    dist_item__product_id=OuterRef('product_id'),
                    in_stock=False
                ))
            )
            if in_stock_at_distributor == FiltersForm.IN_STOCK_AND_UNKNOWN:
                displayed_items = displayed_items.filter(dist_out_of_stock=False)
            elif in_stock_at_distributor == FiltersForm.CONFIRMED_IN_STOCK:
                displayed_items = displayed_items.filter(dist_in_stock=True)

    displayed_items = displayed_items.distinct()

    if search_query:
        displayed_items = displayed_items.filter(
            Q(product__name__search=SearchQuery(search_query, search_type='websearch'))
            | Q(product__barcode=search_query)
            | Q(product__publisher_short_sku=search_query)
            | Q(product__publisher_sku=search_query)
            | Q(product__description__search=SearchQuery(search_query, search_type='websearch'))
        )

    # Handle ordering.
    reverse_sort = True if order_by[:1] == '-' else False

    def invert_order_string(order_str):
        return order_str[1:] if order_str.startswith('-') else '-' + order_str

    # Take the reverse off temporarily, re-apply at the end
    if order_by.startswith('-'):
        order_by = order_by[1:]

    sort_options = FiltersForm.SORT_OPTIONS
    if managing_partner:
        sort_options += FiltersForm.MANAGE_SORT_OPTIONS
    if order_by not in [option[0] for option in sort_options]:  # get keys from tuple
        raise ValueError("Unsupported sort method")

    # For the last stocked sort, exclude items without this property set.
    if order_by == FiltersForm.SORT_LAST_STOCKED.lstrip("-"):
        displayed_items = displayed_items \
            .exclude(inventoryitem__last_stocked_time__isnull=True) \
            .exclude(inventoryitem__isnull=True)

    # Map these values to the actual fields
    if order_by == FiltersForm.SORT_ALPHABETICAL.lstrip("-"):
        order_by = 'product__name'
    elif order_by == FiltersForm.SORT_RELEASE_DATE.lstrip("-"):
        order_by = 'product__release_date'
    elif order_by == FiltersForm.SORT_LAST_STOCKED.lstrip("-"):
        order_by = 'inventoryitem__last_stocked_time'
    elif order_by == FiltersForm.SORT_SOLD_LAST_12_MONTHS.lstrip("-"):
        order_by = FiltersForm.SORT_SOLD_LAST_12_MONTHS.lstrip("-")

    # print(order_by)

    # re-apply reverse
    if reverse_sort:
        order_by = '-' + order_by

    secondary_sort_string = '-product__name'
    secondary_order_string = invert_order_string(secondary_sort_string) if reverse_sort else secondary_sort_string

    return displayed_items.prefetch_related('partner', 'product').order_by(
        order_by, secondary_order_string)


def get_item_list(request, partner_slug=None):
    # To eventually replace product_list
    return
