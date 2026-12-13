import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import SimpleTestCase, TestCase
from djmoney.money import Money

from checkout.models import Cart
from payments.models import StripePayment


class StripePaymentCheckPaymentTests(SimpleTestCase):
    @patch.object(StripePayment, "apply_to_cart")
    @patch.object(StripePayment, "mark_collected")
    @patch("payments.models.stripe.PaymentIntent.retrieve")
    def test_check_payment_uses_expanded_latest_charge(self, retrieve, mark_collected, apply_to_cart):
        payment = StripePayment(intent_id="pi_test", requested_payment=Money("10.00", "USD"))
        intent = SimpleNamespace(
            amount_received=1000,
            amount=1000,
            latest_charge=SimpleNamespace(created=1234),
        )
        retrieve.return_value = intent

        payment.check_payment()

        retrieve.assert_called_once_with("pi_test", expand=["latest_charge"])
        mark_collected.assert_called_once_with(datetime.datetime.fromtimestamp(1234))
        apply_to_cart.assert_called_once_with()


class StripePaymentTerminalTests(TestCase):
    def setUp(self):
        site, _ = Site.objects.get_or_create(domain="terminal.example", defaults={"name": "Terminal Test"})
        self.cart = Cart.objects.create(site=site, final_total=Money("20.00", "USD"))

    @patch("payments.models.stripe.PaymentIntent.create")
    @patch("checkout.models.StripeCustomerIdManager.get_customer_id", return_value="cus_terminal")
    def test_terminal_payment_uses_cart_owner_stripe_customer(self, get_customer_id, create_intent):
        owner = get_user_model().objects.create_user(username="terminal-owner", email="terminal@example.com")
        self.cart.owner = owner
        self.cart.save(update_fields=["owner"])
        create_intent.return_value = SimpleNamespace(id="pi_terminal_customer")

        StripePayment.create_terminal_payment(self.cart, Money("4.00", "USD"), "tmr_reader")

        get_customer_id.assert_called_once()
        create_intent.assert_called_once_with(
            amount=400,
            currency="usd",
            allowed_payment_method_types=["card_present"],
            capture_method="automatic",
            description=f"CG&T POS Cart Number: {self.cart.id}",
            customer="cus_terminal",
        )

    @patch("payments.models.stripe.PaymentIntent.create")
    def test_partial_terminal_charges_apply_to_the_cart(self, create_intent):
        create_intent.side_effect = [SimpleNamespace(id="pi_terminal_1"), SimpleNamespace(id="pi_terminal_2")]
        first = StripePayment.create_terminal_payment(self.cart, Money("4.00", "USD"), "tmr_reader")
        second = StripePayment.create_terminal_payment(self.cart, Money("6.00", "USD"), "tmr_reader")

        self.assertEqual(first.terminal_reader_id, "tmr_reader")
        self.assertEqual(second.terminal_reader_id, "tmr_reader")
        self.assertEqual(first.requested_payment, Money("4.00", "USD"))
        self.assertEqual(second.requested_payment, Money("6.00", "USD"))
        self.assertEqual(StripePayment.objects.filter(cart=self.cart).count(), 2)

        create_intent.assert_any_call(
            amount=400,
            currency="usd",
            allowed_payment_method_types=["card_present"],
            capture_method="automatic",
            description=f"CG&T POS Cart Number: {self.cart.id}",
        )
        create_intent.assert_any_call(
            amount=600,
            currency="usd",
            allowed_payment_method_types=["card_present"],
            capture_method="automatic",
            description=f"CG&T POS Cart Number: {self.cart.id}",
        )

        intents = [
            SimpleNamespace(amount_received=400, amount=400, latest_charge=SimpleNamespace(created=1234)),
            SimpleNamespace(amount_received=600, amount=600, latest_charge=SimpleNamespace(created=2345)),
        ]
        with (patch("payments.models.stripe.PaymentIntent.retrieve", side_effect=intents),
              patch("checkout.models.Cart.mark_processing"),
              patch("checkout.models.Cart.pay_amount", autospec=True, return_value=True) as pay_amount):
            first.check_payment()
            second.check_payment()

        self.assertEqual(pay_amount.call_count, 2)
        called_payments = [(args[0].pk, args[1]) for args, _ in pay_amount.call_args_list]
        self.assertIn((self.cart.pk, Money("4.00", "USD")), called_payments)
        self.assertIn((self.cart.pk, Money("6.00", "USD")), called_payments)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(first.collected)
        self.assertTrue(first.applied_to_cart)
        self.assertTrue(second.collected)
        self.assertTrue(second.applied_to_cart)

    @patch("payments.models.stripe.terminal.Reader.process_payment_intent")
    def test_process_on_reader_uses_saved_reader_and_intent(self, process_payment_intent):
        payment = StripePayment(intent_id="pi_terminal", terminal_reader_id="tmr_reader")

        payment.process_on_reader()

        process_payment_intent.assert_called_once_with("tmr_reader", payment_intent="pi_terminal")

    @patch("payments.models.stripe.terminal.Reader.retrieve")
    @patch("payments.models.stripe.PaymentIntent.retrieve")
    def test_terminal_status_reports_reader_decline(self, retrieve_intent, retrieve_reader):
        payment = StripePayment(intent_id="pi_terminal", terminal_reader_id="tmr_reader")
        retrieve_intent.return_value = SimpleNamespace(status="requires_payment_method")
        retrieve_reader.return_value = SimpleNamespace(action=SimpleNamespace(
            type="process_payment_intent",
            process_payment_intent=SimpleNamespace(payment_intent="pi_terminal"),
            status="failed",
            failure_message="Card declined",
        ))

        self.assertEqual(payment.get_terminal_status(), {"state": "failed", "message": "Card declined"})

    @patch("payments.models.stripe.terminal.Reader.retrieve")
    @patch("payments.models.stripe.PaymentIntent.retrieve")
    def test_terminal_status_reports_succeeded_intent(self, retrieve_intent, retrieve_reader):
        payment = StripePayment(intent_id="pi_terminal", terminal_reader_id="tmr_reader")
        retrieve_intent.return_value = SimpleNamespace(status="succeeded")

        self.assertEqual(payment.get_terminal_status(), {"state": "succeeded", "message": ""})
        retrieve_reader.assert_not_called()

    @patch("payments.models.stripe.terminal.Reader.cancel_action")
    @patch("payments.models.stripe.PaymentIntent.retrieve")
    def test_cancel_on_reader_cancels_action_and_intent(self, retrieve_intent, cancel_action):
        payment = StripePayment.objects.create(
            cart=self.cart,
            intent_id="pi_terminal_cancel",
            requested_payment=Money("1.00", "USD"),
            terminal_reader_id="tmr_reader",
        )

        payment.cancel_on_reader()

        cancel_action.assert_called_once_with("tmr_reader")
        retrieve_intent.assert_called_once_with("pi_terminal_cancel")
        retrieve_intent.return_value.cancel.assert_called_once_with()
        payment.refresh_from_db()
        self.assertTrue(payment.cancelled)


class StripePaymentOnlineLookupTests(TestCase):
    def test_online_checkout_ignores_terminal_payment(self):
        site, _ = Site.objects.get_or_create(domain="online-terminal.example", defaults={"name": "Online Test"})
        cart = Cart.objects.create(site=site, final_total=Money("20.00", "USD"))
        terminal_payment = StripePayment.objects.create(
            cart=cart,
            intent_id="pi_terminal",
            requested_payment=Money("5.00", "USD"),
            terminal_reader_id="tmr_reader",
        )

        with patch("payments.models.stripe.PaymentIntent.create",
                   return_value=SimpleNamespace(id="pi_online")) as create_intent:
            online_payment = StripePayment.get_create_or_update_intent_for_cart(cart)

        create_intent.assert_called_once()
        self.assertEqual(online_payment.intent_id, "pi_online")
        self.assertIsNone(online_payment.terminal_reader_id)
        terminal_payment.refresh_from_db()
        self.assertFalse(terminal_payment.cancelled)
