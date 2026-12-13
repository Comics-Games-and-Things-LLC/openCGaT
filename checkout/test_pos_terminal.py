import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.sites.models import Site
from django.test import TestCase, override_settings
from django.urls import reverse
from djmoney.money import Money

from checkout.models import Cart
from partner.models import Partner
from payments.models import StripePayment


class POSTerminalViewTests(TestCase):
    def setUp(self):
        self.site = Site.objects.create(domain="pos-terminal.example", name="POS Terminal Test")
        self.partner = Partner.objects.create(
            name="POS Terminal Partner",
            description="",
            site=self.site,
            stripe_location_id="tml_partner_location",
        )
        self.user = User.objects.create_user(username="terminal-cashier", password="password")
        self.partner.administrators.add(self.user)
        self.client.login(username="terminal-cashier", password="password")
        self.cart = Cart.objects.create(
            site=self.site,
            payment_partner=self.partner,
            pickup_partner=self.partner,
            status=Cart.SUBMITTED,
            final_total=Money("20.00", "USD"),
        )

    def url(self, name, **kwargs):
        return reverse(name, kwargs={"partner_slug": self.partner.slug, **kwargs})

    def reader(self, location="tml_partner_location", device_type="wise_pos_e"):
        return SimpleNamespace(
            id="tmr_reader",
            location=location,
            label="Front Counter",
            status="online",
            device_type=device_type,
        )

    def payment(self, intent_id="pi_pos", reader_id="tmr_reader"):
        return StripePayment.objects.create(
            cart=self.cart,
            intent_id=intent_id,
            requested_payment=Money("5.00", "USD"),
            terminal_reader_id=reader_id,
        )

    def test_readers_returns_location_readers(self):
        reader = self.reader()
        with patch("checkout.views.stripe.terminal.Reader.list",
                   return_value=SimpleNamespace(data=[reader])) as list_readers:
            response = self.client.get(self.url("pos_terminal_readers"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"readers": [{
            "id": "tmr_reader",
            "label": "Front Counter",
            "status": "online",
            "device_type": "wise_pos_e",
            "simulated": False,
        }]})
        list_readers.assert_called_once_with(location="tml_partner_location", limit=100)

    def test_readers_returns_empty_when_partner_has_no_location(self):
        self.partner.stripe_location_id = ""
        self.partner.save()
        with patch("checkout.views.stripe.terminal.Reader.list") as list_readers:
            response = self.client.get(self.url("pos_terminal_readers"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"readers": []})
        list_readers.assert_not_called()

    def test_charge_creates_and_processes_terminal_payment(self):
        with (patch("checkout.views.stripe.terminal.Reader.retrieve", return_value=self.reader()),
              patch("payments.models.stripe.PaymentIntent.create",
                    return_value=SimpleNamespace(id="pi_pos_charge")) as create_intent,
              patch("payments.models.stripe.terminal.Reader.process_payment_intent") as process_payment):
            response = self.client.post(
                self.url("pos_terminal_charge", cart_id=self.cart.id),
                data=json.dumps({"amount": "10.50", "reader_id": "tmr_reader"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payment = StripePayment.objects.get(intent_id="pi_pos_charge")
        self.assertEqual(response.json(), {"payment_id": payment.id})
        self.assertEqual(payment.requested_payment, Money("10.50", "USD"))
        self.assertEqual(payment.terminal_reader_id, "tmr_reader")
        create_intent.assert_called_once_with(
            amount=1050,
            currency="usd",
            allowed_payment_method_types=["card_present"],
            capture_method="automatic",
            description=f"CG&T POS Cart Number: {self.cart.id}",
        )
        process_payment.assert_called_once_with("tmr_reader", payment_intent="pi_pos_charge")

    def test_charge_rejects_reader_from_another_location(self):
        with (patch("checkout.views.stripe.terminal.Reader.retrieve", return_value=self.reader("tml_other")),
              patch("payments.models.stripe.PaymentIntent.create") as create_intent):
            response = self.client.post(
                self.url("pos_terminal_charge", cart_id=self.cart.id),
                data=json.dumps({"amount": "10.00", "reader_id": "tmr_reader"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 403)
        create_intent.assert_not_called()

    def test_charge_rejects_cart_owned_by_another_partner(self):
        other_site = Site.objects.create(domain="other-pos-terminal.example", name="Other POS Terminal")
        other_partner = Partner.objects.create(name="Other Partner", description="", site=other_site)
        other_cart = Cart.objects.create(site=other_site, payment_partner=other_partner)
        with patch("checkout.views.stripe.terminal.Reader.retrieve") as retrieve_reader:
            response = self.client.post(
                self.url("pos_terminal_charge", cart_id=other_cart.id),
                data=json.dumps({"amount": "10.00", "reader_id": "tmr_reader"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 403)
        retrieve_reader.assert_not_called()

    def test_status_checks_payment_on_success(self):
        payment = self.payment()
        with (patch("checkout.views.stripe.terminal.Reader.retrieve", return_value=self.reader()),
              patch("payments.models.stripe.PaymentIntent.retrieve",
                    return_value=SimpleNamespace(status="succeeded")),
              patch("checkout.views.StripePayment.check_payment") as check_payment):
            response = self.client.get(self.url(
                "pos_terminal_status", cart_id=self.cart.id, payment_id=payment.id
            ))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"state": "succeeded", "message": ""})
        check_payment.assert_called_once()

    def test_retry_reuses_failed_payment_intent(self):
        payment = self.payment()
        with (patch("checkout.views.stripe.terminal.Reader.retrieve", return_value=self.reader()),
              patch.object(StripePayment, "get_terminal_status",
                           return_value={"state": "failed", "message": "Card declined"}),
              patch.object(StripePayment, "process_on_reader") as process_on_reader):
            response = self.client.post(self.url(
                "pos_terminal_retry", cart_id=self.cart.id, payment_id=payment.id
            ))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"state": "in_progress"})
        process_on_reader.assert_called_once()

    def test_cancel_delegates_to_reader_payment(self):
        payment = self.payment()
        with (patch("checkout.views.stripe.terminal.Reader.retrieve", return_value=self.reader()),
              patch.object(StripePayment, "get_terminal_status",
                           return_value={"state": "in_progress", "message": ""}),
              patch.object(StripePayment, "cancel_on_reader") as cancel_on_reader):
            response = self.client.post(self.url(
                "pos_terminal_cancel", cart_id=self.cart.id, payment_id=payment.id
            ))

        self.assertEqual(response.status_code, 200)
        cancel_on_reader.assert_called_once()

    @override_settings(STRIPE_SECRET_KEY="sk_live_test")
    def test_simulate_rejects_live_mode(self):
        payment = self.payment()
        with (patch("checkout.views.stripe.terminal.Reader.retrieve",
                    return_value=self.reader(device_type="simulated_wisepos_e")),
              patch("checkout.views.stripe.terminal.Reader.TestHelpers.present_payment_method") as present):
            response = self.client.post(self.url(
                "pos_terminal_simulate", cart_id=self.cart.id, payment_id=payment.id
            ), data="{}", content_type="application/json")

        self.assertEqual(response.status_code, 403)
        present.assert_not_called()

    @override_settings(STRIPE_SECRET_KEY="sk_test_fake")
    def test_simulate_presents_card_on_simulated_reader(self):
        payment = self.payment()
        with (patch("checkout.views.stripe.terminal.Reader.retrieve",
                    return_value=self.reader(device_type="simulated_wisepos_e")),
              patch("checkout.views.stripe.terminal.Reader.TestHelpers.present_payment_method") as present):
            response = self.client.post(
                self.url("pos_terminal_simulate", cart_id=self.cart.id, payment_id=payment.id),
                data=json.dumps({"card_number": "4242 4242 4242 4242"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"state": "presented"})
        present.assert_called_once_with(
            "tmr_reader",
            type="card_present",
            card_present={"number": "4242424242424242"},
        )
