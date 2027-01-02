from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse

from dist_requests.forms import DistRequestEditForm, DistRequestLineEditForm, DistRequestLineForm
from dist_requests.models import DistRequest, DistRequestLine
from intake.models import Distributor
from partner.models import get_partner_or_401
from shop.models import Product


# Create your views here.
def log_dist_request(request, partner_slug, product_slug):
    partner = get_partner_or_401(request, partner_slug)
    product = get_object_or_404(Product, slug=product_slug)

    if request.method == 'POST':
        # create a form instance and populate it with data from the request:
        form = DistRequestLineForm(request.POST)
        # check whether it's valid:
        if form.is_valid():
            # process the data in form.cleaned_data as required
            form.save(partner=partner, product=product)
            # redirect to a new URL:
            return HttpResponseRedirect(reverse("manage_product", kwargs={'partner_slug': partner.slug,
                                                                          'product_slug': product_slug}))
    context = {
        'form': DistRequestLineForm(),
        'partner': partner
    }
    return TemplateResponse(request, "create_from_form.html", context=context)


def dist_request_list(request, partner_slug, distributor_id=None):
    partner = get_partner_or_401(request, partner_slug)
    distributor = None
    dist_requests = DistRequest.objects.filter(partner=partner)
    if distributor_id is not None:
        distributor = get_object_or_404(Distributor, id=distributor_id)
        dist_requests = dist_requests.filter(distributor=distributor)
    dist_requests = dist_requests.select_related('distributor', 'purchase_order').order_by(
        '-date', 'distributor__dist_name', 'request_name'
    )

    context = {
        'partner': partner,
        'distributor': distributor,
        'dist_requests': dist_requests,
    }
    return TemplateResponse(request, 'dist_requests/request_list.html', context)


def dist_request_detail(request, partner_slug, request_id):
    partner = get_partner_or_401(request, partner_slug)
    dist_request = get_object_or_404(DistRequest, id=request_id, partner=partner)
    context = {
        'partner': partner,
        'dist_request': dist_request,
        'lines': dist_request.distrequestline_set.select_related('product').order_by('product__name'),
        'request_list_url': reverse('distributor_dist_request_list', kwargs={
            'partner_slug': partner.slug, 'distributor_id': dist_request.distributor_id,
        }),
    }
    return TemplateResponse(request, 'dist_requests/request_detail.html', context)


def dist_request_edit(request, partner_slug, request_id):
    partner = get_partner_or_401(request, partner_slug)
    dist_request = get_object_or_404(DistRequest, id=request_id, partner=partner)
    if request.method == 'POST':
        form = DistRequestEditForm(request.POST, instance=dist_request, partner=partner)
        if form.is_valid():
            form.save()
            return HttpResponseRedirect(reverse('dist_request_detail', kwargs={
                'partner_slug': partner.slug, 'request_id': dist_request.id,
            }))
    else:
        form = DistRequestEditForm(instance=dist_request, partner=partner)

    context = {
        'partner': partner,
        'dist_request': dist_request,
        'form': form,
        'back_url': reverse('dist_request_detail', kwargs={
            'partner_slug': partner.slug, 'request_id': dist_request.id,
        }),
    }
    return TemplateResponse(request, 'dist_requests/request_form.html', context)


def dist_request_line_edit(request, partner_slug, request_id, line_id=None):
    partner = get_partner_or_401(request, partner_slug)
    dist_request = get_object_or_404(DistRequest, id=request_id, partner=partner)
    line = None
    if line_id is not None:
        line = get_object_or_404(DistRequestLine, id=line_id, request=dist_request)

    if request.method == 'POST':
        form = DistRequestLineEditForm(
            request.POST, instance=line, partner=partner, dist_request=dist_request
        )
        if form.is_valid():
            line = form.save(commit=False)
            line.request = dist_request
            line.save()
            return HttpResponseRedirect(reverse('dist_request_detail', kwargs={
                'partner_slug': partner.slug, 'request_id': dist_request.id,
            }))
    else:
        form = DistRequestLineEditForm(instance=line, partner=partner, dist_request=dist_request)

    context = {
        'partner': partner,
        'dist_request': dist_request,
        'line': line,
        'form': form,
        'back_url': reverse('dist_request_detail', kwargs={
            'partner_slug': partner.slug, 'request_id': dist_request.id,
        }),
    }
    return TemplateResponse(request, 'dist_requests/request_line_form.html', context)


def dist_request_line_delete(request, partner_slug, request_id, line_id):
    partner = get_partner_or_401(request, partner_slug)
    dist_request = get_object_or_404(DistRequest, id=request_id, partner=partner)
    line = get_object_or_404(DistRequestLine, id=line_id, request=dist_request)
    detail_url = reverse('dist_request_detail', kwargs={
        'partner_slug': partner.slug, 'request_id': dist_request.id,
    })

    if request.method == 'POST':
        line.delete()
        return HttpResponseRedirect(detail_url)

    context = {
        'partner': partner,
        'dist_request': dist_request,
        'line': line,
        'back_url': detail_url,
    }
    return TemplateResponse(request, 'dist_requests/request_line_confirm_delete.html', context)