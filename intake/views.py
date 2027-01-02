import datetime

from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import render, get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from checkout.models import CheckoutLine, Cart
from partner.models import Partner, get_partner_or_401
from shop.forms import AddInventoryItemForm
from shop.models import Product, InventoryItem
from .distributors import acd
from .forms import RefreshForm, AddForm, UploadInventoryForm, POForm, POLineForm, PricingRuleForm, PrintForm, \
    UploadPoFileForm
from .image_generation import generate_product_sticker, generate_image_for_order
from .models import Distributor, DistItem, PurchaseOrder, POLine, InvoiceLine, PricingRule, DistributorInventoryFile, \
    PoInvoiceFile


def index(request, partner_slug):
    return intake_item_view(request, None, partner_slug)


@login_required
def intake_item_view(request, barcode, partner_slug):
    partner = get_object_or_404(Partner, slug=partner_slug)
    if request.user not in partner.administrators.all():
        raise PermissionDenied
    print(request.method)
    add_mode = False
    auto_print = False
    quantity = None
    auto_load = None
    dist_list = Distributor.objects.all()
    distributor = dist_list.first()

    po_id = None
    po = None

    if request.method == 'POST':
        print(request.POST)
        form = RefreshForm(request.POST, partner=partner)
        if form.is_valid():
            barcode = form.cleaned_data.get('barcode')
            add_mode = form.cleaned_data.get('add_mode')
            auto_print = form.cleaned_data.get('auto_print_mode')
            auto_load = form.cleaned_data.get('auto_load')
            quantity = form.cleaned_data.get('quantity')
            distributor = form.cleaned_data.get('distributor')
            po_id = form.cleaned_data.get('purchase_order')
            print(form.cleaned_data)
        else:
            print("FORM INVALID")
            print(form.errors)

    try:
        distributor = dist_list.get(dist_name=distributor)
    except Exception as e:
        print(e)

    cart_line_marked_ready = None
    dist_items = None
    local_product = None
    local_item = None
    count = None
    mfc_guess = None
    cat_guess = None
    print_x_on_load = 0
    if barcode:
        count = 0

        try:
            local_product = Product.objects.get(barcode=barcode)
            local_item = InventoryItem.objects.filter(partner=partner, product=local_product).first()
        except Product.DoesNotExist:
            pass
        except InventoryItem.DoesNotExist:
            pass

        if local_product:
            dist_items = DistItem.objects.filter(product=local_product)
        else: # If we have no product, check to see if any exist via barcode.
            dist_items = DistItem.objects.filter(dist_barcode=barcode)

        if local_item:
            reason = "Intake (no purchase order)"
            if add_mode:
                po = None
                if po_id and po_id != 'None':
                    po, created = PurchaseOrder.objects.get_or_create(partner=partner, po_number=po_id,
                                                                      distributor=distributor)
                    try:
                        po_item, po_item_created = POLine.objects.get_or_create(po=po, barcode=barcode)
                        po_item.received_quantity += quantity
                        po_item.save()
                        reason = "Intake: {}".format(po)
                    except Exception as e:
                        print(e)
                if quantity == 1:
                    cart_line_marked_ready = try_mark_cart_line_ready(local_item)
                if not cart_line_marked_ready:
                    # If not using this for an order, add item to inventory
                    local_item.adjust_inventory(quantity, reason=reason, purchase_order=po)
            count = local_item.get_inventory()
            if auto_print:
                print_x_on_load = quantity
        else:
            if add_mode:
                add_mode = 3
    context = {
        'refresh_form': RefreshForm(partner=partner),
        'add_form': AddForm(instance=local_product, partner=partner),
        'add_item_form': AddInventoryItemForm(instance=local_item, partner=partner, product=local_product),
        'dist_items': dist_items,
        'local_product': local_product,
        'local_item': local_item,
        'count': count,
        'add_mode': add_mode,
        'mfc_guess': mfc_guess,
        'cat_guess': cat_guess,
        'distributor': distributor,
        'dist_list': dist_list,
        'purchase_order': po_id,
        'po': po,
        'barcode': barcode,
        'auto_load': auto_load,
        'auto_print_enabled': auto_print,
        'partner': partner,
        'print_form': PrintForm(),  # We're not really using this form, mostly just for CSRF tokens.
        'print_x_on_load': print_x_on_load,
        'cart_line_marked_ready': cart_line_marked_ready,
    }
    if local_product:
        context.update(local_product.get_sold_info(partner=partner))

    return render(request, "intake/intake.html", context)


def try_mark_cart_line_ready(item: InventoryItem):
    """
    Gets a cart line to mark ready. May also split a line for multiple items.
    @param item:
    @return: The line marked as ready, or none if no line could be found.
    """
    # Get the first instance of a line where the item is not cancelled or fulfilled already.
    print("Attempting to find a line to mark as ready")
    not_ready_lines = CheckoutLine.objects.filter(item=item,
                                                  cart__status__in=[Cart.SUBMITTED, Cart.PAID],
                                                  cart__ready_for_pickup=False,
                                                  cancelled=False, ready=False, fulfilled=False
                                                  ).order_by("cart__date_submitted")
    print(not_ready_lines)
    line = not_ready_lines.first()
    if line is None:
        return None
    print("Marking this line as ready:", line)
    if line.quantity > 1:
        print("Splitting the line due to it's quantity")
        line = line.split(1)
    line.mark_ready()
    line.save()
    print("Marked ready! \n")
    return line


@login_required
def create_endpoint(request, partner_slug, barcode):
    partner = get_object_or_404(Partner, slug=partner_slug)
    if request.user not in partner.administrators.all():
        raise PermissionDenied
    if request.method == 'POST':
        print(request.POST)
        try:
            product = Product.objects.get(barcode=barcode)
        except Product.DoesNotExist:
            product = None
        form = AddForm(request.POST, instance=product, partner=partner)
        if form.is_valid():
            print("Form Valid")
            our_price = form.cleaned_data['our_price']
            try:
                new_product = form.save(commit=False)
                new_product.all_retail = True
                new_product.save()
                item = InventoryItem.objects.create(product=new_product, partner=partner, price=our_price,
                                                    default_price=our_price)
                item.save()
            except Product.DoesNotExist:
                return HttpResponse(status=201)
        else:
            print("FORM INVALID")
            print(form.errors)
            return HttpResponseBadRequest()


@login_required
def distributors(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    dist_data = {}
    context = {
        'partner': partner,
        'distributors': Distributor.objects.all().order_by('dist_name'),

    }
    return render(request, "intake/distributors.html", context)


@login_required
def distributor_home(request, partner_slug, distributor_id):
    partner = get_partner_or_401(request, partner_slug)
    form = UploadInventoryForm()
    distributor = get_object_or_404(Distributor, id=distributor_id)
    if request.POST:
        form = UploadInventoryForm(request.POST, request.FILES)
        if form.is_valid():
            inventory = form.save(commit=False)
            inventory.distributor = distributor
            inventory.save()
            return HttpResponseRedirect(
                reverse('distributor_home', kwargs={'partner_slug': partner.slug, 'distributor_id': distributor_id}))
        else:
            print(form.errors)
    context = {
        'partner': partner,
        'distributor': distributor,
        'inventories': DistributorInventoryFile.objects.filter(distributor=distributor).order_by('-update_date'),
        'form': form,
    }
    return render(request, "intake/distributor_home.html", context)


@login_required
def inventory_detail(request, partner_slug, distributor_id, inventory_id):
    partner = get_partner_or_401(request, partner_slug)
    distributor = get_object_or_404(Distributor, id=distributor_id)
    inventory = get_object_or_404(DistributorInventoryFile, id=inventory_id, distributor=distributor)

    items = inventory.items.all()

    potential_fields = [
        ('dist_number', 'Dist Number'),
        ('manufacturer', 'Manufacturer'),
        ('dist_name', 'Name'),
        ('msrp', 'MSRP'),
        ('map', 'MAP'),
        ('dist_price', 'Cost'),
        ('dist_barcode', 'Barcode'),
        ('in_stock', 'In Stock'),
        ('dist_description', 'Description'),
        ('quantity_per_pack', 'Qty/Pack'),
        ('weight_lbs', 'Weight (lbs)'),
        ('manually_entered', 'Manual'),
        ('orders_due', 'Orders Due'),
        ('announced', 'Announced'),
        ('expected', 'Expected'),
        ('import_timestamp', 'Imported At'),
    ]

    fields_to_show = []
    for field_name, label in potential_fields:
        queryset = items.exclude(**{f"{field_name}__isnull": True})
        if field_name in ['dist_number', 'dist_name', 'dist_barcode', 'dist_description']:
            queryset = queryset.exclude(**{field_name: ""})
        if queryset.exists():
            fields_to_show.append({'name': field_name, 'label': label})

    if items.filter(trade_range__isnull=False).exists():
        fields_to_show.append({'name': 'trade_range', 'label': 'Trade Range'})

    items_queryset = inventory.annotate_inventory().all()
    item_count = items_queryset.count()

    if item_count > 500:
        paginator = Paginator(items_queryset, 500)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)
        items_to_display = page_obj
    else:
        items_to_display = items_queryset
        page_obj = None

    rows = []
    for item in items_to_display:
        row = []
        for field in fields_to_show:
            val = getattr(item, field['name'])
            if field['name'] == 'trade_range':
                val = ", ".join([str(tr) for tr in val.all()])
            elif field['name'] == 'manufacturer' and val:
                mfc = val
                if mfc.publisher:
                    color = "blue"
                    url = "javascript:void(0)"
                else:
                    color = "red"
                    url = reverse('admin:intake_manufacturer_change', args=[mfc.id])
                val = {
                    'display': str(mfc),
                    'url': url,
                    'color': color,
                    'is_mfc': True
                }
            elif field['name'] == 'dist_name' and item.annotated_product_id:
                val = {
                    'dist_name': val,
                    'product_name': item.product_name,
                    'product_url': reverse('manage_product', kwargs={'partner_slug': partner.slug,
                                                                     'product_slug': item.product_slug}),
                    'is_product': True
                }
            elif isinstance(val, bool):
                val = "Yes" if val else "No"
            row.append(val)
        rows.append(row)

    context = {
        'partner': partner,
        'distributor': distributor,
        'inventory': inventory,
        'fields_to_show': fields_to_show,
        'rows': rows,
        'item_count': item_count,
        'page_obj': page_obj,
        'items_to_display': items_to_display,
    }
    return render(request, "intake/inventory_detail.html", context)


@csrf_exempt
def get_image(request, partner_slug, item_id):
    partner = get_partner_or_401(request, partner_slug)
    item = get_object_or_404(InventoryItem, id=item_id, partner=partner)
    image = generate_product_sticker(item)
    response = HttpResponse(content_type="image/png")
    image.save(response, "PNG")
    return response


@csrf_exempt
def get_order_image(request, partner_slug, checkoutline_id):
    partner = get_partner_or_401(request, partner_slug)
    line = CheckoutLine.objects.get(id=checkoutline_id)
    if partner != line.partner_at_time_of_submit:
        return HttpResponse(status=401)
    image = generate_image_for_order(line)
    response = HttpResponse(content_type="image/png")
    image.save(response, "PNG")
    return response


def pricing_rules_list(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    pricing_rules = PricingRule.objects.filter(partner=partner).order_by('priority')
    context = {
        'partner': partner,
        'rules': pricing_rules,
    }
    return TemplateResponse(request, "partner/pricing_rules.html", context)


def edit_rule(request, partner_slug, rule_id=None):
    partner = get_partner_or_401(request, partner_slug)

    form = PricingRuleForm()
    rule = None
    if rule_id:
        rule = get_object_or_404(PricingRule, id=rule_id)
        form = PricingRuleForm(instance=rule)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = PricingRuleForm(request.POST, instance=rule)
        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            new_rule = form.save(commit=False)
            new_rule.partner = partner
            new_rule.save()
            # redirect to a new URL:
            return HttpResponseRedirect(reverse("pricing_rules", kwargs={'partner_slug': partner.slug}))
    context = {
        'form': form,
        'partner': partner,

    }
    return TemplateResponse(request, "create_from_form.html", context)


def po_list(request, partner_slug, distributor_id=None):
    partner = get_partner_or_401(request, partner_slug)
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    purchase_orders = PurchaseOrder.objects.filter(partner=partner)
    distributor = None
    if distributor_id is not None:
        distributor = get_object_or_404(Distributor, id=distributor_id)
        purchase_orders = purchase_orders.filter(distributor=distributor)

    if not start_date and distributor is None:
        start_date = datetime.date.today() - datetime.timedelta(days=90)
    elif start_date:
        start_date = datetime.date.fromisoformat(start_date)  # Convert to format for template
    if end_date:
        end_date = datetime.date.fromisoformat(end_date)  # Convert to format for template

    if start_date or end_date:
        date_filter = Q()
        if start_date:
            date_filter &= Q(date__gte=start_date)
        if end_date:
            date_filter &= Q(date__lte=end_date)
        purchase_orders = purchase_orders.filter(Q(date__isnull=True) | date_filter)
    purchase_orders = purchase_orders.order_by('-date')
    context = {
        'partner': partner,
        'distributor': distributor,
        'po_list': purchase_orders,
        'filter_start': start_date,
        'filter_end': end_date,
    }
    return TemplateResponse(request, "purchase_order/po_list.html", context)


def edit_po(request, partner_slug, po_id=None):
    partner = get_partner_or_401(request, partner_slug)

    form = POForm()
    po = None
    if po_id:
        po = get_object_or_404(PurchaseOrder, po_number=po_id)
        form = POForm(instance=po)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = POForm(request.POST, instance=po)
        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            po = form.save(commit=False)
            po.partner = partner
            po.save()
            if po.po_number != po_id:
                # Move any lines to the new purchase order
                POLine.objects.filter(po__po_number=po_id).update(po=po)
            # redirect to a new URL:
            return HttpResponseRedirect(reverse("po_details",
                                                kwargs={'partner_slug': partner.slug,
                                                        'po_id': po.po_number}))
    context = {
        'form': form,
        'partner': partner,

    }
    return TemplateResponse(request, "create_from_form.html", context)


def po_details(request, partner_slug, po_id):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, po_number=po_id, partner=partner)
    form = None
    if request.method == "POST":
        form = UploadPoFileForm(request.POST, request.FILES)
        if form.is_valid():
            po_file = form.save(commit=False)
            po_file.po = po
            po_file.distributor = po.distributor
            po_file.save()
            messages.success(request, "File uploaded and will be processed soon.")
            return HttpResponseRedirect(reverse("po_details", kwargs={'partner_slug': partner.slug,
                                                                      'po_id': po.po_number}))
    else:
        form = UploadPoFileForm()
    context = {
        'partner': partner,
        'po': po,
        'lines': po.lines.order_by('line_number', po.distributor.get_secondary_sort_key()).all(),
        'form': form,
        'uploaded_files': po.poinvoicefile_set.all(),
    }
    return TemplateResponse(request, "purchase_order/po_details.html", context)


@require_POST
def reset_po_invoice_file(request, partner_slug, po_id, file_id):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, po_number=po_id, partner=partner)
    invoice_file = get_object_or_404(PoInvoiceFile, pk=file_id, po=po)
    invoice_file.processed = False
    invoice_file.processing = False
    invoice_file.save(update_fields=['processed', 'processing'])
    return HttpResponseRedirect(reverse("po_details", kwargs={'partner_slug': partner.slug,
                                                               'po_id': po.po_number}))


def edit_po_line(request, partner_slug, po_id, po_line_id=None):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, partner=partner, po_number=po_id)
    form = POLineForm(po=po)
    line = None
    if po_line_id:
        line = get_object_or_404(POLine, id=po_line_id, po=po)
        form = POLineForm(instance=line, po=po)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = POLineForm(request.POST, instance=line, po=po)
        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            invoice_line = form.cleaned_data['invoice_line']
            line = form.save(commit=False)
            line.po = po
            line.save()
            if invoice_line:
                invoice_line.purchase_order_lines.add(line)
            # redirect to a new URL:
            return HttpResponseRedirect(reverse("po_details", kwargs={'partner_slug': partner.slug,
                                                                      'po_id': po.po_number}))
    invoice_lines = list(form.fields['invoice_line'].queryset)

    def money_data(money):
        if money is None:
            return None
        return {'amount': str(money.amount), 'currency': str(money.currency)}

    invoice_line_data = [
        {
            'id': invoice_line.pk,
            'name': invoice_line.name,
            'barcode': invoice_line.barcode,
            'distributor_code': invoice_line.distributor_code,
            'quantity': invoice_line.quantity,
            'source_line_number': invoice_line.source_line_number,
            'msrp': money_data(invoice_line.msrp),
            'cost_per_item': money_data(invoice_line.cost_per_item),
            'subtotal': money_data(invoice_line.subtotal),
        }
        for invoice_line in invoice_lines
    ]
    context = {
        'form': form,
        'partner': partner,
        'line': line,
        'invoice_lines': invoice_lines,
        'invoice_line_data': invoice_line_data,
    }

    # I could consider moving this to the form, but then I wouldn't be able to add this to context.

    return TemplateResponse(request, "purchase_order/edit_po_line.html", context)


def delete_po(request, partner_slug, po_id, confirm=None):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, partner=partner, po_number=po_id)

    next_url = reverse("purchase_orders", kwargs={'partner_slug': partner.slug})
    if int(confirm) == 1:
        po.delete()
        print("Deleting and forwarding")
        print(next_url)
        return HttpResponseRedirect(next_url)

    else:
        context = {
            'item_name': "PO {} {} on {}".format(po.distributor, po.po_number, po.date),
            'confirm_url': reverse('delete_po', kwargs={
                'partner_slug': partner.slug,
                'po_id': po_id,
                'confirm': 1,
            }),
            'back_url': next_url,
        }
        return TemplateResponse(request, "confirm_delete.html", context=context)


def delete_po_line(request, partner_slug, po_id, po_line_id, confirm=None):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, partner=partner, po_number=po_id)

    next_url = reverse("po_details", kwargs={'partner_slug': partner.slug,
                                             'po_id': po_id})
    line = get_object_or_404(POLine, id=po_line_id, po=po)

    if int(confirm) == 1:
        line.delete()
        return HttpResponseRedirect(next_url)
    else:

        context = {
            'item_name': "{} from {}".format(line.name, line.po),
            'confirm_url': reverse('delete_po_line', kwargs={
                'partner_slug': partner.slug,
                'po_id': po_id,
                'po_line_id': po_line_id,
                'confirm': 1,
            }),
            'back_url': next_url,
        }
        return TemplateResponse(request, "confirm_delete.html", context=context)


def scan_item_to_po(request, partner_slug, po_id, barcode):
    partner = get_partner_or_401(request, partner_slug)
    po = get_object_or_404(PurchaseOrder, partner=partner, po_number=po_id)
    try:
        po_item, po_item_created = POLine.objects.get_or_create(po=po, barcode=barcode)
        po_item.received_quantity += 1
        po_item.save()
    except Exception as e:
        print(e)
    return HttpResponse(status=200)


def make_from_distributor(request, partner_slug, distributor_id, barcode):
    """ Makes a product from a distributor.
    """
    partner = get_partner_or_401(request, partner_slug)
    distributor = get_object_or_404(Distributor, id=distributor_id)

    # First, check that a product doesn't exist already.
    if Product.objects.filter(barcode=barcode).exists():
        return HttpResponseBadRequest("That product already exists")

    if distributor.dist_name != "ACD":
        return HttpResponseBadRequest("We only support acd at this time")

    info = acd.query_for_info(barcode, get_full=True)
    if not info:
        return HttpResponseBadRequest("We cannot find information on this product")

    product = Product.create_from_dist_info(info)

    return HttpResponseRedirect(reverse("edit_product",
                                        kwargs={'partner_slug': partner.slug,
                                                'product_slug': product.slug
                                                }
                                        )
                                )
