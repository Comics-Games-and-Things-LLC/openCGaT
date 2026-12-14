import datetime
import json
from _decimal import Decimal
from collections import Counter
from decimal import InvalidOperation
from typing import Any

import pytz
import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Prefetch, OuterRef, Subquery, F, Sum, Max, Exists, Q
from django.http import HttpResponse, JsonResponse, HttpResponseRedirect, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from djmoney.money import Money

import discount_codes.views
from box_counter.models import BoxInventory
from digitalitems.models import DigitalItem
from discount_codes.models import DiscountCode
from intake.models import POLine, IntakeIgnore
from partner.models import get_partner_or_401, Partner
from shop.models import CustomChargeItem, Product, Item, InventoryItem, Category
from shop.serializers import ItemSerializer
from .forms import PickupForm, EmailForm, BillingAddressForm, PaymentMethodForm, ShippingAddressForm, FiltersForm, \
    TrackingInfoForm, PartnerCommentsForm
from .models import Cart, CheckoutLine, StripeCustomerId, StripePaymentIntent, other_items_for_customer
from .serializers import CartSerializer, get_pos_props, get_active_cart, get_pos_cart_list, serialize_pos_item
from payments.models import StripePayment


@csrf_exempt
def json_cart(request):
    response = {}
    if request.cart.id is not None:
        response = CartSerializer(request.cart).data
    response['buttonItems'] = []
    if request.method == 'POST':
        data = json.loads(request.body)
        try:
            item_ids = data['buttonItems']
            for item in Item.objects.filter(id__in=item_ids):
                response['buttonItems'].append(ItemSerializer(item, context={'cart': request.cart}).data)
        except KeyError:
            pass
    return JsonResponse(response)


@csrf_exempt
def add_to_cart(request, item_id, quantity=1):
    try:
        item = get_object_or_404(Item, id=item_id)
        line, _ = request.cart.add_item(item, quantity)
        if isinstance(item, DigitalItem) \
                and item.pay_what_you_want and request.method == 'POST':
            print(request.body)
            body = json.loads(request.body)
            user_price = Money(Decimal(body['price']), "USD")
            if user_price >= item.price:
                try:
                    line.price_per_unit_override = user_price
                    print("Saved item at pwyw price!")
                    line.save()
                except KeyError:
                    pass
        return HttpResponse(status=200)
    except Exception as e:
        print(e)
    return HttpResponse(status=400)


def remove_from_cart(request, item_id):
    try:
        request.cart.remove_from_cart(item_id)
        return HttpResponse(status=200)
    except Exception as e:
        print(e)
    return HttpResponse(status=400)


def update_quantity(request, item_id, quantity):
    try:
        request.cart.update_quantity(item_id=item_id, quantity=quantity)
        return HttpResponse(status=200)
    except Exception as e:
        return HttpResponse(status=400)


def view_cart(request):
    return TemplateResponse(request, "checkout/view_cart.html")


def checkout_start(request):
    request.cart.freeze()
    context = {
        'next_view': request.cart.next_checkout_view(view=Cart.V_START, user=request.user),
    }
    return TemplateResponse(request, "checkout/checkout_start.html", context=context)


def checkout_react(request):
    context = {
        'props': {},
    }
    return TemplateResponse(request, "checkout/react_checkout.html", context=context)


def checkout_delivery_method(request):
    '''
    This view allows the user to select a delivery method (in store pickup or shipping)
    and if in-store, which store to pick up from.
    :param request:
    :return:
    '''
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse('checkout_start'))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse('checkout_login'))

    form = PickupForm(instance=request.cart)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = PickupForm(request.POST, instance=request.cart)

        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            form.save()
            # redirect to a new URL:
            next_view = request.cart.next_checkout_view(view=Cart.V_DELIVERY_METHOD, user=request.user)

            return HttpResponseRedirect(reverse(next_view))

    context = {
        'form': form,
    }
    return TemplateResponse(request, "checkout/checkout_pickup_in_store.html", context=context)


def checkout_login(request):
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse('checkout_start'))
    form = EmailForm(instance=request.cart)
    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = EmailForm(request.POST, instance=request.cart)
        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            form.save()
            cart = request.cart
            code = cart.discount_code
            if code:
                code.validate_code_for_cart(cart)
            # redirect to a new URL:
            next_view = request.cart.next_checkout_view(view=Cart.V_LOGIN, user=request.user)

            return HttpResponseRedirect(reverse(next_view))

    context = {
        'form': form,
    }
    return TemplateResponse(request, "checkout/checkout_login.html", context=context)


def checkout_billing_addr(request):
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse('checkout_start'))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse('checkout_login'))
    if not request.cart.is_shipping_set():
        return HttpResponseRedirect(reverse(Cart.V_DELIVERY_METHOD))

    billing_form = BillingAddressForm(instance=request.cart.billing_address)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        billing_form = BillingAddressForm(data=request.POST, instance=request.cart.billing_address)

        # check whether it's valid:
        if billing_form.is_valid():
            # process the data in form.cleaned_data as required
            request.cart.billing_address = billing_form.save()
            request.cart.tax_error = False
            request.cart.save()
            # redirect to a new URL:
            next_view = request.cart.next_checkout_view(view=Cart.V_BILLING_ADDRESS, user=request.user)

            return HttpResponseRedirect(reverse(next_view))

    context = {
        'billing_form': billing_form,
    }
    return TemplateResponse(request, "checkout/checkout_billing_addr.html", context=context)


def checkout_payment_method(request):
    '''
    This form asks the users for their payment method, and the store to pay in.
    :param request:
    :return: redirects to done
    '''
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse('checkout_start'))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse('checkout_login'))
    if not request.cart.is_shipping_set():
        return HttpResponseRedirect(reverse(Cart.V_DELIVERY_METHOD))

    payment_form = PaymentMethodForm(instance=request.cart)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        payment_form = PaymentMethodForm(request.POST, instance=request.cart)

        # check whether it's valid:
        if payment_form.is_valid():
            # process the data in form.cleaned_data as required
            payment_form.save()
            # redirect to a new URL:
            next_view = request.cart.next_checkout_view(view=Cart.V_PAYMENT_METHOD, user=request.user)
            return HttpResponseRedirect(reverse(next_view))

    context = {
        'payment_form': payment_form,
    }
    return TemplateResponse(request, "checkout/checkout_payment_method.html", context=context)


def checkout_pay_online(request):
    '''
    This form allows the user to pay online via credit card
    :param request:
    :return:
    '''

    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse(Cart.V_START))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse(Cart.V_LOGIN))
    if not request.cart.is_shipping_set():
        return HttpResponseRedirect(reverse(Cart.V_DELIVERY_METHOD))
    if not request.cart.is_payment_method_set():
        return HttpResponseRedirect(reverse(Cart.V_PAYMENT_METHOD))
    if not request.cart.can_get_tax():
        return HttpResponseRedirect(reverse(Cart.V_BILLING_ADDRESS))

    request.cart.final_ship = request.cart.get_shipping()
    request.cart.final_tax = request.cart.get_tax(final=True)
    request.cart.final_total = request.cart.get_final_less_tax() + request.cart.final_tax
    request.cart.save()

    context = {
        'final_tax': request.cart.final_tax,
        'final_total': request.cart.final_total,
    }
    return TemplateResponse(request, "checkout/checkout_pay_online.html", context=context)


def checkout_shipping_address(request):
    '''
    This form asks the user their shipping address.
    :param request:
    :return:
    '''
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse('checkout_start'))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse('checkout_login'))
    form = ShippingAddressForm(instance=request.cart.shipping_address)

    if request.method == 'POST':
        print(request.POST)
        # create a form instance and populate it with data from the request:
        form = ShippingAddressForm(data=request.POST, instance=request.cart.shipping_address)
        print(form.is_bound)
        # check whether it's valid:
        if form.is_valid():
            print("Form valid")
            # process the data in form.cleaned_data as required
            request.cart.shipping_address = form.save()
            request.cart.tax_error = False
            request.cart.save()
            # redirect to a new URL:
            next_view = request.cart.next_checkout_view(view=Cart.V_SHIPPING_ADDR, user=request.user)

            return HttpResponseRedirect(reverse(next_view))
        else:
            print("Form invalid")
            for field in form:
                print("Field Error:", field.name, field.errors)
            print(form.errors)

    context = {
        'form': form,
    }
    return TemplateResponse(request, "checkout/checkout_delivery.html", context=context)


def checkout_done(request):
    print(request.cart)
    if not request.cart.is_frozen:
        return HttpResponseRedirect(reverse(Cart.V_START))
    if not request.cart.is_account_set():
        return HttpResponseRedirect(reverse(Cart.V_LOGIN))
    if not request.cart.is_shipping_set():
        return HttpResponseRedirect(reverse(Cart.V_DELIVERY_METHOD))
    if not request.cart.is_payment_set():
        return HttpResponseRedirect(reverse(Cart.V_PAYMENT_METHOD))
    if not request.cart.is_billing_addr_required() and request.cart.billing_address:
        return HttpResponseRedirect(reverse(Cart.V_BILLING_ADDRESS))

    request.cart.submit()
    print(request.cart)
    context = {'order_id': request.cart.id}
    return TemplateResponse(request, "checkout/checkout_done.html", context=context)


def checkout_complete(request, order_id):
    """
    Landing page for checkout 2.0 complete
    :param request:
    :param order_id:
    :return:
    """
    old_cart = Cart.objects.get(id=order_id)

    context = {'order': old_cart}
    return TemplateResponse(request, "checkout/checkout_done.html", context=context)


@login_required
def past_orders(request):
    orders = Cart.submitted.filter(owner=request.user).order_by('date_submitted')
    context = {'past_orders': orders,
               'other_items_for_customer': other_items_for_customer(request.user),
               }
    return TemplateResponse(request, "checkout/past_orders.html", context=context)


def past_order_details(request, cart_id):
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        if past_cart.owner and past_cart.owner != request.user and not request.user.is_staff:
            return redirect(f"{settings.LOGIN_URL}?next={request.path}")
        context = {'past_cart': past_cart}
        return TemplateResponse(request, "checkout/order_details.html", context=context)
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@require_POST
@csrf_exempt
def stripe_webhook(request):
    return HttpResponse(status=200)

    payload = request.body
    sig_header = request.META['HTTP_STRIPE_SIGNATURE']
    event = None

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_ENDPOINT_SECRET
        )
    except ValueError as e:
        # Invalid payload
        print(e)
        return HttpResponse(status=400)
    except stripe.SignatureVerificationError as e:
        # Invalid signature
        print(e)
        return HttpResponse(status=400)

    # Handle the event
    print(event.type)
    if event.type == 'payment_intent.succeeded':
        payment_intent = event.data.object  # contains a stripe.PaymentIntent
        payment_intent_object = StripePaymentIntent.objects.get(id=payment_intent.id)
        payment_intent_object.try_mark_captured()
        print('PaymentIntent was successful!')

    elif event.type == 'payment_method.attached':
        payment_method = event.data.object  # contains a stripe.PaymentMethod
        print('PaymentMethod was attached to a Customer!')
    # ... handle other event types
    elif event.type == 'charge.succeeded':
        payment_intent_id = event.data.object.payment_intent  # contains a stripe.PaymentIntent
        charge = event.data.object  # contains a stripe.Charge
        payment_intent_object = StripePaymentIntent.objects.get(id=payment_intent_id)
        payment_intent_object.try_mark_captured()
    else:
        # Unexpected event type
        return HttpResponse(status=400)

    return HttpResponse(status=200)


@login_required
def partner_orders(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug=partner_slug)

    lines = CheckoutLine.objects.filter(partner_at_time_of_submit=partner)
    orders = Cart.submitted.filter(lines__in=lines) \
             | Cart.submitted.filter(payment_partner=partner, payment_method=Cart.PAY_IN_STORE) \
             | Cart.submitted.filter(pickup_partner=partner, delivery_method=Cart.PICKUP_ALL)
    orders = orders.distinct()

    form = FiltersForm()

    # https://medium.com/apollo-data-solutions-blog/django-initial-values-for-a-bound-form-fde7b363f79e
    if request.method == 'GET':
        if len(request.GET):  # If there's actually data, use that data.
            form = FiltersForm(request.GET)
        orders = form.get_orders(orders)

    orders = orders.order_by('-date_submitted')
    paginator = Paginator(orders, 10)
    page_number = int(request.GET.get('page_number', 1))
    page = paginator.get_page(page_number)

    context = {
        'page': page,
        'filters_form': form,
        'page_number': int(page_number),
        'partner': partner,
    }
    return TemplateResponse(request, "checkout/partner_orders.html", context=context)


def partner_order_details(request, partner_slug, cart_id):
    partner = get_object_or_404(Partner, slug=partner_slug)
    if request.user not in partner.administrators.all():
        return HttpResponseRedirect(
            reverse("past_order_details", kwargs={'cart_id': cart_id})
        )
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        form = TrackingInfoForm(instance=past_cart)

        context = {'past_cart': past_cart, 'partner': partner, 'form': form}

        if request.method == 'POST':
            # create a form instance and populate it with data from the request:
            form = TrackingInfoForm(request.POST, instance=past_cart)
            context['form'] = form
            # check whether it's valid:
            if form.is_valid():
                # process the data in form.cleaned_data as required

                past_cart = form.save()
                barcode_counts = Counter(form.cleaned_data.get('used_box_barcodes', "").split(";"))
                for barcode, count in barcode_counts.items():
                    if not BoxInventory.objects.filter(barcode=barcode).exists():
                        continue
                    box = BoxInventory.objects.get(barcode=barcode)
                    if not barcode:
                        continue
                    existing = past_cart.used_boxes.filter(box__barcode=barcode).count()
                    if existing > count:
                        continue
                    for i in range(count - existing):
                        past_cart.used_boxes.create(box=box)
                        box.current_inventory -= 1
                        box.save()
                    print(barcode, count)

                past_cart.mark_shipped()
                print(past_cart)
        context['comments_form'] = PartnerCommentsForm(instance=past_cart)
        context['other_items_for_customer'] = past_cart.get_other_items_for_customer(paid_only=True)
        return TemplateResponse(request, "checkout/partner_order_details.html", context=context)
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def partner_order_printout(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        past_cart.invoice_been_printed = True
        past_cart.save()
        context = {'past_cart': past_cart, 'partner': partner}
        context['other_items_for_customer'] = past_cart.get_other_items_for_customer(paid_only=True)
        return TemplateResponse(request, "checkout/partner_order_printout.html", context=context)
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def partner_order_mark_paid(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        if past_cart.payment_partner.id is not partner.id:
            return HttpResponse(status=403)
        past_cart.pay()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def partner_order_mark_completed(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        if past_cart.pickup_partner.id != partner.id:
            return HttpResponse(status=403)
        past_cart.mark_completed()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def partner_order_ready_for_pickup(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        if past_cart.pickup_partner.id != partner.id:
            return HttpResponse(status=403)
        past_cart.mark_ready_for_pickup()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def past_order_mark_cancelled(request, cart_id, partner_slug=None):
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        if partner_slug:
            get_partner_or_401(request, partner_slug=partner_slug)
        elif request.user != past_cart.owner:
            return HttpResponse(status=403)
        past_cart.cancel()
        if partner_slug:
            return HttpResponseRedirect(
                reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
        else:
            return HttpResponseRedirect(
                reverse('past_order_details', kwargs={'cart_id': cart_id}))

    except Cart.DoesNotExist:
        return HttpResponse(status=404)


@login_required
def saved_cards(request):
    cards = None
    customer = None
    if hasattr(request.user, 'stripe_id'):
        pass
    else:
        StripeCustomerId.objects.create(user=customer, id=stripe.Customer.create())

    cards = stripe.PaymentMethod.list(
        customer=request.user.stripe_id.id,
        type="card",
    )
    intent = stripe.SetupIntent.create(
        customer=request.user.stripe_id.id,
    )
    context = {
        'cards': cards,
        'intent': intent,
        'publishableAPIKey': settings.STRIPE_PUBLIC_KEY,

    }

    return TemplateResponse(request, "account/saved_cards.html", context=context)


@login_required
def remove_card(request, card_id):
    if hasattr(request.user, 'stripe_id'):
        cards = stripe.PaymentMethod.list(
            customer=request.user.stripe_id.id,
            type="card",
        )
        for card in cards.data:
            if card.id == card_id:
                stripe.PaymentMethod.detach(
                    card_id
                )

    return HttpResponseRedirect(reverse('saved_cards'))


def pos(request, partner_slug, cart_id=None):
    partner = get_partner_or_401(request, partner_slug)
    context = {
        'partner': partner,
        'props': get_pos_props(partner, cart_id),
    }
    return TemplateResponse(request, "checkout/pos.html", context=context)


def pos_create_cart(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.create(at_pos=True, payment_partner=partner, payment_method=Cart.PAY_IN_STORE,
                               pickup_partner=partner, delivery_method=Cart.PICKUP_ALL, site=partner.site)

    return JsonResponse({'id': cart.id})


def pos_add_item(request, partner_slug, cart_id, barcode):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if cart.is_paid or cart.is_cancelled:
        return HttpResponseNotFound
    product = Product.objects.get(barcode=barcode)

    items = InventoryItem.objects.filter(product=product)
    if partner:
        items = items.filter(partner=partner)
    items = items.order_by('price')
    in_stock = items.filter(current_inventory__gt=0)
    item = in_stock.first() if in_stock.exists() else items.last()

    add_item_to_pos_cart(cart, item)

    return HttpResponse(status=200)


def add_item_to_pos_cart(cart, item):
    if cart.is_submitted:
        old_at_pos = cart.at_pos
        cart.at_pos = True
        cart.save()
        try:
            cart.add_item(item)
            if item:
                note = f"{item.product.name} was added at the POS {datetime.datetime.now()}."
                if cart.private_comments:
                    cart.private_comments += "\n" + note
                else:
                    cart.private_comments = note
        finally:
            cart.at_pos = old_at_pos
            cart.save()
    else:
        cart.add_item(item)


def pos_add_pinned_item(request, partner_slug, cart_id, item_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = get_object_or_404(Cart, id=cart_id)
    if cart.is_paid or cart.is_cancelled:
        return HttpResponseNotFound()
    item = get_object_or_404(Item, id=item_id, partner=partner, pin_at_pos=True)
    add_item_to_pos_cart(cart, item)
    return HttpResponse(status=200)


POS_SEARCH_LIMIT = 20


def pos_search_items(request, partner_slug):
    """Search all of the partner's items (pinned or not) by product name or barcode."""
    partner = get_partner_or_401(request, partner_slug)
    query = request.GET.get('q', '').strip()
    if not query:
        return JsonResponse({'results': []})
    items = Item.objects.filter(partner=partner).select_related('product')
    for word in query.split():
        items = items.filter(Q(product__name__icontains=word) | Q(product__barcode__iexact=word))
    items = items.order_by('product__name', 'id')[:POS_SEARCH_LIMIT]
    return JsonResponse({'results': [serialize_pos_item(item) for item in items]})


def pos_add_any_item(request, partner_slug, cart_id, item_id):
    """Add any of the partner's items (found via search) to the cart, whether or not it is pinned."""
    partner = get_partner_or_401(request, partner_slug)
    cart = get_object_or_404(Cart, id=cart_id)
    if cart.is_paid or cart.is_cancelled:
        return HttpResponseNotFound()
    item = get_object_or_404(Item, id=item_id, partner=partner)
    add_item_to_pos_cart(cart, item)
    return HttpResponse(status=200)


@require_POST
def pos_set_item_pinned(request, partner_slug, item_id, pinned):
    partner = get_partner_or_401(request, partner_slug)
    item = get_object_or_404(Item, id=item_id, partner=partner)
    item.pin_at_pos = bool(pinned)
    item.save(update_fields=['pin_at_pos'])
    return JsonResponse(serialize_pos_item(item))


def pos_suggest_owner(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    if request.method == "POST":
        body = json.loads(request.body.decode('utf-8'))
        email = body['email']
        print(email)
        if email.strip() == "":
            return JsonResponse({'users': []})
        users = User.objects.filter(emailaddress__email__icontains=email).distinct()
        users = users | User.objects.filter(username__icontains=email).distinct()
        users = users.distinct()
        print(users)
        serialized_users = []
        for user in users[:5]:
            serialized_users.append({
                "username": user.username,
                "email": user.email,
            })
        return JsonResponse({'users': serialized_users})
    return HttpResponse(status=400)


def pos_set_owner(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if request.method == "POST":
        body = json.loads(request.body.decode('utf-8'))
        email = body['email']
        print(email)
        if " " in email:
            return HttpResponse(status=400)
        try:
            user = User.objects.get(emailaddress__email=email)
            cart.owner = user
            print("Set Owner")
        except Exception:

            cart.email = email
            print("Set Email instead of owner")

        cart.save()
        return HttpResponse(status=200)
    return HttpResponse(status=400)


def pos_clear_owner(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if cart.status == Cart.COMPLETED:
        return HttpResponse(status=400)
    cart.owner = None
    cart.email = None
    cart.save()
    return HttpResponse(status=200)


def pos_set_code(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if request.method == "POST":
        body = json.loads(request.body.decode('utf-8'))
        code = body['code']
        print(code)
        if " " in code:
            return HttpResponse(status=200)
        return discount_codes.views.apply_code(request, code, cart)
    return HttpResponse(status=400)


def pos_add_custom(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = get_object_or_404(Cart, id=cart_id)
    if request.method == "POST":
        body = json.loads(request.body.decode('utf-8'))
        product, _ = Product.objects.get_or_create(name="Custom Item or Service")
        price = Money(body['price'], 'USD')
        custom_charge_item = CustomChargeItem.objects.create(partner=partner, product=product,
                                                             price=price, default_price=price,
                                                             description=body['description'])
        custom_charge_item.save()

        # Add item to  cart
        cart.add_item(custom_charge_item)
        return HttpResponse(status=200)
    return HttpResponse(status=400)


def pos_pay_cash(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if cart.payment_partner != partner:
        return HttpResponse(status=403)

    if cart.status != cart.SUBMITTED:
        cart.submit()
    amount = cart.final_total.amount
    if request.method == "POST":
        body = json.loads(request.body.decode('utf-8'))
        amount = body['amount']

    print(amount)
    if amount is not None:
        cart.pay_amount(amount, cash=True)
        return HttpResponse(status=200)
    else:
        return HttpResponse(status=400)


def pos_mark_complete(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if cart.pickup_partner != partner:
        return HttpResponse(status=403)
    if cart.mark_completed():
        return HttpResponse(status=200)
    return HttpResponse(status=400)


def _pos_terminal_cart(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = get_object_or_404(Cart, pk=cart_id)
    if cart.payment_partner_id != partner.id:
        return partner, None, HttpResponse(status=403)
    return partner, cart, None


def _pos_terminal_payment(partner, cart, payment_id):
    payment = get_object_or_404(StripePayment, pk=payment_id, cart=cart)
    if not payment.terminal_reader_id:
        return None, None
    reader = _pos_terminal_reader(partner, payment.terminal_reader_id)
    if reader is None:
        return None, None
    return payment, reader


def _pos_terminal_reader(partner, reader_id):
    if not partner.stripe_location_id:
        return None
    try:
        reader = stripe.terminal.Reader.retrieve(reader_id)
    except stripe.InvalidRequestError:
        return None
    if reader.location != partner.stripe_location_id:
        return None
    return reader


def _pos_terminal_request_body(request, allow_empty=False):
    if allow_empty and not request.body:
        return {}
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _pos_terminal_stripe_error(error):
    return JsonResponse({"error": str(error)}, status=502)


@require_GET
def pos_terminal_readers(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    if not partner.stripe_location_id:
        return JsonResponse({"readers": []})
    try:
        readers = stripe.terminal.Reader.list(location=partner.stripe_location_id, limit=100).data
    except stripe.StripeError as error:
        return _pos_terminal_stripe_error(error)
    return JsonResponse({
        "readers": [
            {
                "id": reader.id,
                "label": reader.label,
                "status": reader.status,
                "device_type": reader.device_type,
                "simulated": (reader.device_type or "").startswith("simulated_"),
            }
            for reader in readers
        ]
    })


@require_POST
def pos_terminal_charge(request, partner_slug, cart_id):
    partner, cart, response = _pos_terminal_cart(request, partner_slug, cart_id)
    if response:
        return response
    body = _pos_terminal_request_body(request)
    if body is None or "amount" not in body or "reader_id" not in body:
        return JsonResponse({"error": "An amount and reader_id are required."}, status=400)
    try:
        amount = Decimal(str(body["amount"]))
    except (InvalidOperation, TypeError, ValueError):
        return JsonResponse({"error": "Invalid payment amount."}, status=400)
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        return JsonResponse({"error": "Invalid payment amount."}, status=400)
    reader_id = body["reader_id"]
    if not isinstance(reader_id, str) or not reader_id:
        return JsonResponse({"error": "Invalid reader_id."}, status=400)
    reader = _pos_terminal_reader(partner, reader_id)
    if reader is None:
        return HttpResponse(status=403)

    if cart.status != cart.SUBMITTED:
        cart.submit()
    payment = None
    try:
        payment = StripePayment.create_terminal_payment(cart, Money(amount, "USD"), reader.id)
        payment.process_on_reader()
    except stripe.StripeError as error:
        if payment:
            try:
                payment.remote_cancel()
            except stripe.StripeError:
                pass
        return _pos_terminal_stripe_error(error)
    return JsonResponse({"payment_id": payment.id})


@require_GET
def pos_terminal_status(request, partner_slug, cart_id, payment_id):
    partner, cart, response = _pos_terminal_cart(request, partner_slug, cart_id)
    if response:
        return response
    payment, reader = _pos_terminal_payment(partner, cart, payment_id)
    if payment is None:
        return HttpResponse(status=403)
    try:
        status = payment.get_terminal_status(reader=reader)
        if status["state"] == "succeeded":
            payment.check_payment()
    except stripe.StripeError as error:
        return _pos_terminal_stripe_error(error)
    return JsonResponse(status)


@require_POST
def pos_terminal_retry(request, partner_slug, cart_id, payment_id):
    partner, cart, response = _pos_terminal_cart(request, partner_slug, cart_id)
    if response:
        return response
    payment, reader = _pos_terminal_payment(partner, cart, payment_id)
    if payment is None:
        return HttpResponse(status=403)
    try:
        status = payment.get_terminal_status(reader=reader)
        if status["state"] != "failed":
            return JsonResponse({"error": "Only a failed payment can be retried."}, status=409)
        payment.process_on_reader()
    except stripe.StripeError as error:
        return _pos_terminal_stripe_error(error)
    return JsonResponse({"state": "in_progress"})


@require_POST
def pos_terminal_cancel(request, partner_slug, cart_id, payment_id):
    partner, cart, response = _pos_terminal_cart(request, partner_slug, cart_id)
    if response:
        return response
    payment, reader = _pos_terminal_payment(partner, cart, payment_id)
    if payment is None:
        return HttpResponse(status=403)
    try:
        status = payment.get_terminal_status(reader=reader)
        if status["state"] == "succeeded":
            return JsonResponse({"error": "A succeeded payment cannot be canceled."}, status=409)
        if status["state"] == "failed":
            payment.remote_cancel()
        elif status["state"] != "canceled":
            payment.cancel_on_reader()
    except stripe.StripeError as error:
        return _pos_terminal_stripe_error(error)
    return JsonResponse({})


@require_POST
def pos_terminal_simulate(request, partner_slug, cart_id, payment_id):
    partner, cart, response = _pos_terminal_cart(request, partner_slug, cart_id)
    if response:
        return response
    payment, reader = _pos_terminal_payment(partner, cart, payment_id)
    if payment is None:
        return HttpResponse(status=403)
    if not (settings.STRIPE_SECRET_KEY or "").startswith("sk_test_"):
        return HttpResponse(status=403)
    if not (reader.device_type or "").startswith("simulated_"):
        return HttpResponse(status=403)

    body = _pos_terminal_request_body(request, allow_empty=True)
    if body is None:
        return JsonResponse({"error": "Invalid request body."}, status=400)
    card_number = body.get("card_number")
    params = {"type": "card_present"}
    if card_number:
        if not isinstance(card_number, str):
            return JsonResponse({"error": "Invalid card_number."}, status=400)
        card_number = card_number.replace(" ", "").replace("-", "")
        if not card_number.isdigit() or not 12 <= len(card_number) <= 19:
            return JsonResponse({"error": "Invalid card_number."}, status=400)
        params["card_present"] = {"number": card_number}
    try:
        stripe.terminal.Reader.TestHelpers.present_payment_method(reader.id, **params)
    except stripe.StripeError as error:
        return _pos_terminal_stripe_error(error)
    return JsonResponse({"state": "presented"})


def partner_cart_endpoint(request, partner_slug, cart_id=None):
    partner = get_partner_or_401(request, partner_slug)
    return JsonResponse(get_pos_props(partner, cart_id))


def pos_cart_list_endpoint(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    return JsonResponse(get_pos_cart_list(partner))


def pos_active_cart_endpoint(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug)
    return JsonResponse(get_active_cart(cart_id))


def partner_retroactively_apply_discount(request, partner_slug, cart_id, discount_code=None):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if discount_code is None:
        discount_code = request.GET.get('discount_code')
    if not discount_code:
        return redirect('partner_order_details', partner_slug=partner_slug, cart_id=cart_id)
    code_obj = get_object_or_404(DiscountCode, code=discount_code.lower())

    initial_total = cart.final_total
    cart.discount_code = code_obj
    for line in cart.lines_submitted.all():
        old_price = line.price_per_unit_at_submit
        line.price_per_unit_override = old_price
        (applicable, new_price) = code_obj.apply_discount_to_line_item(line)
        if applicable:
            line.price_per_unit_at_submit = new_price
            line.save()
    cart.update_final_totals()
    refund_amount = initial_total - cart.final_total
    if cart.amount_refunded:
        cart.amount_refunded += refund_amount
    else:
        cart.amount_refunded = refund_amount

    comment = f"Discount code {code_obj.code} retroactively applied, to refund amount {refund_amount}"
    if cart.private_comments:
        cart.private_comments += "\n" + comment
    else:
        cart.private_comments = comment
    cart.save()

    return redirect('partner_order_details', partner_slug=partner_slug, cart_id=cart_id)


def partner_update_line(request, cart_id, partner_slug, item_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if request.method == "POST":
        print('post')
        try:
            line = cart.lines.get(item_id=item_id)
            body = json.loads(request.body.decode('utf-8'))
            print(body)

            try:
                # Skips max per line validations
                line.quantity = body['quantity']
                print("Updating quantity")
            except KeyError:
                pass
            try:
                line.price_per_unit_override = Money(Decimal(body['price']), "USD")
                print("Updating price")
            except KeyError:
                pass
            line.save()
            return HttpResponse(status=200)
        except Exception as e:
            print(e)
            return HttpResponse(status=400)
    return HttpResponse(status=400)


def partner_remove_line(request, cart_id, partner_slug, item_id):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    if cart.is_submitted:
        return HttpResponse(status=400)
    try:
        cart.remove_from_cart(item_id)
        return HttpResponse(status=200)
    except Exception as e:
        print(e)
    return HttpResponse(status=400)


@staff_member_required
def all_orders_tax(request):
    orders = Cart.submitted.all()

    form = FiltersForm()

    # https://medium.com/apollo-data-solutions-blog/django-initial-values-for-a-bound-form-fde7b363f79e
    if request.method == 'GET':
        if len(request.GET):  # If there's actually data, use that data.
            form = FiltersForm(request.GET)
        orders = form.get_orders()

    orders = orders.order_by('-date_submitted').reverse()
    paginator = Paginator(orders, 10)
    page_number = int(request.GET.get('page_number', 1))
    page = paginator.get_page(page_number)

    context = {
        'page': page,
        'filters_form': form,
        'page_number': int(page_number),
    }
    return TemplateResponse(request, "all_orders_tax.html", context=context)


def partner_cancel_line(request, cart_id, line_id, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    try:
        line = cart.lines.get(id=line_id)
        if partner != line.partner_at_time_of_submit:
            return HttpResponse(status=401)
        line.cancel()
        line.save()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Exception as e:
        print(e)
        return HttpResponse(status=400)


def partner_ready_line(request, cart_id, line_id, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    try:
        line = cart.lines.get(id=line_id)
        if partner != line.partner_at_time_of_submit:
            return HttpResponse(status=401)
        line.mark_ready()
        line.save()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Exception as e:
        print(e)
        return HttpResponse(status=400)


def partner_complete_line(request, cart_id, line_id, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    # Cart is the cart page that's open, will be used as the fulfilment cart unless there's a get param.
    # Cart is not necessarily this item's cart.`
    try:
        line = CheckoutLine.objects.get(id=line_id)
        if partner != line.partner_at_time_of_submit:
            return HttpResponse(status=401)
        fulfilment_cart = cart
        if len(request.GET) != 0:
            fulfilment_cart_id = request.GET.get('cart', "")
            if fulfilment_cart_id:
                try:
                    fulfilment_cart = Cart.objects.get(id=fulfilment_cart_id)
                except Exception:
                    pass
        print(fulfilment_cart)
        line.fulfilled_in_cart = fulfilment_cart
        line.complete()
        line.save()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Exception as e:
        print(e)
        return HttpResponse(status=400)


@login_required
def partner_order_status_update(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        partners, _ = past_cart.get_order_partners()
        if partner not in partners:
            return HttpResponse(status=403)
        past_cart.send_status_update()
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Cart.DoesNotExist:
        return HttpResponse(status=404)


def update_partner_comments(request, partner_slug, cart_id):
    partner = get_partner_or_401(request, partner_slug=partner_slug)
    try:
        past_cart = Cart.submitted.get(id=cart_id)
        partners, _ = past_cart.get_order_partners()
        if partner not in partners:
            return HttpResponse(status=403)
        if request.method == "POST":
            form = PartnerCommentsForm(request.POST, instance=past_cart)
            if form.is_valid():
                form.save()
                return HttpResponseRedirect(
                    reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
            else:
                return HttpResponse(status=400)
        return HttpResponse(status=400)

    except Cart.DoesNotExist:
        return HttpResponse(status=404)


def partner_split_line(request, cart_id, line_id, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    cart = Cart.objects.get(id=cart_id)
    try:
        line = cart.lines.get(id=line_id)
        if partner != line.partner_at_time_of_submit:
            return HttpResponse(status=401)
        split_num = 1
        if len(request.GET) != 0:
            split_num = request.GET.get('split_num', "1")
            if not split_num:
                split_num = 1
        split_num = int(split_num)
        line.split(split_num)
        return HttpResponseRedirect(
            reverse('partner_order_details', kwargs={'partner_slug': partner_slug, 'cart_id': cart_id}))
    except Exception as e:
        print(e)
        return HttpResponse(status=400)


def all_pre_and_back_orders(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)

    items = annotate_items_with_open_orders(partner)

    context = {'partner': partner,
               'items': items}
    return TemplateResponse(request, "partner/all_open_items.html", context)


def annotate_items_with_open_orders(partner: Partner, items=None, filter=False) -> Any:
    lines = CheckoutLine.objects.filter(item__partner=partner,
                                        cart__status__in=[Cart.PAID, Cart.SUBMITTED],
                                        inventory_at_time_of_submit__lt=F('quantity'),
                                        fulfilled=False,
                                        ready=False,
                                        cart__ready_for_pickup=False,
                                        ).prefetch_related('item', 'item__product', 'cart')

    # Subquery to count CheckoutLine instances for each Item
    open_total_subquery = (
        lines
        .filter(item=OuterRef('pk'))
        .values('item')
        .annotate(open_item_qty=Sum(F('quantity')))
        .values('open_item_qty')
    )
    if items is None:
        items = Item.objects.all()
        filter = True

    if filter:
        items = items.filter(checkoutline__in=lines)
    items = items.prefetch_related(
        Prefetch('checkoutline_set', queryset=lines, to_attr='lines')
    ).prefetch_related('product').annotate(
        open_item_qty=Subquery(open_total_subquery)).distinct().order_by('product__publisher', 'product__name')

    return items


def tasks(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    events_category = Category.objects.filter(name='Events').first()

    lines_to_pick = CheckoutLine.objects.filter(
        item__partner=partner,
        cart__status__in=[Cart.PAID, Cart.SUBMITTED],
        inventory_at_time_of_submit__gte=1,
        fulfilled=False,
        ready=False,
        cart__ready_for_pickup=False,
        cart__at_pos=False,
    ).order_by('item__product__name').prefetch_related('item', 'item__product', 'cart')

    if events_category:
        lines_to_pick = lines_to_pick.exclude(item__product__categories=events_category)

    not_ready_lines = CheckoutLine.objects.filter(cart=OuterRef("pk"), ready=False, cancelled=False)

    all_item_ready_carts = (Cart.submitted.exclude(status__in=[Cart.COMPLETED, Cart.CANCELLED])
                            # Carts composed only of lines that are either ready or cancelled, and none that are neither
                            .exclude(Exists(not_ready_lines))
                            )
    if events_category:
        all_item_ready_carts = all_item_ready_carts.exclude(lines__item__product__categories=events_category)
    all_item_ready_carts = all_item_ready_carts.annotate(latest_release_date=Max('lines__item__product__release_date')
                                                         ).order_by('latest_release_date')
    send_ready_for_pickup_email_order_list = all_item_ready_carts.filter(delivery_method=Cart.PICKUP_ALL,
                                                                         ready_for_pickup=False,
                                                                         # ^ ensure email hasn't been sent
                                                                         )
    from shop.views import get_orders_due
    today = timezone.now().date()
    next_week = today + datetime.timedelta(days=7)

    # Products missing intake
    release_date_q = Q(product__release_date__lte=next_week,
                       product__release_date__gte=today - datetime.timedelta(days=14)) | \
                     Q(product__in_store_early_release_date__lte=next_week,
                       product__in_store_early_release_date__gte=today - datetime.timedelta(days=14))

    items_missing_intake = InventoryItem.objects.filter(partner=partner).filter(release_date_q).order_by(
        '-product__in_store_early_release_date', '-product__release_date')
    po_lines = POLine.objects.filter(barcode=OuterRef('product__barcode'), po__partner=partner).exclude(barcode=None)
    items_missing_intake = items_missing_intake.exclude(Exists(po_lines)).distinct()

    ignored_products = IntakeIgnore.objects.filter(partner=partner, product=OuterRef('product'))
    items_missing_intake = items_missing_intake.exclude(Exists(ignored_products))

    context = {'partner': partner,
               'lines_to_pick': lines_to_pick,
               'send_ready_for_pickup_email_order_list': send_ready_for_pickup_email_order_list,
               'orders_to_ship': all_item_ready_carts.filter(delivery_method=Cart.SHIP_ALL),
               'orders_due_items': get_orders_due(partner, exclude_requested=True).filter(days_until_cutoff__lte=2),
               'items_missing_intake': items_missing_intake,
               }
    return TemplateResponse(request, "partner/tasks.html", context)


def get_top_level_category_name(item, category_root_cache=None):
    if not item or not item.product:
        return ""
    categories = item.product.categories.all()
    if not categories:
        return ""
    root_names = []
    for c in categories:
        if not c:
            continue
        if category_root_cache is not None:
            if c.id not in category_root_cache:
                category_root_cache[c.id] = c.get_root()
            root = category_root_cache[c.id]
        else:
            root = c.get_root()
        if root and root.name:
            root_names.append(root.name)
    if not root_names:
        return ""
    return sorted(root_names)[0]


def in_store_sales_for_day(request, partner_slug):
    partner = get_partner_or_401(request, partner_slug)
    date_str = request.GET.get('date')
    if date_str:
        try:
            date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            date = timezone.now().date()
    else:
        # Default to today in Central Time
        tz = pytz.timezone('US/Central')
        date = timezone.now().astimezone(tz).date()

    # Define the day in Central Time
    tz = pytz.timezone('US/Central')
    start_of_day = tz.localize(datetime.datetime.combine(date, datetime.time.min))
    end_of_day = tz.localize(datetime.datetime.combine(date, datetime.time.max))

    # Convert to UTC for database filtering if necessary,
    # but Django usually handles localized datetimes correctly if USE_TZ=True.

    sales = CheckoutLine.objects.filter(
        cart__at_pos=True,
        cart__status__in=[Cart.SUBMITTED, Cart.PAID, Cart.COMPLETED],
        cart__date_submitted__range=(start_of_day, end_of_day),
        item__partner=partner
    ).exclude(cancelled=True)

    # Group by item
    item_sales = sales.values('item').annotate(total_quantity=Sum('quantity')).order_by('-item__product__msrp')

    # Prefetch items and products
    item_ids = [s['item'] for s in item_sales]
    items_dict = {item.id: item for item in
                  Item.objects.filter(id__in=item_ids).select_related('product').prefetch_related(
                      'product__categories')}

    category_root_cache = {}
    results = []
    sold_out = []
    for s in item_sales:
        item = items_dict.get(s['item'])
        if item:
            inventory = item.get_inventory() if hasattr(item, 'get_inventory') else 0
            data = {
                'item': item,
                'quantity': s['total_quantity'],
                'inventory': inventory
            }
            if inventory > 0:
                results.append(data)
            else:
                sold_out.append(data)

    results.sort(key=lambda s: get_top_level_category_name(s['item'], category_root_cache))
    sold_out.sort(key=lambda s: get_top_level_category_name(s['item'], category_root_cache))

    context = {
        'partner': partner,
        'date': date,
        'sales': results,
        'sold_out': sold_out,
    }
    return TemplateResponse(request, "partner/in_store_sales_for_day.html", context)


@login_required
def ignore_intake(request, partner_slug, product_id):
    partner = get_partner_or_401(request, partner_slug)
    product = get_object_or_404(Product, id=product_id)
    IntakeIgnore.objects.get_or_create(partner=partner, product=product)
    return HttpResponse(status=200)


def product_open_lines(request, partner_slug, product_id):
    partner = get_partner_or_401(request, partner_slug)
    product = get_object_or_404(Product, id=product_id)
    lines = CheckoutLine.objects.filter(
        item__product=product,
        cart__status__in=[Cart.OPEN, Cart.FROZEN]
    ).select_related('cart', 'item', 'cart__owner', 'item__partner')
    context = {
        'product': product,
        'lines': lines,
        'partner': partner,
    }
    return TemplateResponse(request, "checkout/product_open_lines.html", context=context)


@require_POST
def clear_product_open_lines(request, partner_slug, product_id):
    partner = get_partner_or_401(request, partner_slug)
    product = get_object_or_404(Product, id=product_id)
    lines = CheckoutLine.objects.filter(
        item__product=product,
        cart__status__in=[Cart.OPEN, Cart.FROZEN]
    )
    count = lines.count()
    lines.delete()
    messages.success(request, f"Removed {count} lines for {product.name} from open/frozen carts.")
    return HttpResponseRedirect(
        reverse('product_open_lines', kwargs={'partner_slug': partner_slug, 'product_id': product_id}))
