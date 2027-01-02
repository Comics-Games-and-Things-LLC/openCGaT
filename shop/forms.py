from django import forms
from django.contrib.admin.widgets import AdminDateWidget
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.forms import widgets
from django_select2 import forms as s2forms
from djmoney.forms import MoneyField
from treewidget.fields import TreeModelMultipleChoiceField

from game_info.models import Game, Faction, Attribute
from intake.models import Distributor
from partner.models import Partner
from shop.models import Product, Item, Category, MadeToOrder, InventoryItem, CustomChargeItem, Publisher, Collection


class NameWidget(s2forms.ModelSelect2Widget):
    search_fields = [
        "name__icontains",
    ]


class NamesWidget(s2forms.ModelSelect2MultipleWidget):
    search_fields = [
        "name__icontains",
    ]


class AddProductForm(forms.ModelForm):
    categories = TreeModelMultipleChoiceField(required=False, queryset=Category.objects.all(),
                                              settings={
                                                  'show_buttons': True, 'filtered': True},
                                              )

    categories.widget.attrs.update({'class': 'w-full'})

    publisher = forms.ModelChoiceField(Publisher.objects.all().order_by('name'), required=False, widget=NameWidget)
    games = forms.ModelMultipleChoiceField(Game.objects.all().order_by('name'), required=False, widget=NamesWidget)
    factions = forms.ModelMultipleChoiceField(Faction.objects.all().order_by('name'), required=False,
                                              widget=NamesWidget)
    attributes = forms.ModelMultipleChoiceField(Attribute.objects.all(), required=False, widget=NamesWidget)

    class Meta:
        model = Product
        fields = ['name', 'page_is_draft', 'page_is_template', 'all_retail',
                  'release_date', 'visible_on_release', 'purchasable_on_release', 'listed_on_release',
                  'preorder_or_secondary_release_date',
                  'visible_on_preorder_secondary', 'purchasable_on_preorder_secondary', 'listed_on_preorder_secondary',
                  'order_cutoff_for_shops_date',
                  'in_store_early_release_date',
                  'description',
                  'private_notes',
                  'publisher',
                  'barcode', 'needs_barcode_printed',
                  'publisher_sku', 'publisher_short_sku',
                  'msrp', 'map',
                  'weight', 'in_store_pickup_only',
                  'categories',
                  'games', 'editions', 'formats', 'factions', 'attributes',
                  ]
        widgets = {
            'release_date': AdminDateWidget(),
            'preorder_or_secondary_release_date': AdminDateWidget(),
            'in_store_early_release_date': AdminDateWidget(),
            'order_cutoff_for_shops_date': AdminDateWidget(),
        }

    def __init__(self, *args, **kwargs):
        partner = kwargs.pop('partner')
        super().__init__(*args, **kwargs)
        if not partner.retail_partner:
            # Remove all these retail only fields
            self.fields.pop('barcode')
            self.fields.pop('publisher_sku')
            self.fields.pop('publisher_short_sku')
            self.fields.pop('map')
            self.fields.pop('weight')
            self.fields.pop('in_store_pickup_only')
            self.fields.pop('all_retail')
        self.fields['name'].widget.attrs['class'] = 'w-full'
        self.fields['description'].widget.attrs['class'] = 'w-full'
        self.fields['private_notes'].widget.attrs['class'] = 'w-full'


class RelatedProductsForm(forms.ModelForm):
    replaced_by = forms.ModelChoiceField(Product.objects.filter(all_retail=True).order_by('name'),
                                         required=False, widget=NameWidget)
    contains_product = forms.ModelChoiceField(Product.objects.filter(all_retail=True).order_by('name'),
                                              required=False, widget=NameWidget)

    class Meta:
        model = Product
        fields = ['replaced_by', 'contains_product', 'contains_number',
                  ]


class AddInventoryItemForm(forms.ModelForm):
    class Meta:
        model = InventoryItem
        fields = ['current_inventory', 'preallocated_inventory', 'allow_backorders',
                  'price', 'default_price', 'in_store_only_price',
                  'shipping_fee_exempt', 'pin_at_pos',
                  'max_per_cart',
                  'featured', 'preallocated', 'allow_extra_preorders',
                  'enable_restock_alert', 'low_inventory_alert_threshold',
                  ]
        labels = {'shipping_fee_exempt': 'Exempt from shipping fee'}

    def __init__(self, *args, **kwargs):
        partner = kwargs.pop('partner')
        product = kwargs.pop('product')
        super().__init__(*args, **kwargs)
        if partner and product:
            self.fields['price'].initial = product.get_price_from_rule(partner)
            self.fields['default_price'].initial = product.get_price_from_rule(
                partner)


def invert_order_string(order_str):
    return order_str[1:] if order_str.startswith('-') else '-' + order_str


class FiltersForm(forms.Form):
    search = forms.CharField(required=False)
    in_stock_only = forms.BooleanField(required=False)
    allocated_only = forms.BooleanField(required=False)
    available_for_order_only = forms.BooleanField(required=False)

    SORT_RELEASE_DATE = "-release_date"
    SORT_PRICE = "price"
    SORT_ALPHABETICAL = "name"
    SORT_LAST_STOCKED = "-last_stocked_time"
    SORT_SOLD_LAST_12_MONTHS = "sold_last_12_months"
    SORT_SOLD_LAST_12_MONTHS_DESC = "-sold_last_12_months"

    SORT_OPTIONS = (
        (SORT_RELEASE_DATE, "Release Date, New-Old"),
        (invert_order_string(SORT_RELEASE_DATE), "Release Date, Old-New"),
        (SORT_ALPHABETICAL, "Name, A-Z"),
        (invert_order_string(SORT_ALPHABETICAL), "Name, Z-A"),
        (SORT_LAST_STOCKED, "Recent Arrivals, New-Old"),
        (invert_order_string(SORT_LAST_STOCKED), "Recent Arrivals, Old-New"),
        (SORT_PRICE, "Price, Low-High"),
        (invert_order_string(SORT_PRICE), "Price, High-Low"),
    )
    MANAGE_SORT_OPTIONS = (
        (SORT_SOLD_LAST_12_MONTHS, "Sold in Last 12 Months, Low-High"),
        (SORT_SOLD_LAST_12_MONTHS_DESC, "Sold in Last 12 Months, High-Low"),
    )

    order_by = forms.ChoiceField(
        choices=SORT_OPTIONS, required=False, initial=SORT_RELEASE_DATE)

    featured_products_only = forms.BooleanField(required=False)

    page_size = forms.IntegerField(
        required=False, widget=widgets.NumberInput(), initial=10)
    page_number = forms.IntegerField(
        required=False, widget=widgets.HiddenInput(), initial=1)

    categories = TreeModelMultipleChoiceField(required=False, queryset=Category.objects.all(),
                                              settings={
                                                  'show_buttons': False, 'filtered': True},
                                              )

    partner = forms.ModelChoiceField(Partner.objects.filter(hide=False).order_by('name'),
                                     to_field_name='slug', required=False)

    product_type = forms.MultipleChoiceField(choices=Item.PRODUCT_TYPES, widget=widgets.CheckboxSelectMultiple(),
                                             required=False)
    price_minimum = MoneyField(required=False)
    price_maximum = MoneyField(required=False)

    publisher = forms.ModelChoiceField(Publisher.objects.all().order_by('name'), required=False)
    game = forms.ModelChoiceField(Game.objects.all().order_by('name'), required=False)
    faction = forms.ModelChoiceField(Faction.objects.all().order_by('name').prefetch_related('game'), required=False)

    collection = forms.ModelChoiceField(Collection.objects.all().order_by('name'), required=False)

    distributor = forms.ModelChoiceField(Distributor.objects.all().order_by('dist_name'), required=False)

    out_of_stock_only = forms.BooleanField(required=False)
    sold_out_only = forms.BooleanField(required=False)
    restock_alert_only = forms.BooleanField(required=False)
    templates = forms.BooleanField(required=False)
    is_draft = forms.NullBooleanField(required=False)
    has_barcode = forms.NullBooleanField(required=False)
    missing_image = forms.BooleanField(required=False)
    exclude_backorders = forms.BooleanField(required=False, label="Exclude backorders")

    IN_STOCK_AND_UNKNOWN = 'in-stock-and-unknown'
    CONFIRMED_IN_STOCK = 'confirmed-in-stock'
    IN_STOCK_AT_DISTRO_OPTIONS = (
        ('', '---------'),
        (IN_STOCK_AND_UNKNOWN, 'In Stock and Unknown'),
        (CONFIRMED_IN_STOCK, 'Confirmed In stock'),
    )
    in_stock_at_distributor = forms.ChoiceField(
        choices=IN_STOCK_AT_DISTRO_OPTIONS, required=False, label="In stock at distributor")

    price_not_default = forms.BooleanField(required=False)
    has_in_store_only_price = forms.BooleanField(required=False)
    min_qty = forms.IntegerField(required=False, widget=widgets.NumberInput())
    max_qty = forms.IntegerField(required=False, widget=widgets.NumberInput())
    min_sold_last_12_months = forms.IntegerField(
        required=False, min_value=0, widget=widgets.NumberInput(), label="Minimum sold in last 12 months")
    max_sold_last_12_months = forms.IntegerField(
        required=False, min_value=0, widget=widgets.NumberInput(), label="Maximum sold in last 12 months")

    min_date = forms.DateField(required=False, widget=widgets.DateInput(attrs={'type': 'date'}))
    max_date = forms.DateField(required=False, widget=widgets.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, **kwargs):
        manage = kwargs.pop('manage')
        super(FiltersForm, self).__init__(*args, **kwargs)
        if manage:
            self.fields['order_by'].choices = self.SORT_OPTIONS + self.MANAGE_SORT_OPTIONS

        publisher = self.data.get('publisher')
        if publisher and not publisher.isnumeric():  # Validate in case we have invalid input
            publisher = None

        game = self.data.get('game')
        if game and not game.isnumeric():  # Validate in case we have invalid input
            game = None

        distributor = self.data.get('distributor')
        if distributor and not distributor.isnumeric():
            distributor = None

        if manage and distributor:
            self.fields['publisher'].queryset = Publisher.objects.filter(available_through_distributors=distributor
                                                                         ).order_by('name')

        if publisher:
            self.fields['game'].queryset = Game.objects.filter(publisher=publisher).order_by('name')
            self.fields['faction'].queryset = Faction.objects.filter(game__publisher=publisher).order_by(
                'name').prefetch_related('game')
        if game:
            self.fields['faction'].queryset = Faction.objects.filter(game=game).order_by(
                'name').prefetch_related('game')

        if not manage:
            self.fields.pop('distributor')
            self.fields.pop('out_of_stock_only')
            self.fields.pop('sold_out_only')
            self.fields.pop('restock_alert_only')
            self.fields.pop('templates')
            self.fields.pop('is_draft')
            self.fields.pop('has_barcode')
            self.fields.pop('missing_image')
            self.fields.pop('in_stock_at_distributor')
            self.fields.pop('exclude_backorders')
            self.fields.pop('price_not_default')
            self.fields.pop('has_in_store_only_price')
            self.fields.pop('min_qty')
            self.fields.pop('max_qty')
            self.fields.pop('min_sold_last_12_months')
            self.fields.pop('max_sold_last_12_months')
            self.fields.pop('min_date')
            self.fields.pop('max_date')


class AddMTOItemForm(forms.ModelForm):
    class Meta:
        model = MadeToOrder
        fields = ['needs_quote', 'digital_purchase_necessary', 'approx_lead', 'current_inventory', 'price',
                  'default_price', 'shipping_fee_exempt', 'pin_at_pos', 'external_url']
        labels = {'shipping_fee_exempt': 'Exempt from shipping fee'}


class CreateCustomChargeForm(forms.ModelForm):
    email = forms.CharField()

    class Meta:
        model = CustomChargeItem
        fields = ['product', 'price', 'description']

    def __init__(self, *args, **kwargs):
        partner = kwargs.pop('partner')

        super(CreateCustomChargeForm, self).__init__(*args, **kwargs)
        self.fields['product'].required = False
        self.fields['product'].queryset = (Product.objects.filter(all_retail=True) | Product.objects.filter(
            partner=partner)).order_by('name').distinct()

    def clean(self):
        cleaned_data = super().clean()
        try:
            user = User.objects.get(email=cleaned_data['email'])
        except Exception:
            raise ValidationError("Customer for email address does not exist")


class BulkEditItemsForm(FiltersForm):
    NO_ACTION = "No Action"
    UPDATE_PRICES = "Update Current Price"
    UPDATE_DEFAULT_PRICES = "Update Default Price"
    UPDATE_MSRP = "Update MSRP"
    UPDATE_BACKORDERS = "Update Backorderability"
    ENABLE_ALERT = "Enable Restock Alert"
    SET_IN_STORE_PRICE = "Set In-Store Price"
    CLEAR_IN_STORE_PRICE = "Clear In-Store Price"
    SET_DRAFT = "Set as Draft"
    SET_VISIBLE = "Set Visible"
    SET_PURCHASABLE = "Set Purchasable"
    SET_LISTED = "Set Listed"
    UPDATE_RELEASE_DATE = "Update Release Date"
    UPDATE_PREORDER_DATE = "Update Preorder Date"
    UPDATE_EARLY_RELEASE_DATE = "Update Early Release Date"

    ACTION_OPTIONS = (
        (NO_ACTION, NO_ACTION),
        (UPDATE_PRICES, UPDATE_PRICES),
        (UPDATE_DEFAULT_PRICES, UPDATE_DEFAULT_PRICES),
        (UPDATE_MSRP, UPDATE_MSRP),
        (UPDATE_BACKORDERS, UPDATE_BACKORDERS),
        (ENABLE_ALERT, ENABLE_ALERT),
        (SET_IN_STORE_PRICE, SET_IN_STORE_PRICE),
        (CLEAR_IN_STORE_PRICE, CLEAR_IN_STORE_PRICE),
        (SET_DRAFT, SET_DRAFT),
        (SET_VISIBLE, SET_VISIBLE),
        (SET_PURCHASABLE, SET_PURCHASABLE),
        (SET_LISTED, SET_LISTED),
        (UPDATE_RELEASE_DATE, UPDATE_RELEASE_DATE),
        (UPDATE_PREORDER_DATE, UPDATE_PREORDER_DATE),
        (UPDATE_EARLY_RELEASE_DATE, UPDATE_EARLY_RELEASE_DATE),
    )

    action_to_take = forms.ChoiceField(choices=ACTION_OPTIONS, required=False)
    price = MoneyField(required=False)
    price_multiplier = forms.DecimalField(required=False)
    base_on_msrp = forms.BooleanField(required=False)
    allow_backorders_update = forms.BooleanField(required=False)
    enable_restock_alert = forms.BooleanField(required=False)
    low_inventory_alert_threshold = forms.IntegerField(required=False)
    new_value_for_bool = forms.BooleanField(required=False, help_text="Use for Set as Draft, Visible, Purchasable, or Listed")
    new_date_value = forms.DateField(required=False, widget=widgets.DateInput(attrs={'type': 'date'}),
                                     help_text="Use for Update Date actions")


class ProductsForm(FiltersForm):
    products_with_no_items_only = forms.BooleanField(required=False)
