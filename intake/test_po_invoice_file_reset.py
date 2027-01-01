from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from intake.models import Distributor, InvoiceLine, PoInvoiceFile, PurchaseOrder
from partner.models import Partner


class PoInvoiceFileResetTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="invoice-admin", password="password")
        self.partner = Partner.objects.create(name="Invoice Test Partner", slug="invoice-test-partner")
        self.partner.administrators.add(self.user)
        self.distributor = Distributor.objects.create(dist_name="Invoice Distributor", currency="USD")
        self.po = PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number="INVOICE-PO-1",
        )
        self.other_po = PurchaseOrder.objects.create(
            partner=self.partner,
            distributor=self.distributor,
            po_number="INVOICE-PO-2",
        )
        self.client.force_login(self.user)

    def create_invoice_file(self, po=None, **kwargs):
        defaults = {
            "distributor": self.distributor,
            "po": po or self.po,
            "file": kwargs.get("filename", "invoice.pdf"),
            "processed": False,
            "processing": False,
        }
        defaults.update(kwargs)
        return PoInvoiceFile.objects.create(**defaults)

    def reset_url(self, po=None, invoice_file=None):
        po = po or self.po
        return reverse(
            "reset_po_invoice_file",
            kwargs={
                "partner_slug": self.partner.slug,
                "po_id": po.po_number,
                "file_id": invoice_file.pk,
            },
        )

    def test_po_details_renders_reset_action_for_each_file(self):
        processed_file = self.create_invoice_file(filename="processed.pdf", processed=True)
        processing_file = self.create_invoice_file(filename="processing.pdf", processing=True)

        response = self.client.get(
            reverse("po_details", kwargs={"partner_slug": self.partner.slug, "po_id": self.po.po_number})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reset to unprocessed", count=2)
        self.assertContains(response, self.reset_url(invoice_file=processed_file))
        self.assertContains(response, self.reset_url(invoice_file=processing_file))
        self.assertContains(response, "This invoice is currently processing")

    def test_reset_processed_file_preserves_other_invoice_data_and_queues_it(self):
        update_date = timezone.now()
        invoice_file = self.create_invoice_file(
            filename="processed.pdf", processed=True, update_date=update_date, line_count=3
        )
        processing_file = self.create_invoice_file(filename="processing.pdf", processing=True)
        invoice_line = InvoiceLine.objects.create(po=self.po, name="Preserved invoice line", quantity=3)

        response = self.client.post(self.reset_url(invoice_file=invoice_file))

        invoice_file.refresh_from_db()
        processing_file.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("po_details", kwargs={"partner_slug": self.partner.slug, "po_id": self.po.po_number}),
        )
        self.assertFalse(invoice_file.processed)
        self.assertFalse(invoice_file.processing)
        self.assertEqual(invoice_file.filename, "processed.pdf")
        self.assertEqual(invoice_file.update_date, update_date)
        self.assertEqual(invoice_file.line_count, 3)
        self.assertFalse(processing_file.processed)
        self.assertTrue(processing_file.processing)
        self.assertTrue(InvoiceLine.objects.filter(pk=invoice_line.pk, name="Preserved invoice line").exists())
        self.assertCountEqual(PoInvoiceFile.objects.filter(processed=False, processing=False), [invoice_file])

    def test_reset_processing_file_clears_processing_flag(self):
        invoice_file = self.create_invoice_file(processing=True)

        response = self.client.post(self.reset_url(invoice_file=invoice_file))

        self.assertEqual(response.status_code, 302)
        invoice_file.refresh_from_db()
        self.assertFalse(invoice_file.processed)
        self.assertFalse(invoice_file.processing)

    def test_get_does_not_reset_invoice_file(self):
        invoice_file = self.create_invoice_file(processed=True)

        response = self.client.get(self.reset_url(invoice_file=invoice_file))

        self.assertEqual(response.status_code, 405)
        invoice_file.refresh_from_db()
        self.assertTrue(invoice_file.processed)

    def test_reset_requires_partner_administrator_access(self):
        invoice_file = self.create_invoice_file(processed=True)
        outsider = get_user_model().objects.create_user(username="invoice-outsider", password="password")
        self.client.force_login(outsider)

        response = self.client.post(self.reset_url(invoice_file=invoice_file))

        self.assertEqual(response.status_code, 403)
        invoice_file.refresh_from_db()
        self.assertTrue(invoice_file.processed)

    def test_invoice_file_from_another_po_cannot_be_reset(self):
        invoice_file = self.create_invoice_file(po=self.other_po, processed=True)

        response = self.client.post(self.reset_url(invoice_file=invoice_file))

        self.assertEqual(response.status_code, 404)
        invoice_file.refresh_from_db()
        self.assertTrue(invoice_file.processed)