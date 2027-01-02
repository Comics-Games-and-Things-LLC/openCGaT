import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from dist_requests.models import DistRequest, DistRequestLine
from intake.models import Distributor, PurchaseOrder
from partner.models import Partner
from shop.models import Product


class DistRequestAndDistributorListsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="request-admin", password="password")
        self.partner = Partner.objects.create(name="Request Partner", retail_partner=True)
        self.partner.administrators.add(self.user)
        self.other_partner = Partner.objects.create(name="Other Request Partner")
        self.distributor = Distributor.objects.create(dist_name="Request Distributor", currency="USD")
        self.other_distributor = Distributor.objects.create(dist_name="Other Distributor", currency="USD")
        self.empty_distributor = Distributor.objects.create(dist_name="Empty Distributor", currency="USD")
        self.client.force_login(self.user)

    def make_request(self, name, partner=None, distributor=None, purchase_order=None):
        return DistRequest.objects.create(
            partner=partner or self.partner,
            distributor=distributor or self.distributor,
            purchase_order=purchase_order,
            request_name=name,
            date=datetime.date(2026, 1, 15),
        )

    def make_po(self, number, partner=None, distributor=None, date=None):
        return PurchaseOrder.objects.create(
            partner=partner or self.partner,
            distributor=distributor or self.distributor,
            po_number=number,
            date=date,
        )

    def request_list_url(self, distributor=None):
        route = "dist_request_list" if distributor is None else "distributor_dist_request_list"
        kwargs = {"partner_slug": self.partner.slug}
        if distributor is not None:
            kwargs["distributor_id"] = distributor.id
        return reverse(route, kwargs=kwargs)

    def request_detail_url(self, request):
        return reverse("dist_request_detail", kwargs={
            "partner_slug": self.partner.slug, "request_id": request.id,
        })

    def request_edit_url(self, request):
        return reverse("dist_request_edit", kwargs={
            "partner_slug": self.partner.slug, "request_id": request.id,
        })

    def request_line_url(self, request, line=None):
        route = "add_dist_request_line" if line is None else "edit_dist_request_line"
        kwargs = {"partner_slug": self.partner.slug, "request_id": request.id}
        if line is not None:
            kwargs["line_id"] = line.id
        return reverse(route, kwargs=kwargs)

    def request_line_delete_url(self, request, line):
        return reverse("delete_dist_request_line", kwargs={
            "partner_slug": self.partner.slug, "request_id": request.id, "line_id": line.id,
        })

    def test_partner_request_list_shows_only_partner_requests_and_request_details(self):
        purchase_order = self.make_po("REQUEST-PO-1")
        request = self.make_request("Winter restock", purchase_order=purchase_order)
        product = Product.objects.create(name="Request Product")
        DistRequestLine.objects.create(request=request, product=product, quantity=4, notes="Ship promptly")
        self.make_request("Other partner request", partner=self.other_partner)

        response = self.client.get(self.request_list_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Winter restock")
        self.assertContains(response, self.request_detail_url(request))
        self.assertNotContains(response, "Request Product")
        self.assertNotContains(response, "Ship promptly")
        self.assertContains(response, reverse("po_details", kwargs={
            "partner_slug": self.partner.slug, "po_id": purchase_order.po_number,
        }))
        self.assertNotContains(response, "Other partner request")

    def test_request_detail_shows_request_and_line_actions(self):
        request = self.make_request("Winter restock")
        product = Product.objects.create(name="Request Product", partner=self.partner)
        line = DistRequestLine.objects.create(request=request, product=product, quantity=4, notes="Ship promptly")

        response = self.client.get(self.request_detail_url(request))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Winter restock")
        self.assertContains(response, "Request Product")
        self.assertContains(response, "Ship promptly")
        self.assertContains(response, self.request_edit_url(request))
        self.assertContains(response, self.request_line_url(request))
        self.assertContains(response, self.request_line_url(request, line))
        self.assertContains(response, self.request_line_delete_url(request, line))

    def test_request_edit_updates_request_fields(self):
        request = self.make_request("Winter restock")
        purchase_order = self.make_po("UPDATED-PO", distributor=self.other_distributor)

        response = self.client.post(self.request_edit_url(request), {
            "request_name": "Spring restock",
            "distributor": self.other_distributor.id,
            "purchase_order": str(purchase_order.pk),
            "date": "2026-03-20",
            "is_allocation": "on",
            "resolved": "on",
        })

        self.assertRedirects(response, self.request_detail_url(request))
        request.refresh_from_db()
        self.assertEqual(request.request_name, "Spring restock")
        self.assertEqual(request.distributor, self.other_distributor)
        self.assertEqual(request.purchase_order, purchase_order)
        self.assertEqual(request.date, datetime.date(2026, 3, 20))
        self.assertTrue(request.is_allocation)
        self.assertTrue(request.resolved)

    def test_request_edit_rejects_duplicate_name_without_saving(self):
        existing_request = self.make_request("Existing request")
        request = self.make_request("Request to preserve")

        response = self.client.post(self.request_edit_url(request), {
            "request_name": existing_request.request_name,
            "distributor": str(request.distributor_id),
            "purchase_order": "",
            "date": request.date.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Request name already exists for this distributor")
        request.refresh_from_db()
        self.assertEqual(request.request_name, "Request to preserve")

    def test_request_edit_rejects_other_partner_purchase_orders(self):
        request = self.make_request("Request with PO")
        other_po = self.make_po("FOREIGN-PO", partner=self.other_partner)

        response = self.client.post(self.request_edit_url(request), {
            "request_name": request.request_name,
            "distributor": str(request.distributor_id),
            "purchase_order": str(other_po.pk),
            "date": request.date.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Select a valid choice")
        request.refresh_from_db()
        self.assertIsNone(request.purchase_order)

    def test_request_line_can_be_added_and_edited_independently(self):
        request = self.make_request("Winter restock")
        product = Product.objects.create(name="Request Product", partner=self.partner)
        updated_product = Product.objects.create(name="Updated Product", partner=self.partner)

        response = self.client.post(self.request_line_url(request), {
            "product": str(product.id), "quantity": "4", "notes": "Initial notes",
        })

        self.assertRedirects(response, self.request_detail_url(request))
        line = DistRequestLine.objects.get(request=request)
        self.assertEqual(line.product, product)
        self.assertEqual(line.quantity, 4)
        self.assertEqual(line.notes, "Initial notes")

        response = self.client.post(self.request_line_url(request, line), {
            "product": str(updated_product.id), "quantity": "6", "notes": "Updated notes",
        })

        self.assertRedirects(response, self.request_detail_url(request))
        line.refresh_from_db()
        self.assertEqual(line.product, updated_product)
        self.assertEqual(line.quantity, 6)
        self.assertEqual(line.notes, "Updated notes")

    def test_request_line_rejects_duplicate_and_foreign_products(self):
        request = self.make_request("Request with PO")
        product = Product.objects.create(name="Existing Product", partner=self.partner)
        DistRequestLine.objects.create(request=request, product=product, quantity=1)

        duplicate_response = self.client.post(self.request_line_url(request), {
            "product": str(product.id), "quantity": "2", "notes": "Duplicate",
        })
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertContains(duplicate_response, "already on the request")
        self.assertEqual(DistRequestLine.objects.filter(request=request).count(), 1)

        foreign_product = Product.objects.create(name="Foreign Product", partner=self.other_partner)
        foreign_response = self.client.post(self.request_line_url(request), {
            "product": str(foreign_product.id), "quantity": "2", "notes": "Not allowed",
        })
        self.assertEqual(foreign_response.status_code, 200)
        self.assertContains(foreign_response, "Select a valid choice")
        self.assertEqual(DistRequestLine.objects.filter(request=request).count(), 1)

    def test_request_line_rejects_missing_product(self):
        request = self.make_request("Request without a line")

        response = self.client.post(self.request_line_url(request), {
            "product": "", "quantity": "2", "notes": "Missing product",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required")
        self.assertFalse(DistRequestLine.objects.filter(request=request).exists())

    def test_request_line_delete_requires_post_confirmation(self):
        request = self.make_request("Winter restock")
        product = Product.objects.create(name="Request Product", partner=self.partner)
        line = DistRequestLine.objects.create(request=request, product=product, quantity=4)

        confirmation = self.client.get(self.request_line_delete_url(request, line))
        self.assertEqual(confirmation.status_code, 200)
        self.assertContains(confirmation, "Are you sure")
        self.assertTrue(DistRequestLine.objects.filter(pk=line.pk).exists())

        response = self.client.post(self.request_line_delete_url(request, line))
        self.assertRedirects(response, self.request_detail_url(request))
        self.assertFalse(DistRequestLine.objects.filter(pk=line.pk).exists())

    def test_request_detail_is_partner_scoped_and_requires_administrator(self):
        foreign_request = self.make_request("Foreign request", partner=self.other_partner)
        self.assertEqual(self.client.get(self.request_detail_url(foreign_request)).status_code, 404)
        self.assertEqual(self.client.get(self.request_edit_url(foreign_request)).status_code, 404)
        self.assertEqual(self.client.get(self.request_line_url(foreign_request)).status_code, 404)
        missing_request_url = reverse("dist_request_detail", kwargs={
            "partner_slug": self.partner.slug, "request_id": 999999,
        })
        self.assertEqual(self.client.get(missing_request_url).status_code, 404)

        own_request = self.make_request("Private request")
        own_product = Product.objects.create(name="Private product", partner=self.partner)
        own_line = DistRequestLine.objects.create(request=own_request, product=own_product, quantity=1)
        foreign_line_request = self.make_request("Other request")
        foreign_line = DistRequestLine.objects.create(
            request=foreign_line_request, product=own_product, quantity=1,
        )
        self.assertEqual(self.client.get(self.request_line_url(own_request, foreign_line)).status_code, 404)

        outsider = get_user_model().objects.create_user(username="request-detail-outsider", password="password")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.request_detail_url(own_request)).status_code, 403)
        self.assertEqual(self.client.get(self.request_edit_url(own_request)).status_code, 403)
        self.assertEqual(self.client.get(self.request_line_url(own_request)).status_code, 403)
        self.assertEqual(self.client.get(self.request_line_url(own_request, own_line)).status_code, 403)
        self.assertEqual(self.client.get(self.request_line_delete_url(own_request, own_line)).status_code, 403)

    def test_request_list_does_not_link_purchase_order_owned_by_another_partner(self):
        other_po = self.make_po("OTHER-PARTNER-PO", partner=self.other_partner)
        self.make_request("Request with external PO reference", purchase_order=other_po)

        response = self.client.get(self.request_list_url())

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("po_details", kwargs={
            "partner_slug": self.other_partner.slug, "po_id": other_po.po_number,
        }))

    def test_distributor_request_list_is_filtered_and_handles_empty_list(self):
        self.make_request("Selected distributor request")
        self.make_request("Other distributor request", distributor=self.other_distributor)

        response = self.client.get(self.request_list_url(self.distributor))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Selected distributor request")
        self.assertNotContains(response, "Other distributor request")

        empty_response = self.client.get(self.request_list_url(self.empty_distributor))
        self.assertEqual(empty_response.status_code, 200)
        self.assertContains(empty_response, "No distributor requests")

    def test_partner_toolbar_and_distributor_home_link_to_the_lists(self):
        toolbar_response = self.client.get(reverse("partner_homepage", kwargs={"partner_slug": self.partner.slug}))
        self.assertEqual(toolbar_response.status_code, 200)
        self.assertContains(toolbar_response, self.request_list_url())

        distributor_response = self.client.get(reverse("distributor_home", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.distributor.id,
        }))
        self.assertEqual(distributor_response.status_code, 200)
        self.assertContains(distributor_response, self.request_list_url(self.distributor))
        self.assertContains(distributor_response, reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.distributor.id,
        }))

    def test_distributor_purchase_orders_include_old_and_undated_orders_only_for_that_partner_and_distributor(self):
        old_po = self.make_po("OLD-DISTRIBUTOR-PO", date=datetime.date(2023, 1, 1))
        undated_po = self.make_po("UNDATED-DISTRIBUTOR-PO")
        self.make_po("OTHER-DISTRIBUTOR-PO", distributor=self.other_distributor)
        self.make_po("OTHER-PARTNER-PO", partner=self.other_partner)

        response = self.client.get(reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.distributor.id,
        }))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, old_po.po_number)
        self.assertContains(response, undated_po.po_number)
        self.assertNotContains(response, "OTHER-DISTRIBUTOR-PO")
        self.assertNotContains(response, "OTHER-PARTNER-PO")

    def test_distributor_purchase_order_list_shows_empty_state(self):
        response = self.client.get(reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.other_distributor.id,
        }))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No purchase orders found.")

    def test_distributor_purchase_order_date_filter_keeps_undated_orders_scoped(self):
        self.make_po("IN-RANGE-PO", date=datetime.date(2025, 6, 1))
        self.make_po("OUT-OF-RANGE-PO", date=datetime.date(2024, 6, 1))
        undated_po = self.make_po("FILTER-UNDATED-PO")
        other_partner_undated_po = self.make_po("OTHER-UNDATED-PO", partner=self.other_partner)

        response = self.client.get(reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.distributor.id,
        }), {"start_date": "2025-01-01", "end_date": "2025-12-31"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "IN-RANGE-PO")
        self.assertContains(response, undated_po.po_number)
        self.assertNotContains(response, "OUT-OF-RANGE-PO")
        self.assertNotContains(response, other_partner_undated_po.po_number)

    def test_general_purchase_order_list_keeps_undated_orders_within_partner_scope(self):
        own_undated_po = self.make_po("OWN-UNDATED-PO")
        other_partner_po = self.make_po("GLOBAL-OTHER-PARTNER-PO", partner=self.other_partner)

        response = self.client.get(reverse("purchase_orders", kwargs={"partner_slug": self.partner.slug}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, own_undated_po.po_number)
        self.assertNotContains(response, other_partner_po.po_number)

    def test_missing_distributor_and_non_administrator_are_rejected(self):
        missing_distributor_url = reverse("distributor_dist_request_list", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": 999999,
        })
        self.assertEqual(self.client.get(missing_distributor_url).status_code, 404)
        missing_distributor_po_url = reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": 999999,
        })
        self.assertEqual(self.client.get(missing_distributor_po_url).status_code, 404)

        outsider = get_user_model().objects.create_user(username="request-outsider", password="password")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.request_list_url()).status_code, 403)
        self.assertEqual(self.client.get(reverse("distributor_purchase_orders", kwargs={
            "partner_slug": self.partner.slug, "distributor_id": self.distributor.id,
        })).status_code, 403)
