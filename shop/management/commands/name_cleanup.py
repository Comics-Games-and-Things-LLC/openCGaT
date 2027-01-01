import datetime

from django.core.management import BaseCommand

from intake.distributors.utility import log
from openCGaT.management_util import email_report
from shop.models import Product, Category


class Command(BaseCommand):
    def handle(self, *args, **options):
        hobby_products, _ = Category.objects.get_or_create(name="Hobby Products")
        logfile = open(f"reports/Renam_products_log_{datetime.datetime.now()}.txt", "w")

        phrases = {"17.0ml": "17ml",
                   "17 ml": "17ml",
                   "(18ml)": "18ml",
                   "18.0ml": "18ml",
                   "200.0ml": "200ml",
                   "200 ml": "200ml",
                   "32.0ml": "32ml",
                   "60.0ml": "60ml",
                   "85.0ml": "85ml",
                   }

        for product in Product.objects.all():
            updated = False
            old_name = product.name
            for phrase, replacement in phrases.items():
                if phrase in product.name:
                    product.name = product.name.replace(phrase, replacement)
                    updated = True
            if updated:
                product.save()
                log(logfile, f"Updated {old_name} to {product.name}\n")

        logfile.flush()
        email_report("Rename Log", [logfile.name])
