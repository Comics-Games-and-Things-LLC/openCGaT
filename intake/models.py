import os
import datetime
from decimal import Decimal

from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.db.models import Sum, F, Q, Value, OuterRef, Subquery
from django.utils import timezone
from djmoney.models.fields import MoneyField, CurrencyField
from djmoney.money import Money

from intake.distributors import acd
from openCGaT.components.djmoney import CURRENCY_CHOICES_PURCHASING
from partner.models import Partner
from shop.models import Category, Product, Publisher

PERCENTAGE_VALIDATOR = [MinValueValidator(0), MaxValueValidator(100)]


class SecondarySortChoice(models.TextChoices):
    ALPHABETICAL = "name"
    BARCODE = "barcode"


class Distributor(models.Model):
    dist_name = models.CharField(max_length=200)
    expected_filename = models.CharField(max_length=200, blank=True, null=True)
    individual_warehouse_files = models.BooleanField(default=False)

    dist_has_pricing_col = models.BooleanField(default=False,
                                               help_text="Determines if that column shows on purchase orders")
    currency = CurrencyField(choices=CURRENCY_CHOICES_PURCHASING)

    secondary_sort = models.CharField(choices=SecondarySortChoice.choices,
                                      max_length=len(SecondarySortChoice.BARCODE),
                                      default=SecondarySortChoice.ALPHABETICAL,
                                      )

    def __str__(self):
        return self.dist_name

    class Meta:
        ordering = ["dist_name"]
        app_label = "intake"

    def get_helper_class(self):
        return acd

    def get_secondary_sort_key(self):
        match self.secondary_sort:
            case SecondarySortChoice.ALPHABETICAL:
                return "name"
            case SecondarySortChoice.BARCODE:
                return "barcode"


class PartnerDistAuth(models.Model):
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE)
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    username = models.CharField(max_length=200)
    password = models.CharField(max_length=200)

    class Meta:
        unique_together = ('partner', 'distributor')
        verbose_name = "Partner Distributor Authentication"
        verbose_name_plural = "Partner Distributor Authentications"

    def __str__(self):
        return f"{self.partner} - {self.distributor} Auth"


class DistributorDiscount(models.Model):
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    discount_percentage = models.IntegerField(validators=PERCENTAGE_VALIDATOR)

    default = models.BooleanField(default=False)
    apply_to_publisher = models.ForeignKey('shop.Publisher', on_delete=models.CASCADE, blank=True, null=True,
                                           help_text="Only apply if the distributor has various publishers")
    apply_if_po_starts_with = models.CharField(max_length=10, blank=True, null=True)
    apply_if_pricing_col = models.CharField(max_length=10, blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['distributor', 'default'],
                condition=Q(default=True),
                name='Only one default per distributor'
            )
        ]
        unique_together = (
            ("distributor", "apply_to_publisher"),
            ("distributor", "apply_if_po_starts_with"),
            ("distributor", "apply_if_pricing_col"),
        )

    def __str__(self):
        description = f"{self.distributor} {self.discount_percentage}%"
        if self.default:
            return description
        if self.apply_if_po_starts_with:
            return f"{description} if po starts with '{self.apply_if_po_starts_with}'"
        if self.apply_to_publisher:
            return f"{description} if publisher is '{self.apply_to_publisher}'"
        if self.apply_if_pricing_col:
            return f"{description} if pricing column is '{self.apply_if_pricing_col}'"


class Manufacturer(models.Model):
    """
    Map of distributor names to publisher objects.
    """
    publisher = models.ForeignKey(Publisher, on_delete=models.CASCADE, blank=True, null=True)
    mfc_name = models.CharField(max_length=200)
    # For now we'll assume that there are no abbreviation conflicts across distributors
    abbreviation = models.CharField(max_length=10, blank=True, null=True)

    def __str__(self):
        return self.mfc_name


class BarcodePrefix(models.Model):
    publisher = models.ForeignKey(Publisher, on_delete=models.CASCADE)
    barcode_prefix = models.CharField(max_length=7)

    def __str__(self):
        return self.publisher.name + " - " + self.barcode_prefix


class CategoryMap(models.Model):
    dist = models.ForeignKey(Distributor, on_delete=models.CASCADE, blank=True, null=True)
    mfc = models.ForeignKey(Manufacturer, on_delete=models.CASCADE, blank=True, null=True)
    mfc_cat_name = models.CharField(max_length=200, blank=True, null=True)
    category = models.ManyToManyField(Category, blank=True)

    def __str__(self):
        if self.mfc:
            return self.mfc.mfc_name + " -> " + self.category.name
        if self.dist:
            return self.dist.dist_name + " -> " + self.category.name


class TradeRange(models.Model):
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=30)


class DistItem(models.Model):
    import_timestamp = models.DateTimeField(auto_now=True)
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    dist_number = models.CharField(max_length=200, blank=True, null=True)
    manufacturer = models.ForeignKey(Manufacturer, on_delete=models.SET_NULL, blank=True, null=True)
    dist_name = models.CharField(max_length=200, blank=True, null=True)
    msrp = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True)
    map = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True)
    dist_price = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True)
    dist_barcode = models.CharField(max_length=50, blank=True, null=True)
    dist_description = models.TextField(null=True)
    quantity_per_pack = models.IntegerField(blank=True, null=True)
    weight_lbs = models.DecimalField(decimal_places=3, max_digits=4, null=True)
    manually_entered = models.BooleanField(default=False)
    orders_due = models.DateField(null=True, blank=True)
    announced = models.DateField(null=True, blank=True)
    expected = models.DateField(null=True, blank=True)
    in_stock = models.BooleanField(null=True, blank=True)
    trade_range = models.ManyToManyField(TradeRange, related_name="contains")
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, blank=True, null=True)
    product_last_refreshed = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.product:
            self.set_product_from_sku(save=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return "{} {} {}".format(self.distributor, self.dist_number, self.dist_name)

    def set_product_from_sku(self, save=True):
        """

        :param save: Save the model after setting the product.
        :return:
        """
        sku = self.dist_number
        mfc_code = None
        #Split hobbytyme at /
        if self.dist_number and "/" in self.dist_number:
            parts = self.dist_number.split("/")
            mfc_code = parts[0]
            sku = parts[1].split(" ")[0]

        #Vallejo specific handling.
        if mfc_code == "VAL" and sku.isnumeric():
            from intake.distributors import vallejo
            barcode = vallejo.get_barcode_from_sku(sku)
            if barcode:
                try:
                    self.product = Product.objects.get(barcode=barcode)
                except Product.DoesNotExist:
                    pass
            return

        # Look up manufacturer by code if not already set.
        if not self.manufacturer and mfc_code:
            self.manufacturer = Manufacturer.objects.filter(abbreviation=mfc_code).first()

        # Find a product by SKU
        products = Product.objects.none()
        if sku:
            products = Product.objects.filter(Q(publisher_sku=sku) | Q(publisher_short_sku=sku))

            # Filter by manufacturer
            if self.manufacturer and self.manufacturer.publisher:
                products = products.filter(publisher=self.manufacturer.publisher)

        if products.exists():
            self.product = products.order_by("-release_date").first()
        elif self.dist_barcode:
            barcode_products = Product.objects.filter(barcode=self.dist_barcode)
            if barcode_products.exists():
                self.product = barcode_products.order_by("-release_date").first()

        self.product_last_refreshed = timezone.now()
        if save: # Do not set this locally, since we should not call this in set_product_from_sku
            self.save()

    @staticmethod
    def find_dist_items(barcode=None, dist_number=None):
        items = DistItem.objects.none()
        if barcode is not None:
            items = items | DistItem.objects.filter(dist_barcode=barcode)
        if dist_number is not None:
            items = items | DistItem.objects.filter(dist_number=dist_number)
        return items.distinct()


class PurchaseOrder(models.Model):
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE)
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    date = models.DateField(null=True, blank=True, help_text="Date Invoiced")
    date_received = models.DateField(null=True, blank=True, default=datetime.datetime.today)
    po_number = models.CharField(max_length=40, primary_key=True)
    archived = models.BooleanField(default=False)
    amount_charged = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True, blank=True,
                                help_text="Final USD amount charged, including tariffs and currency conversions")
    amount_credited_charge = MoneyField(max_digits=8, decimal_places=2, default_currency='USD',
                                        default=Money(0, 'USD'),
                                        help_text="Added to amount charged to get actual amount charged"
                                        )
    subtotal = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True, blank=True,
                          currency_choices=CURRENCY_CHOICES_PURCHASING,
                          help_text="Subtotal after any invoiced credits"
                          )
    amount_credited_subtotal = MoneyField(max_digits=8, decimal_places=2, default_currency='USD',
                                          default=Money(0, 'USD'),
                                          currency_choices=CURRENCY_CHOICES_PURCHASING,
                                          help_text="Added to subtotal to get displayed total"
                                          )

    separate_invoice_number = models.CharField(max_length=200, null=True, blank=True)
    notes = models.TextField(blank=True, null=True)
    last_nshift_check = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if self.subtotal:  # Subtotal stays in sync with distributor
            self.subtotal = Money(self.subtotal.amount, self.distributor.currency)

        # These fields stay in sync with the field they are added to.
        if self.amount_credited_subtotal and self.subtotal:
            self.amount_credited_subtotal = Money(self.amount_credited_subtotal.amount, self.subtotal.currency)
        if self.amount_credited_charge and self.amount_charged:
            self.amount_credited_charge = Money(self.amount_credited_charge.amount, self.amount_charged.currency)

        super(PurchaseOrder, self).save(*args, **kwargs)

    def __str__(self):
        return f"{self.distributor} {self.po_number}"

    def fee_ratio(self) -> Decimal:
        if not self.amount_charged:
            return Decimal(1.0)
        if self.subtotal is not None:
            subtotal = self.subtotal.amount
        else:
            subtotal = self.get_line_total()
        if subtotal == 0:
            return Decimal(1.0)
        if self.amount_charged is None:
            return Decimal(1.0)
        return self.amount_charged.amount / subtotal

    def get_line_total(self) -> Decimal:
        line_total = Decimal(0)
        for line in self.lines.all():
            if line.cost_per_item is not None:
                line_total += (line.cost_per_item.amount * line.expected_quantity)
        return line_total

    def get_total_item_count(self):
        return sum(line.quantity for line in self.lines.all())

    @property
    def calculated_total_cost(self):
        return self.lines.aggregate(sum=Sum(F('cost_per_item') * F('received_quantity')))['sum']

    @property
    def subtotal_with_credits(self):
        if self.amount_credited_charge is None:
            return self.subtotal
        return self.subtotal + self.amount_credited_subtotal

    @property
    def amount_charged_with_credits(self):
        if self.amount_credited_charge is None:
            return self.amount_charged
        return self.amount_charged + self.amount_credited_charge

    @property
    def empty(self):
        return not self.lines.exists()

    @property
    def has_a_refunded_item(self):
        return self.lines.filter(refunded_quantity__gte=1).exists()

    @property
    def missing_costs(self):
        return self.lines.filter(cost_per_item__isnull=True).exists()

    @property
    def missing_quantities(self):
        return self.lines.filter(expected_quantity=None).exists() or self.lines.filter(received_quantity=None).exists()

    @property
    def cost_does_not_match_up(self):
        if self.subtotal is None:
            return True
        calculated = self.calculated_total_cost
        if calculated is None:
            return True
        return abs(calculated - self.subtotal.amount) > 1

    @property
    def completed(self):
        return not (self.empty or self.missing_costs
                    or self.missing_quantities or self.cost_does_not_match_up)

    def get_distributor_discount(self, line):
        distributor_discounts = DistributorDiscount.objects.filter(distributor=self.distributor)
        if distributor_discounts.count() == 1:
            return distributor_discounts.first()

        starts_with_discounts = distributor_discounts.alias(
            po_name=Value(self.po_number)
        ).filter(
            po_name__startswith=F('apply_if_po_starts_with')
        )
        if starts_with_discounts.count() == 1:
            return starts_with_discounts.first()

        if line.pricing and distributor_discounts.filter(apply_if_pricing_col=line.pricing).exists():
            return distributor_discounts.get(apply_if_pricing_col=line.pricing)

        if line.product.publisher and distributor_discounts.filter(apply_to_publisher=line.product.publisher).exists():
            return distributor_discounts.get(apply_to_publisher=line.product.publisher)

        if distributor_discounts.filter(default=True).exists():
            return distributor_discounts.get(default=True)
        return None


class POLine(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='lines')
    name = models.TextField(null=True, blank=True)
    barcode = models.CharField(max_length=50, blank=True, null=True)
    distributor_code = models.CharField(max_length=200, blank=True, null=True)
    cost_per_item = MoneyField(max_digits=8, decimal_places=4, default_currency='USD', blank=True, null=True,
                               currency_choices=CURRENCY_CHOICES_PURCHASING
                               )
    msrp_on_line = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', blank=True, null=True)
    expected_quantity = models.IntegerField(default=0)
    received_quantity = models.IntegerField(default=0)
    refunded_quantity = models.IntegerField(default=0, blank=True, help_text="Any items that were credited")
    remaining_quantity = models.IntegerField(default=0)
    pricing = models.CharField(max_length=20, null=True, blank=True)  # For distributors like ACD (SDI, etc)
    line_number = models.IntegerField(default=0, null=True, blank=True)  # Used for ordering on view.

    def __str__(self):
        return f"{self.po.distributor} {self.po.po_number} {self.line_number}: {self.name} {self.barcode}"

    @property
    def line_subtotal(self):
        if self.received_quantity is None or self.cost_per_item is None:
            return None
        return self.cost_per_item * self.received_quantity

    @property
    def actual_cost_subtotal(self):
        if self.received_quantity is None or self.actual_cost is None:
            return None
        return self.actual_cost * self.received_quantity

    @property
    def actual_cost(self):
        if self.cost_per_item is not None:
            return Money(self.cost_per_item.amount * self.po.fee_ratio(), "USD")
        else:
            return None

    @property
    def product(self):
        if self.barcode:
            try:
                return Product.objects.get(barcode=self.barcode)
            except Exception:
                pass

    @property
    def dist_item(self):
        if self.barcode:
            try:
                return DistItem.objects.get(barcode=self.barcode, distributor=self.po.distributor)
            except Exception:
                pass
        if self.name:
            try:
                return DistItem.objects.get(dist_name=self.name, distributor=self.po.distributor)
            except Exception:
                pass

    def save(self, *args, **kwargs):
        """
        Try and grab properties from the dist item or product based on the name and barcode.
        :param args:
        :param kwargs:
        :return:
        """
        product = self.product

        if not self.name or not self.barcode or not self.cost_per_item:
            item = self.dist_item
            if item:
                if not self.barcode:
                    self.barcode = item.dist_barcode
                if not self.name:
                    self.name = item.dist_name
                if not self.cost_per_item:
                    self.cost_per_item = item.dist_price

        if product:
            self.name = product.name
        if self.line_number is None:
            self.line_number = self.po.lines.count

        # Update currency to be based on the purchase order
        if self.cost_per_item:
            self.cost_per_item = Money(self.cost_per_item.amount, self.po.distributor.currency)

        return super(POLine, self).save(*args, **kwargs)


class InvoiceLine(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='invoice_lines')
    name = models.TextField(blank=True, null=True)
    barcode = models.CharField(max_length=50, blank=True, null=True)
    distributor_code = models.CharField(max_length=200, blank=True, null=True)
    quantity = models.IntegerField(blank=True, null=True)
    source_key = models.CharField(max_length=64, blank=True, null=True)
    source_line_number = models.PositiveIntegerField(blank=True, null=True)
    msrp = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', blank=True, null=True)
    cost_per_item = MoneyField(max_digits=8, decimal_places=4, default_currency='USD', blank=True, null=True,
                               currency_choices=CURRENCY_CHOICES_PURCHASING)
    subtotal = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', blank=True, null=True,
                          currency_choices=CURRENCY_CHOICES_PURCHASING)
    purchase_order_lines = models.ManyToManyField(POLine, related_name='invoice_lines', blank=True)

    class Meta:
        unique_together = ('po', 'source_key', 'source_line_number')

    def __str__(self):
        return f"{self.po.po_number}: {self.name}"


class PoInvoiceFile(models.Model):
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, blank=True, null=True)
    file = models.FileField(upload_to='media/', max_length=500)
    filename = models.CharField(max_length=200)
    processing = models.BooleanField(default=False)
    update_date = models.DateTimeField(blank=True)
    processed = models.BooleanField(default=False)
    line_count = models.IntegerField(default=0)

    @property
    def status(self):
        if self.processed:
            return "Processed"
        if self.processing:
            return "Processing"
        return "Unprocessed"

    def save(self, *args, **kwargs):
        if not self.update_date:
            self.update_date = datetime.datetime.now()
        if self.file:
            self.filename = os.path.basename(self.file.name)
        return super(PoInvoiceFile, self).save(*args, **kwargs)

    def __str__(self):
        return f"{self.filename} ({self.distributor.dist_name})"

    def process(self):
        from intake.distributors import acd, hobbytyme, kingsley, games_workshop, southern_hobby
        from openCGaT.management_util import email_report
        import csv
        self.processing = True
        self.save()
        try:
            if self.distributor.dist_name == "Southern Hobby":
                po, could_not_process_lines = southern_hobby.read_pdf_invoice(self)
            elif self.distributor == acd.get_dist_object():
                po, could_not_process_lines = acd.read_pdf_invoice(self)
            elif self.distributor == hobbytyme.get_dist_object():
                po, could_not_process_lines = hobbytyme.read_pdf_invoice(self)
            elif self.distributor == kingsley.get_dist_object():
                po, could_not_process_lines = kingsley.read_pdf_invoice(self)
            elif self.distributor == games_workshop.get_dist_object():
                po, could_not_process_lines = games_workshop.read_pdf_invoice(self)
            else:
                self.processing = False
                self.save(update_fields=['processing'])
                return  # Not a supported distributor
        except Exception:
            self.processing = False
            self.save(update_fields=['processing'])
            raise

        if self.po is None:
            self.po = po

        self.processing = False
        self.processed = True
        self.save()

        if could_not_process_lines:
            report_path = 'reports/lines_that_could_not_be_processed.csv'
            os.makedirs(os.path.dirname(report_path), exist_ok=True)
            with open(report_path, 'w', newline='') as csvfile:
                writer = csv.DictWriter(csvfile, could_not_process_lines[0].keys())
                writer.writeheader()
                writer.writerows(could_not_process_lines)

            email_report(f"{self.po}: {len(could_not_process_lines)} lines that could not be processed or have issues",
                         [report_path])


class PoShipment(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, blank=True, null=True, related_name='shipments')
    tracking_number = models.CharField(max_length=200, blank=True, null=True)
    carrier = models.CharField(max_length=200, blank=True, null=True)
    carrier_link = models.URLField(max_length=500, blank=True, null=True)
    nshift_uuid = models.CharField(max_length=200, blank=True, null=True)

    def __str__(self):
        return f"{self.po} - {self.tracking_number}"


class PoShipmentLine(models.Model):
    shipment = models.ForeignKey(PoShipment, on_delete=models.CASCADE, related_name='lines')
    quantity = models.IntegerField(default=0, help_text="no units")
    line_number = models.IntegerField(null=True, blank=True)
    unit_of_measure = models.CharField(max_length=50, null=True, blank=True)
    description = models.CharField(max_length=500, null=True, blank=True)
    unit_value = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    sku = models.CharField(max_length=100, null=True, blank=True, help_text="article no")

    def __str__(self):
        return f"{self.shipment} - {self.sku} ({self.quantity})"


class DistributorWarehouse(models.Model):
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    warehouse_name = models.CharField(max_length=200)
    warehouse_filename = models.CharField(max_length=200)

    def __str__(self):
        return self.distributor.dist_name + " " + self.warehouse_name


class ItemWarehouseAvailability(models.Model):
    dist_item = models.ForeignKey(DistItem, on_delete=models.CharField)
    based_on_file = models.ManyToManyField('DistributorInventoryFile')
    warehouse = models.ForeignKey(DistributorWarehouse, on_delete=models.CASCADE, blank=True, null=True)
    in_stock = models.BooleanField(default=True)


class DistributorInventoryFile(models.Model):
    distributor = models.ForeignKey(Distributor, on_delete=models.CASCADE)
    warehouse = models.ForeignKey(DistributorWarehouse, on_delete=models.CASCADE, blank=True, null=True)
    file = models.FileField(upload_to='media/', max_length=500, null=True, blank=True)
    filename = models.CharField(max_length=200, null=True, blank=True)
    processing = models.BooleanField(default=False)
    update_date = models.DateTimeField(blank=True)
    processed = models.BooleanField(default=False)
    line_count = models.IntegerField(default=0)
    items = models.ManyToManyField(DistItem, blank=True, related_name="inventory_files")

    def save(self, *args, **kwargs):
        if not self.update_date:
            self.update_date = datetime.datetime.now()
        if self.file:
            self.filename = os.path.basename(self.file.name)
        return super(DistributorInventoryFile, self).save(*args, **kwargs)

    def __str__(self):
        if self.warehouse:
            return self.distributor.dist_name + " " + self.warehouse.warehouse_name + " " + str(self.update_date)
        else:
            return self.distributor.dist_name + " " + str(self.update_date)

    def set_availability(self, item, warehouse, y_or_n, key="y"):
        availability, created = ItemWarehouseAvailability.objects.get_or_create(dist_item=item,
                                                                                warehouse=warehouse)
        if y_or_n is not None and str(y_or_n).strip().lower() == str(key).strip().lower():  # Item available in warehouse
            availability.in_stock = True
        else:
            availability.in_stock = False
        availability.save()

    def run_import(self):
        if not self.file:
            return
        if self.distributor.dist_name == "Games Workshop":
            import intake.distributors.games_workshop as games_workshop
            games_workshop.read_new_release_summary(self)

    def annotate_inventory(self):
        return self.items.annotate(
            annotated_product_id=F("product__id"),
            product_name=F("product__name"),
            product_slug=F("product__slug"),
            product_msrp=F("product__msrp"),
            product_map=F("product__map"),
        ).order_by("product_name")


class DistributorInventoryLine(models.Model):
    inventory_file = models.ForeignKey(DistributorInventoryFile, on_delete=models.CASCADE,
                                       related_name='inventory_lines')
    dist_item = models.ForeignKey(DistItem, on_delete=models.CASCADE)

    msrp = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True)
    dist_price = MoneyField(max_digits=8, decimal_places=2, default_currency='USD', null=True)
    orders_due = models.DateField(null=True, blank=True)
    announced = models.DateField(null=True, blank=True)
    expected = models.DateField(null=True, blank=True)
    quantity = models.IntegerField(null=True, blank=True)
    in_stock = models.BooleanField(null=True, blank=True)

    def __str__(self):
        return f"{self.dist_item} in {self.inventory_file}"


class PricingRule(models.Model):
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE)
    priority = models.IntegerField(default=0)
    publisher = models.ForeignKey('shop.Publisher', blank=True, null=True, on_delete=models.CASCADE)
    percent_of_msrp = models.IntegerField(default=100)
    use_MAP = models.BooleanField(default=False,
                                  help_text="Uses the MAP, if available, instead of a percent of the MSRP")

    def __str__(self):
        product_string = "Products"
        if self.publisher:
            product_string = "{} products".format(self.publisher)

        return "{}: {} are {}% of msrp".format(self.priority, product_string, self.percent_of_msrp)
    

class IntakeIgnore(models.Model):
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE)
    product = models.ForeignKey('shop.Product', on_delete=models.CASCADE)

    class Meta:
        unique_together = ('partner', 'product')

    def __str__(self):
        return f"{self.partner} ignores {self.product}"
