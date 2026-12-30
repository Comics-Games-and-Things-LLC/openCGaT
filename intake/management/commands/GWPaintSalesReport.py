import csv
import datetime
import re
from collections import defaultdict
from pathlib import Path

import pandas
from django.contrib.sites.models import Site
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from checkout.models import Cart, CheckoutLine
from openCGaT.management_util import email_report
from shop.models import Category, InventoryItem, Product


TRADE_WORKBOOK = Path("intake/inventories/Trade Range - Sept 2026 - Wk4.xlsx")
TONE_PRO_WORKBOOK = Path("intake/inventories/Warhammer Tone Pro Codes and Barcodes (individual, JUS).xlsx")
DEFAULT_OUTPUT = Path("reports/gw_paint_sales_report.csv")
GW_PAINT_PRODUCT_CODE_PREFIX = "991899"
AIR_NAME_PATTERN = r"(^|[^a-z0-9])air(brush)?($|[^a-z0-9])"

FIELDNAMES = [
    "Short_Code",
    "Source_Short_Codes",
    "Sources",
    "Source_Identifiers",
    "Source_Descriptions",
    "Product_Count",
    "Product_Names",
    "Publisher_SKUs",
    "Barcodes",
    "Sales_Last_12_Months",
    "Current_Inventory",
    "Exception_Flag",
]


def _column_name(name):
    return "".join(character.lower() for character in str(name) if character.isalnum())


def _get_column(columns, candidates, required=False, workbook_name="workbook"):
    normalized_columns = {_column_name(column): column for column in columns}
    for candidate in candidates:
        column = normalized_columns.get(_column_name(candidate))
        if column is not None:
            return column
    if required:
        expected = " or ".join(candidates)
        raise CommandError(f"{workbook_name} is missing the required column: {expected}")
    return None


def _clean_value(value):
    try:
        if pandas.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    value = str(value).strip()
    if not value or value.lower() == "nan":
        return None
    if value.endswith(".0") and value[:-2].isdigit():
        value = value[:-2]
    return value


def _clean_shortcode(value):
    value = _clean_value(value)
    return value.upper() if value else None


def _clean_barcode(value):
    value = _clean_value(value)
    return value.replace("-", "").split(".")[0] if value else None


def _read_workbook(path, sheet_name=None, prefer_usa=False, workbook_name="workbook"):
    try:
        workbook = pandas.ExcelFile(path)
        if sheet_name:
            if sheet_name not in workbook.sheet_names:
                raise CommandError(f"{workbook_name} does not contain a '{sheet_name}' sheet")
            selected_sheet = sheet_name
        elif prefer_usa and "USA" in workbook.sheet_names:
            selected_sheet = "USA"
        else:
            selected_sheet = 0
        return pandas.read_excel(workbook, sheet_name=selected_sheet, header=0)
    except CommandError:
        raise
    except (OSError, ValueError) as error:
        raise CommandError(f"Could not read {workbook_name} at {path}: {error}") from error


def _is_trade_paint(product_code, description):
    product_code = _clean_value(product_code)
    description = (_clean_value(description) or "").lower()
    if product_code and product_code.upper().startswith(GW_PAINT_PRODUCT_CODE_PREFIX):
        return True
    return "paint" in description and "brush" not in description


def _is_air_name(name):
    return re.search(AIR_NAME_PATTERN, name or "", re.IGNORECASE | re.ASCII) is not None


def _filter_air_products(products, descriptions):
    air_values = {_is_air_name(description) for description in descriptions if description}
    if len(air_values) == 1:
        if air_values.pop():
            return products.filter(name__iregex=AIR_NAME_PATTERN)
        return products.exclude(name__iregex=AIR_NAME_PATTERN)
    return products


def _hobby_category_ids():
    hobby_categories = Category.objects.filter(name="Hobby Products")
    return {
        category.id
        for hobby_category in hobby_categories
        for category in hobby_category.get_descendants(include_self=True)
    }


def _product_matches(product_code=None, shortcode=None, barcode=None, description=None, category_ids=None):
    matches = Product.objects.none()
    if barcode:
        matches = matches | Product.objects.filter(barcode__iexact=barcode)
    if product_code:
        matches = matches | Product.objects.filter(
            publisher__name__iexact="Games Workshop",
            publisher_sku__iexact=product_code,
        )
    if shortcode:
        matches = matches | Product.objects.filter(
            publisher__name__iexact="Games Workshop",
            publisher_short_sku__iexact=shortcode,
        )
    description = _clean_value(description)
    if description:
        paint_name = description.split(":", 1)[-1].split("(", 1)[0].strip()
        if ":" in description and paint_name:
            matches = matches | Product.objects.filter(
                publisher__name__iexact="Games Workshop",
                name__icontains=paint_name,
            )
        matches = _filter_air_products(matches, [description])
    return matches.filter(categories__id__in=category_ids or []).distinct()


def _empty_group():
    return {
        "product_ids": set(), "sources": set(), "identifiers": set(), "source_short_codes": set(),
        "descriptions": set(), "flags": set(),
    }


def _source_identifier(source, product_code=None, sku=None, barcode=None, row_number=None):
    parts = []
    if product_code:
        parts.append(f"code={product_code}")
    if sku:
        parts.append(f"sku={sku}")
    if barcode:
        parts.append(f"barcode={barcode}")
    if not parts:
        parts.append(f"row={row_number}")
    return f"{source}: " + ", ".join(parts)


def _aggregate_metrics(product_ids, start_time, end_time):
    if not product_ids:
        return {}, {}

    sales = CheckoutLine.objects.filter(
        item__product_id__in=product_ids,
        cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED],
        cart__date_submitted__gte=start_time,
        cart__date_submitted__lte=end_time,
        cancelled=False,
    ).values("item__product_id").annotate(total=Sum("quantity"))
    sales_by_product = {row["item__product_id"]: row["total"] or 0 for row in sales}

    inventory = InventoryItem.objects.filter(product_id__in=product_ids).values("product_id").annotate(
        total=Sum("current_inventory")
    )
    inventory_by_product = {row["product_id"]: row["total"] or 0 for row in inventory}
    return sales_by_product, inventory_by_product


def _shop_manage_link(product, partner, default_domain):
    domain = partner.site.domain if partner.site_id else default_domain
    url = f"https://{domain}{reverse('manage_product', kwargs={'partner_slug': partner.slug, 'product_slug': product.slug})}"
    escaped_url = url.replace('"', '""')
    escaped_name = product.name.replace('"', '""')
    return f'=hyperlink("{escaped_url}","{escaped_name}")'


class Command(BaseCommand):
    help = "Email a CSV of Games Workshop paint sales and current inventory grouped by shortcode."

    def add_arguments(self, parser):
        parser.add_argument("--trade-workbook", default=str(TRADE_WORKBOOK))
        parser.add_argument("--tone-pro-workbook", default=str(TONE_PRO_WORKBOOK))
        parser.add_argument("--output", default=str(DEFAULT_OUTPUT))

    def handle(self, *args, **options):
        trade_path = Path(options["trade_workbook"])
        tone_path = Path(options["tone_pro_workbook"])
        output_path = Path(options["output"])

        trade_data = _read_workbook(
            trade_path, prefer_usa=True, workbook_name="Trade Range - Sept 2026 - Wk4 workbook"
        )
        trade_columns = {
            "product_code": _get_column(
                trade_data.columns, ["Product Code", "Product"], required=True,
                workbook_name="Trade Range - Sept 2026 - Wk4 workbook",
            ),
            "description": _get_column(
                trade_data.columns, ["Description", "Product Name", "Name"], required=True,
                workbook_name="Trade Range - Sept 2026 - Wk4 workbook",
            ),
            "barcode": _get_column(
                trade_data.columns, ["Barcode", "Complete Barcode"], required=True,
                workbook_name="Trade Range - Sept 2026 - Wk4 workbook",
            ),
            "shortcode": _get_column(
                trade_data.columns, ["Short Code", "SS Code", "Short Sales Code", "Short"]
            ),
        }

        tone_data = _read_workbook(
            tone_path, sheet_name="Paint", workbook_name="Tone Pro workbook"
        )
        tone_columns = {
            "shortcode": _get_column(tone_data.columns, ["SSC"], required=True,
                                      workbook_name="Tone Pro workbook"),
            "description": _get_column(tone_data.columns, ["Product Description"], required=True,
                                       workbook_name="Tone Pro workbook"),
            "sku": _get_column(tone_data.columns, ["SKU"], required=True,
                               workbook_name="Tone Pro workbook"),
            "barcode": _get_column(tone_data.columns, ["Individual Barcode"], required=True,
                                   workbook_name="Tone Pro workbook"),
        }

        shortcode_groups = defaultdict(_empty_group)
        missing_shortcode_products = {}
        unmatched_sources = {}
        category_ids = _hobby_category_ids()

        def add_unlinked_product(product, source, identifier, description, source_shortcode=None):
            if source_shortcode:
                entry = shortcode_groups[source_shortcode]
                entry["product_ids"].add(product.id)
                entry["source_short_codes"].add(source_shortcode)
                entry["flags"].add("MISSING_SHORT_CODE")
            else:
                entry = missing_shortcode_products.setdefault(product.id, {
                    "product_ids": {product.id}, "sources": set(), "identifiers": set(),
                    "source_short_codes": set(), "descriptions": set(), "flags": {"MISSING_SHORT_CODE"}
                })
            entry["sources"].add(source)
            entry["identifiers"].add(identifier)
            if description:
                entry["descriptions"].add(description)

        def add_unmatched_source(key, source, identifier, description, source_shortcode=None):
            entry = unmatched_sources.setdefault(key, {
                "product_ids": set(), "sources": set(), "identifiers": set(), "source_short_codes": set(),
                "descriptions": set(), "flags": set()
            })
            entry["sources"].add(source)
            entry["identifiers"].add(identifier)
            if source_shortcode:
                entry["source_short_codes"].add(source_shortcode)
            if description:
                entry["descriptions"].add(description)
            entry["flags"].add("NO_CATALOG_PRODUCT_MATCH")
            if source_shortcode:
                shortcode_groups[source_shortcode]["flags"].add("NO_CATALOG_PRODUCT_MATCH")

        trade_source = "Trade Range - Sept 2026 - Wk4"
        for row_number, row in trade_data.iterrows():
            product_code = _clean_value(row[trade_columns["product_code"]])
            description = _clean_value(row[trade_columns["description"]])
            if not _is_trade_paint(product_code, description):
                continue

            barcode = _clean_barcode(row[trade_columns["barcode"]])
            shortcode = _clean_shortcode(row[trade_columns["shortcode"]]) if trade_columns["shortcode"] else None
            identifier = _source_identifier(
                trade_source, product_code=product_code, barcode=barcode, row_number=row_number + 2,
            )
            if shortcode:
                shortcode_groups[shortcode]["sources"].add(trade_source)
                shortcode_groups[shortcode]["identifiers"].add(identifier)
                shortcode_groups[shortcode]["source_short_codes"].add(shortcode)
                if description:
                    shortcode_groups[shortcode]["descriptions"].add(description)
            products = list(
                _product_matches(
                    product_code=product_code, shortcode=shortcode, barcode=barcode, description=description,
                    category_ids=category_ids,
                )
            )
            for product in products:
                linked_shortcode = _clean_shortcode(product.publisher_short_sku)
                if linked_shortcode:
                    group = shortcode_groups[linked_shortcode]
                    group["product_ids"].add(product.id)
                    group["sources"].add(trade_source)
                    group["identifiers"].add(identifier)
                    if shortcode:
                        group["source_short_codes"].add(shortcode)
                    if description:
                        group["descriptions"].add(description)
                else:
                    add_unlinked_product(product, trade_source, identifier, description, shortcode)
            if not products:
                if shortcode:
                    shortcode_groups[shortcode]["flags"].add("NO_CATALOG_PRODUCT_MATCH")
                else:
                    add_unmatched_source(
                        f"trade-{row_number}", trade_source, identifier, description, shortcode
                    )

        tone_source = "Tone Pro"
        for row_number, row in tone_data.iterrows():
            shortcode = _clean_shortcode(row[tone_columns["shortcode"]])
            sku = _clean_value(row[tone_columns["sku"]])
            barcode = _clean_barcode(row[tone_columns["barcode"]])
            description = _clean_value(row[tone_columns["description"]])
            identifier = _source_identifier(
                tone_source, sku=sku, barcode=barcode, row_number=row_number + 2,
            )
            products = list(
                _product_matches(
                    product_code=sku, shortcode=shortcode, barcode=barcode, description=description,
                    category_ids=category_ids,
                )
            )

            if shortcode:
                group = shortcode_groups[shortcode]
                group["sources"].add(tone_source)
                group["identifiers"].add(identifier)
                group["source_short_codes"].add(shortcode)
                if description:
                    group["descriptions"].add(description)
            else:
                for product in products:
                    linked_shortcode = _clean_shortcode(product.publisher_short_sku)
                    if linked_shortcode:
                        shortcode_groups[linked_shortcode]["flags"].add("SOURCE_SHORT_CODE_MISSING")

            for product in products:
                linked_shortcode = _clean_shortcode(product.publisher_short_sku)
                if not linked_shortcode:
                    add_unlinked_product(product, tone_source, identifier, description, shortcode)
                elif not shortcode or linked_shortcode == shortcode:
                    group = shortcode_groups[linked_shortcode]
                    group["product_ids"].add(product.id)
                    group["sources"].add(tone_source)
                    group["identifiers"].add(identifier)
                    if shortcode:
                        group["source_short_codes"].add(shortcode)
                    if description:
                        group["descriptions"].add(description)

            if not products:
                if shortcode:
                    shortcode_groups[shortcode]["flags"].add("NO_CATALOG_PRODUCT_MATCH")
                else:
                    add_unmatched_source(
                        f"tone-{row_number}", tone_source, identifier, description, shortcode
                    )

        # A shortcode identifies every catalog product linked to it, not only those
        # found through a single workbook's barcode or SKU.
        for product_id, missing_group in list(missing_shortcode_products.items()):
            matching_groups = [
                group for group in shortcode_groups.values() if product_id in group["product_ids"]
            ]
            if len(matching_groups) == 1:
                group = matching_groups[0]
                for key in ("sources", "identifiers", "source_short_codes", "descriptions", "flags"):
                    group[key].update(missing_group[key])
                del missing_shortcode_products[product_id]

        for shortcode, group in shortcode_groups.items():
            linked_products = Product.objects.filter(
                publisher__name__iexact="Games Workshop",
                publisher_short_sku__iexact=shortcode,
                categories__id__in=category_ids,
            )
            linked_products = linked_products.values_list("id", flat=True)
            group["product_ids"].update(linked_products)

        all_groups = list(shortcode_groups.items())
        report_groups = [
            (shortcode, group) for shortcode, group in all_groups
        ]
        report_groups.extend(("", group) for group in missing_shortcode_products.values())
        report_groups.extend(("", group) for group in unmatched_sources.values())
        all_product_ids = set().union(*(group["product_ids"] for _, group in report_groups)) if report_groups else set()

        end_time = timezone.now()
        start_time = end_time - datetime.timedelta(days=365)
        sales_by_product, inventory_by_product = _aggregate_metrics(all_product_ids, start_time, end_time)
        products_by_id = {product.id: product for product in Product.objects.filter(id__in=all_product_ids)}
        inventory_items = InventoryItem.objects.filter(product_id__in=all_product_ids).select_related(
            "partner__site", "product"
        ).order_by("product__name", "partner__name", "partner__slug")
        default_domain = Site.objects.get_current().domain
        shop_links_by_product = defaultdict(list)
        linked_product_partners = set()
        for inventory_item in inventory_items:
            product_partner = (inventory_item.product_id, inventory_item.partner_id)
            if product_partner in linked_product_partners:
                continue
            linked_product_partners.add(product_partner)
            shop_links_by_product[inventory_item.product_id].append(
                _shop_manage_link(inventory_item.product, inventory_item.partner, default_domain)
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for shortcode, group in sorted(report_groups, key=lambda entry: (entry[0], sorted(entry[1]["identifiers"]))):
            products = sorted(
                (products_by_id[product_id] for product_id in group["product_ids"] if product_id in products_by_id),
                key=lambda catalog_product: (catalog_product.name.lower(), catalog_product.id),
            )
            shop_links = [
                link
                for product in products
                for link in shop_links_by_product[product.id]
            ]
            rows.append(({
                "Short_Code": shortcode,
                "Source_Short_Codes": " | ".join(sorted(group["source_short_codes"])),
                "Sources": " | ".join(sorted(group["sources"])),
                "Source_Identifiers": " | ".join(sorted(group["identifiers"])),
                "Source_Descriptions": " | ".join(sorted(group["descriptions"])),
                "Product_Count": len(products),
                "Product_Names": " | ".join(product.name for product in products),
                "Publisher_SKUs": " | ".join(sorted({product.publisher_sku for product in products if product.publisher_sku})),
                "Barcodes": " | ".join(sorted({product.barcode for product in products if product.barcode})),
                "Sales_Last_12_Months": sum(sales_by_product.get(product.id, 0) for product in products),
                "Current_Inventory": sum(inventory_by_product.get(product.id, 0) for product in products),
                "Exception_Flag": " | ".join(sorted(group["flags"])),
            }, shop_links))

        shop_link_fields = [
            f"Shop_Manage_Link_{index}"
            for index in range(1, max((len(links) for _, links in rows), default=0) + 1)
        ]
        with output_path.open("w", newline="", encoding="utf-8") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=FIELDNAMES + shop_link_fields)
            writer.writeheader()
            for row, links in rows:
                row.update(dict(zip(shop_link_fields, links)))
                writer.writerow(row)

        email_report("GW paint sales and inventory by shortcode", [str(output_path)])
        self.stdout.write(self.style.SUCCESS(f"Report saved and emailed: {output_path}"))