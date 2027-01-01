from django.db import migrations, models
import django.db.models.deletion
import djmoney.models.fields


class Migration(migrations.Migration):

    dependencies = [
        ('intake', '0034_alter_intakeignore_unique_together'),
    ]

    operations = [
        migrations.CreateModel(
            name='InvoiceLine',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.TextField(blank=True, null=True)),
                ('barcode', models.CharField(blank=True, max_length=50, null=True)),
                ('distributor_code', models.CharField(blank=True, max_length=200, null=True)),
                ('quantity', models.IntegerField(blank=True, null=True)),
                ('source_key', models.CharField(blank=True, max_length=64, null=True)),
                ('source_line_number', models.PositiveIntegerField(blank=True, null=True)),
                ('msrp_currency', djmoney.models.fields.CurrencyField(
                    choices=[('USD', 'USD $')], default='USD', editable=False, max_length=3, null=True)),
                ('msrp', djmoney.models.fields.MoneyField(
                    blank=True, decimal_places=2, default_currency='USD', max_digits=8, null=True)),
                ('cost_per_item_currency', djmoney.models.fields.CurrencyField(
                    choices=[('USD', 'USD $'), ('GBP', 'GBP £')], default='USD', editable=False, max_length=3,
                    null=True)),
                ('cost_per_item', djmoney.models.fields.MoneyField(
                    blank=True, currency_choices=[('USD', 'USD $'), ('GBP', 'GBP £')], decimal_places=4,
                    default_currency='USD', max_digits=8, null=True)),
                ('subtotal_currency', djmoney.models.fields.CurrencyField(
                    choices=[('USD', 'USD $'), ('GBP', 'GBP £')], default='USD', editable=False, max_length=3,
                    null=True)),
                ('subtotal', djmoney.models.fields.MoneyField(
                    blank=True, currency_choices=[('USD', 'USD $'), ('GBP', 'GBP £')], decimal_places=2,
                    default_currency='USD', max_digits=8, null=True)),
                ('po', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='invoice_lines',
                                         to='intake.purchaseorder')),
                ('purchase_order_lines', models.ManyToManyField(blank=True, related_name='invoice_lines',
                                                                to='intake.poline')),
            ],
            options={
                'unique_together': {('po', 'source_key', 'source_line_number')},
            },
        ),
    ]