from django import forms
from django.contrib.admin.widgets import AdminDateWidget
from django.db.models import Q
from django_select2 import forms as s2forms

from dist_requests.models import DistRequestLine, DistRequest
from intake.models import Distributor, PurchaseOrder
from shop.models import Product


class RequestNameWidget(s2forms.ModelSelect2Widget):
    search_fields = [
        "request_name__icontains",
    ]


class ProductNameWidget(s2forms.ModelSelect2Widget):
    search_fields = [
        "name__icontains",
    ]


class DistRequestLineForm(forms.ModelForm):
    distributor = forms.ModelChoiceField(Distributor.objects.all().order_by('dist_name'), required=False,
                                         help_text="Set if not selecting an existing request",
                                         widget=s2forms.ModelSelect2Widget(
                                             search_fields=['dist_name__icontains'],
                                         ))
    request_name = forms.CharField(max_length=300, required=False,
                                   help_text="Set if not selecting an existing request")
    is_allocation = forms.BooleanField(required=False,
                                       help_text="Set if not selecting an existing request")
    date = forms.DateField(required=False,
                           help_text="Set if not selecting an existing request",
                           widget=AdminDateWidget)

    class Meta:
        model = DistRequestLine
        fields = ['request', 'quantity', 'notes']
        widgets = {
            'request': RequestNameWidget(
                attrs={'required': False,
                       'help_text': 'Select a request or enter a new one below'},
            ),
        }

    def __init__(self, *args, **kwargs):
        super(DistRequestLineForm, self).__init__(*args, **kwargs)
        self.fields['request'].required = False

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data['request']:
            return cleaned_data
        if not cleaned_data['distributor'] and cleaned_data['date'] and cleaned_data['request_name']:
            raise forms.ValidationError("Distributor, Date, and Request Name are required if no request is selected")
        if DistRequest.objects.filter(distributor=cleaned_data['distributor'],
                                      request_name=cleaned_data['request_name']).exists():
            self.add_error('request_name', "Request name already exists for this distributor")
        return cleaned_data

    def save(self, *args, **kwargs):
        partner = kwargs.pop('partner')
        product = kwargs.pop('product')
        print(self.cleaned_data['request'])
        if self.cleaned_data['request'] is None:
            self.cleaned_data['request'] = DistRequest.objects.create(request_name=self.cleaned_data['request_name'],
                                                                      distributor=self.cleaned_data['distributor'],
                                                                      date=self.cleaned_data['date'],
                                                                      is_allocation=self.cleaned_data['is_allocation'],
                                                                      partner=partner)
        saved_instance = super(DistRequestLineForm, self).save(commit=False)
        saved_instance.request = self.cleaned_data['request']
        saved_instance.partner = partner
        saved_instance.product = product
        saved_instance.save()
        return saved_instance


class DistRequestEditForm(forms.ModelForm):
    class Meta:
        model = DistRequest
        fields = ['distributor', 'purchase_order', 'request_name', 'date', 'is_allocation', 'resolved']

    def __init__(self, *args, **kwargs):
        self.partner = kwargs.pop('partner')
        super().__init__(*args, **kwargs)
        self.fields['purchase_order'].queryset = PurchaseOrder.objects.filter(partner=self.partner).order_by(
            '-date', 'po_number'
        )

    def clean_request_name(self):
        request_name = self.cleaned_data['request_name']
        distributor = self.cleaned_data.get('distributor')
        requests = DistRequest.objects.filter(
            partner=self.partner, distributor=distributor, request_name=request_name
        )
        if self.instance.pk:
            requests = requests.exclude(pk=self.instance.pk)
        if requests.exists():
            raise forms.ValidationError("Request name already exists for this distributor")
        return request_name


class DistRequestLineEditForm(forms.ModelForm):
    class Meta:
        model = DistRequestLine
        fields = ['product', 'quantity', 'notes']
        widgets = {
            'product': ProductNameWidget,
        }

    def __init__(self, *args, **kwargs):
        partner = kwargs.pop('partner')
        self.dist_request = kwargs.pop('dist_request')
        super().__init__(*args, **kwargs)
        self.fields['product'].queryset = Product.objects.filter(
            Q(partner=partner) | Q(partner__isnull=True)
        ).order_by('name')

    def clean_product(self):
        product = self.cleaned_data['product']
        lines = DistRequestLine.objects.filter(request=self.dist_request, product=product)
        if self.instance.pk:
            lines = lines.exclude(pk=self.instance.pk)
        if lines.exists():
            raise forms.ValidationError("This product is already on the request")
        return product
