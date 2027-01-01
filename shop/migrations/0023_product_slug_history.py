from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0022_item_pin_at_pos'),
    ]

    operations = [
        migrations.CreateModel(
            name='PreviousProductSlug',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('slug', models.SlugField(db_index=True, max_length=200)),
                ('product', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='previous_slugs', to='shop.product')),
            ],
            options={
                'constraints': [
                    models.UniqueConstraint(fields=('product', 'slug'), name='unique_previous_slug_per_product'),
                ],
            },
        ),
    ]