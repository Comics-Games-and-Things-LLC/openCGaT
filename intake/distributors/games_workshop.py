import datetime
import os
import re
import traceback
from decimal import ROUND_UP, Decimal
from typing import Any

import pandas
from django.core.mail import mail_admins
from django.db import transaction
from django.db.models import Sum
from django.utils.text import slugify
from djmoney.money import Money

from game_info.models import Game
from intake.distributors.common import create_valhalla_item
from intake.distributors.utility import create_subfactions, create_factions, log
from intake.models import Distributor, DistributorInventoryFile, TradeRange, DistItem, PurchaseOrder, POLine
from openCGaT.management_util import email_report
from shop.models import Product, Publisher, InventoryItem, Category

HORUS_HERESY = "Warhammer: The Horus Heresy"

AERONAUTICA_IMPERIALIS = "Aeronautica Imperialis"

BLOOD_BOWL = "Blood Bowl"

CITIES_OF_SIGMAR = "Cities of Sigmar"

BEASTS_OF_CHAOS = "Beasts of Chaos"

AGE_OF_SIGMAR = "Warhammer: Age of Sigmar"

GREY_KNIGHTS = 'Grey Knights'

OGOR_MAWTRIBES = "Ogor Mawtribes"

ALLIANCE_DESTRUCTION = "Grand Alliance Destruction"

GRAND_ALLIANCE_CHAOS = "Grand Alliance Chaos"

GRAND_ALLIANCE_DEATH = "Grand Alliance Death"

SKAVEN = "Skaven"

SYLVANETH = "Sylvaneth"

STORMCAST_ETERNALS = "Stormcast Eternals"

SERAPHON = "Seraphon"

LUMINETH_REALM_LORDS = "Lumineth Realm-Lords"

DAUGHTERS_OF_KHAINE = "Daughters of Khaine"

IDONETH_DEEPKIN = "Idoneth Deepkin"

NECRONS = "Necrons"

IMPERIUM_OF_MAN = "Imperium of Man"

CHAOS_DAEMONS = "Chaos Daemons"

DEATH_GUARD = "Death Guard"

DRUKHARI = "Drukhari"

CRAFTWORLDS = "Craftworlds"

T_AU_EMPIRE = "T'au Empire"

ORKS = "Orks"

TYRANIDS = "Tyranids"

GENESTEALER_CULTS = "Genestealer Cults"

ASTRA_MILITARUM = "Astra Militarum"

ADEPTUS_MECHANICUS = 'Adeptus Mechanicus'

WARHAMMER_40K = "Warhammer 40k"

SPACE_MARINES = 'Space Marines'
CHAOS_SPACE_MARINES = 'Chaos Space Marines'
DEATHWATCH = 'Deathwatch'

dist_name = "Games Workshop"


def get_pack_quantity_from_name(name: str | None) -> int | None:
    if not name or not isinstance(name, str):
        return None
    # Matches patterns like 6PK, 6-pack, 6pk, 6-pk, 6 pk, 6 pack, 6packs, 6-packs, (6PK), [6PK], 6 PK, etc.
    match = re.search(r'(?:^|[\s\(\[\-_])(\d+)\s*[-_]?\s*(?:pk|pack|packs)\b', name, re.IGNORECASE)
    if match:
        qty = int(match.group(1))
        if qty > 0:
            return qty
    match = re.search(r'\b(?:pack|pk)\s+of\s+(\d+)\b', name, re.IGNORECASE)
    if match:
        qty = int(match.group(1))
        if qty > 0:
            return qty
    match = re.search(r'(?:^|[\s\(\[\-_])[xX]\s*(\d+)(?:[\s\)\]\-_]|$)', name)
    if match:
        qty = int(match.group(1))
        if qty > 0:
            return qty
    if re.search(r'\b(?:12|18|24)\s*ml\b', name, re.IGNORECASE):
        return 6
    return None


def read_new_release_summary(inv_file: DistributorInventoryFile):
    distributor = inv_file.distributor
    publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")

    file = pandas.ExcelFile(inv_file.file.read())
    dataframe = pandas.read_excel(file, header=0, converters={'Short Sales Code': str, 'Global Pack Code': str,
                                                              'Complete Barcode': str, 'Product Name': str,
                                                              'Format': str,
                                                              })
    records = dataframe.to_dict(orient='records')
    release_date = None
    inv_file.line_count = 0
    for row in records:
        print(row)
        name = row.get('Product Name')

        if isinstance(name, str) and "(fre" in name.lower():
            continue  # Ignore French products

        try:
            msrp = Money(row.get('US/$'), currency='USD', decimal_places=2)
            short_code = row.get('Short Sales Code')

            pack_quantity = get_pack_quantity_from_name(name)
            if pack_quantity:
                msrp = Money(Decimal(msrp.amount / Decimal(pack_quantity)).quantize(Decimal('.01'), rounding=ROUND_UP),
                             currency='USD', decimal_places=2)

            barcode = row.get('Complete Barcode').replace('-', '')
            maprice = Money(Decimal(msrp.amount * Decimal(.85)).quantize(Decimal('.01'), rounding=ROUND_UP),
                            currency='USD', decimal_places=2)
            dist_item = create_dist_item(barcode, distributor, maprice, msrp, name, short_code)
            if pack_quantity:
                dist_item.quantity_per_pack = pack_quantity
                dist_item.save()
            inv_file.items.add(dist_item)
            inv_file.line_count += 1

            global_pack_code = row.get('Global Pack Code', "")
            games, factions, categories = get_product_information_from_product_code(global_pack_code)

            product_barcode = None if pack_quantity or (
                barcode and Product.objects.filter(barcode=barcode).exists()
            ) else barcode
            with transaction.atomic():
                product = create_product(product_barcode, factions, games, name, short_code)

                dist_item.product = product
                dist_item.save()
                set_product_dates_and_listed(product, row.get('Release Date'), row.get('Order From'))
                product.order_cutoff_for_shops_date = product.release_date - datetime.timedelta(days=18)
                update_product_information(factions, games, maprice, msrp, product, publisher, short_code,
                                           global_pack_code, barcode=product_barcode)  # Calls product.save
                item = create_valhalla_item(product, price=maprice)
                if item:
                    item.enable_restock_alert = True
                    item.low_inventory_alert_threshold = 0
                    item.allow_backorders = True
                    item.preallocated = True
                    item.save()
                    print(product, product.release_date, item)
            if release_date is None or release_date < product.release_date:
                release_date = product.release_date
        except Exception as e:
            traceback.print_exc()
            mail_admins(
                "Failed to create a Games Workshop release product",
                f"Could not import product row: {row}\n\nError: {e}\n\n{traceback.format_exc()}",
                fail_silently=True,
            )

    print(release_date)
    inv_file.save()
    return


def create_dist_item(barcode: Any | None, distributor: Distributor, maprice: Money, msrp: Money, name: Any | None,
                     short_code: Any | None):
    DistItem.objects.filter(distributor=distributor, dist_barcode=barcode).delete()
    item, created = DistItem.objects.get_or_create(
        distributor=distributor,
        dist_barcode=barcode,
        defaults={
            "dist_number": short_code,
        }
    )
    item.dist_number = short_code
    item.dist_name = name
    item.dist_barcode = barcode
    item.msrp = msrp
    item.map = maprice
    item.save()
    return item


def import_records():
    distributor = Distributor.objects.get_or_create(dist_name=dist_name)[0]

    publisher, _ = Publisher.objects.get_or_create(name="Games Workshop")
    wh40k, _ = Game.objects.get_or_create(name=("%s" % WARHAMMER_40K))

    imperium40k, _ = wh40k.factions.get_or_create(name=("%s" % IMPERIUM_OF_MAN))
    spacemarines, _ = imperium40k.subfactions.get_or_create(name=SPACE_MARINES, game=wh40k)
    create_subfactions(spacemarines, ['Space Wolves',
                                      'Blood Angels',
                                      'Dark Angels',
                                      'Ultramarines',
                                      'Iron Hands',
                                      ('%s' % GREY_KNIGHTS),
                                      DEATHWATCH,
                                      'Imperial Fists',
                                      'White Scars'])
    create_subfactions(imperium40k, [
        'Adeptus Soroitas',
        'Adeptus Custodes',
        ('%s' % ADEPTUS_MECHANICUS),
        ("%s" % ASTRA_MILITARUM),
        "Imperial Knights",
        "Inquisition",
        "Officio Assassinorum",
        "Sisters of Silence",
    ])
    chaos40k, _ = wh40k.factions.get_or_create(name="Armies of Chaos")

    create_subfactions(chaos40k, [
        ("%s" % CHAOS_DAEMONS),
        "Chaos Knights",
        CHAOS_SPACE_MARINES,
        ("%s" % DEATH_GUARD),
        "Thousand Sons",
        "World Eaters",
    ])

    eldar40k, _ = wh40k.factions.get_or_create(name='Eldar')
    create_subfactions(eldar40k, [
        ("%s" % CRAFTWORLDS),
        ("%s" % DRUKHARI),
        "Harlequins",
        "Ynnari",
    ])
    tyranids40k, _ = wh40k.factions.get_or_create(name='Tyranid Broods')
    create_subfactions(tyranids40k, [
        ("%s" % GENESTEALER_CULTS),
        ("%s" % TYRANIDS),
        "Brood Brothers"
    ])

    create_factions(wh40k, [
        ("%s" % NECRONS),
        ("%s" % ORKS),
        ("%s" % T_AU_EMPIRE)
    ])

    aos, _ = Game.objects.get_or_create(name=("%s" % AGE_OF_SIGMAR))
    order, _ = aos.factions.get_or_create(name="Grand Alliance Order")
    create_subfactions(order, [("%s" % CITIES_OF_SIGMAR),
                               ("%s" % DAUGHTERS_OF_KHAINE),
                               "Fyreslayers",
                               ("%s" % IDONETH_DEEPKIN),
                               "Kharadron Overlords",
                               ("%s" % LUMINETH_REALM_LORDS),
                               ("%s" % SERAPHON),
                               ("%s" % STORMCAST_ETERNALS),
                               ("%s" % SYLVANETH)
                               ])
    aoschaos, _ = aos.factions.get_or_create(name=("%s" % GRAND_ALLIANCE_CHAOS))
    create_subfactions(aoschaos, [
        ("%s" % BEASTS_OF_CHAOS),
        "Blades of Khorne",
        "Disciples of Tzeentch",
        "Hedonites of Slaanesh",
        "Maggotkin of Nurgle",
        ("%s" % SKAVEN),
        "Slaves to Darkness",

    ])
    aosdeath, _ = aos.factions.get_or_create(name=("%s" % GRAND_ALLIANCE_DEATH))
    create_subfactions(aosdeath, [
        "Flesh-eater Courts",
        "Nighthaunt",
        "Ossiarch Bonereapers",
        "Soulblight Gravelords"
    ])

    aosdestruction, _ = aos.factions.get_or_create(name=("%s" % ALLIANCE_DESTRUCTION))
    create_subfactions(aosdestruction, [
        "Gloomspite Gitz",
        ("%s" % OGOR_MAWTRIBES),
        "Orruk Warclans",
        "Sons of Behemat",
    ])

    # reset existing trade ranges:
    TradeRange.objects.filter(distributor=distributor).delete()

    trade_range_name = None
    # trade_range_name = "US Price Adjustment File - 09.08.xlsx"
    inventories_path = './intake/inventories/'
    if trade_range_name is None and os.path.exists(inventories_path):
        for filename in os.listdir(inventories_path):
            if "Trade Range" in filename or "USA PRICE RISE" in filename or "US Price Adjustment" in filename:
                trade_range_name = filename
    if trade_range_name is None:
        print("Please have a file with 'Trade Range' or 'USA Price Rise' in the inventories folder")
        return
    file = pandas.ExcelFile(os.path.join(inventories_path, trade_range_name))
    sheet_name = 'USA' if 'USA' in file.sheet_names else 0
    if "US Price Adjustment" in trade_range_name:
        dataframe = pandas.read_excel(file, header=3, sheet_name='USD Pricelist',
                                      converters={'Product': str, 'Barcode': str, 'Product Code': str})
    else:
        dataframe = pandas.read_excel(file, header=0, sheet_name=sheet_name,
                                      converters={'Product': str, 'Barcode': str})

    records = dataframe.to_dict(orient='records')
    os.makedirs("reports", exist_ok=True)
    created_products_list = open(f"reports/created_products_{datetime.datetime.now()}.txt", "w")

    checked_short_codes = []

    price_adjustment_csv = open(f"reports/valhalla_inventory_price_adjustments_gw_{datetime.datetime.now()}.csv", "w")

    f = open(f"reports/gw_price_adjustments_{datetime.datetime.now()}.txt", "a")
    log(f, "Creating products and adjusting prices for games workshop")
    for row in records:
        # print(row)
        try:
            product_code = row.get('Product', row.get("Product Code"))
            if pandas.isna(product_code) or str(product_code).lower() == 'nan':
                product_code = None
            else:
                product_code = str(product_code).strip()

            short_code = row.get('Short Code', row.get("SS Code", row.get("Short Sales Code", row.get("Short"))))
            if pandas.isna(short_code) or str(short_code).lower() == 'nan':
                short_code = None
            else:
                short_code = str(short_code).strip()

            if short_code:
                checked_short_codes.append(short_code)

            name = row.get('Description', row.get('Product Name', row.get('Name')))
            if pandas.isna(name) or str(name).lower() == 'nan':
                name = None
            else:
                name = str(name).strip()

            barcode = row.get('Barcode', row.get('Complete Barcode'))
            if pandas.isna(barcode) or str(barcode).lower() == 'nan':
                barcode = None
            else:
                barcode = str(barcode).strip().replace('-', '').split('.')[0]
                if barcode == '':
                    barcode = None

            msrp_val = row.get('US/$ Retail', row.get("New US Retail Price", row.get("US/$", row.get("Retail Price",
                                                                                                     row.get("MSRP",
                                                                                                             row.get(
                                                                                                                 "US Retail"))))))
            if pandas.isna(msrp_val) or msrp_val is None or str(msrp_val).strip() == '':
                continue
            msrp = Money(msrp_val, currency='USD', decimal_places=2)

            dist_price_val = row.get('US/$ Trade',
                                     row.get("New US Trade Price", row.get("US Trade", row.get("Trade Price"))))
            if dist_price_val is not None and not pandas.isna(dist_price_val) and str(dist_price_val).strip() != '':
                dist_price = Money(dist_price_val, currency='USD')
            else:
                dist_price = None

            pack_quantity = get_pack_quantity_from_name(name)
            if pack_quantity:
                msrp = Money(Decimal(msrp.amount / Decimal(pack_quantity)).quantize(Decimal('.01'), rounding=ROUND_UP),
                             currency='USD', decimal_places=2)
                if dist_price is not None:
                    dist_price = Money(Decimal(dist_price.amount / Decimal(pack_quantity)).quantize(Decimal('.01'), rounding=ROUND_UP),
                                       currency='USD', decimal_places=2)

            maprice = Money(Decimal(msrp.amount * Decimal(.85)).quantize(Decimal('.01'), rounding=ROUND_UP),
                            currency='USD', decimal_places=2)

            games, factions, categories = get_product_information_from_product_code(product_code)
            range_code = row.get("Module")
            if pandas.isna(range_code):
                range_code = None
            trade_range = None
            if range_code:
                trade_range, _ = TradeRange.objects.get_or_create(code=range_code, distributor=distributor,
                                                                  defaults={'name': range_code})

            if (name and name.strip() != '') or (barcode and barcode.strip() != '') or (
                    short_code and short_code.strip() != ''):
                if barcode:
                    DistItem.objects.filter(distributor=distributor, dist_barcode=barcode).delete()
                    item, created = DistItem.objects.get_or_create(
                        distributor=distributor,
                        dist_barcode=barcode,
                        defaults={
                            "dist_number": short_code,
                        }
                    )
                    item.dist_number = short_code
                    item.dist_barcode = barcode
                elif short_code:
                    DistItem.objects.filter(distributor=distributor, dist_number=short_code).delete()
                    item, created = DistItem.objects.get_or_create(
                        distributor=distributor,
                        dist_number=short_code,
                    )
                    item.dist_number = short_code
                    item.dist_barcode = barcode
                else:
                    item = None

                created = False
                products = []
                if not pack_quantity and barcode and Product.objects.filter(barcode=barcode).exists():
                    products = list(Product.objects.filter(barcode=barcode))
                elif short_code and Product.objects.filter(publisher_short_sku=short_code).exists():
                    products = list(Product.objects.filter(publisher_short_sku=short_code))
                else:
                    if not name:
                        continue
                    # Don't create products right now
                    continue
                    # Create the new product
                    created = True
                    products = [create_product(None if pack_quantity else barcode, factions, games, name, short_code)]

                if item:
                    item.dist_name = name or (products[0].name if products else None)
                    item.dist_barcode = barcode
                    item.dist_price = dist_price
                    item.msrp = msrp
                    item.map = maprice
                    item.trade_range.clear()
                    if trade_range:
                        item.trade_range.add(trade_range)
                    item.quantity_per_pack = pack_quantity or (row.get("Pack Qty") if not pandas.isna(row.get("Pack Qty")) else None)
                    if products:
                        item.product = products[0]
                    item.save()

                for product in products:
                    update_product_information(factions, games, maprice, msrp, product, publisher, short_code,
                                               product_code, barcode=None if pack_quantity else barcode)

                    create_valhalla_item(product, f=f, only_adjust_default_price=True,
                                         price_adjustment_csv=price_adjustment_csv)

        except Exception as e:
            traceback.print_exc()
            print("Not full line, can't get values or other error")
            exit(1)

    hidden_products_log = hide_products(checked_short_codes, publisher)
    f.flush()
    price_adjustment_csv.flush()
    hidden_products_log.flush()

    email_report("GW Price Adjustments", [f.name, price_adjustment_csv.name, hidden_products_log.name], )


def set_product_dates_and_listed(product, release_date, preorder_date):
    if release_date is not None and not pandas.isna(release_date):
        if hasattr(release_date, 'date'):
            product.release_date = release_date.date()
        elif isinstance(release_date, datetime.date):
            product.release_date = release_date
        product.purchasable_on_release = True
        product.listed_on_release = True
        product.visible_on_release = True
    if preorder_date is not None and not pandas.isna(preorder_date):
        if hasattr(preorder_date, 'date'):
            product.preorder_or_secondary_release_date = preorder_date.date()
        elif isinstance(preorder_date, datetime.date):
            product.preorder_or_secondary_release_date = preorder_date
        product.purchasable_on_preorder_secondary = True
        product.listed_on_preorder_secondary = True
        product.visible_on_preorder_secondary = True


def update_product_information(factions: list[Any], games: list[Any], maprice: Money, msrp: Money,
                               product: Product | Any, publisher: Publisher, short_code: Any | None,
                               sku: str | None = None, barcode: str | None = None):
    if product.publisher_short_sku is None and short_code:
        product.publisher_short_sku = short_code

    # GW products in the trade range should always be all retail, reset it if we forgot.
    product.all_retail = True
    product.publisher = publisher
    product.msrp = msrp
    product.map = maprice
    if sku:
        product.publisher_sku = sku
    if barcode and not product.barcode:
        if not Product.objects.filter(barcode=barcode).exclude(id=product.id).exists():
            product.barcode = barcode
    product.page_is_draft = False

    # Set these if they are blank but don't override any existing ones.
    if games and not product.games.exists():
        product.games.set(games)
    if factions and not product.factions.exists():
        product.factions.set(factions)

    product.save()


def create_product(barcode: Any | None, factions: list[Any], games: list[Any], name: Any | None,
                   short_code: Any | None) -> list[Product]:
    if get_pack_quantity_from_name(name):
        barcode = None

    # Append year to name if there's any existing.
    if Product.objects.filter(slug=slugify(name)).exists():
        name += f" ({datetime.datetime.today().year})"

    product = Product.objects.create(
        barcode=barcode,
        release_date=datetime.date.today(),
        name=name.title(),
    )

    product.games.set(games)
    product.factions.set(factions)

    if product.publisher_short_sku is None:
        product.publisher_short_sku = short_code
        print(f"Set short code on {product.name} to {short_code}")

    # Get products this product could be replacing, that aren't already replaced.
    old_short_code_products = Product.objects.filter(publisher_short_sku=short_code) \
        .exclude(barcode=barcode, replaced_by__isnull=False)

    if old_short_code_products.count() == 1:
        old_product = old_short_code_products.get()
        if old_product:
            old_product.replaced_by = product
            old_product.save()
    return product


def hide_products(checked_short_codes, publisher):
    hobby_products, _ = Category.objects.get_or_create(name="Hobby Products")
    os.makedirs("reports", exist_ok=True)
    hidden_products_log = open(f"reports/hidden_products_{datetime.datetime.now()}.txt", "w")
    for product in Product.objects.filter(publisher=publisher) \
            .exclude(publisher_short_sku__in=checked_short_codes).exclude(page_is_draft=True) \
            .exclude(categories=hobby_products):
        count = InventoryItem.objects.filter(product=product).aggregate(sum=Sum("current_inventory"))['sum'] or 0
        if product.release_date and product.release_date > datetime.date.today():
            continue
        if count > 0:
            log(hidden_products_log, f"Hid {product.name}, which we had {count}")
            product.page_is_draft = True
            product.save()
        else:
            log(hidden_products_log, f"Hid {product.name}, since there was no stock")
            product.page_is_draft = True
            product.save()
    return hidden_products_log


def unhide_products(checked_short_codes, publisher, log_file=None):
    for product in Product.objects.filter(publisher=publisher, publisher_short_sku__in=checked_short_codes, page_is_draft=True):
        count = InventoryItem.objects.filter(product=product).aggregate(sum=Sum("current_inventory"))['sum'] or 0
        if count > 0:
            if log_file:
                log(log_file, f"Unhid {product.name}, which we had {count}")
            product.page_is_draft = False
            product.save()


def get_product_information_from_product_code(product_code):
    if not product_code or not isinstance(product_code, str):
        return [], [], []

    game_code = product_code[4:6] if len(product_code) >= 6 else None

    games = []
    if game_code == "01":
        games.append(Game.objects.get_or_create(name=WARHAMMER_40K)[0])
    elif game_code == "02":
        games.append(Game.objects.get_or_create(name=AGE_OF_SIGMAR)[0])
    elif game_code == "26":
        games.append(Game.objects.get_or_create(name="Legions Imperialis")[0])
    elif game_code == "05":
        games.append(Game.objects.get_or_create(name="Necromunda")[0])
    elif game_code == "06":
        games.append(Game.objects.get_or_create(name="Warhammer Quest")[0])
    elif game_code == "07":
        games.append(Game.objects.get_or_create(name="Warhammer Underworlds")[0])
    elif game_code == "09":
        games.append(Game.objects.get_or_create(name=("%s" % BLOOD_BOWL))[0])
    elif game_code == "14":
        games.append(Game.objects.get_or_create(name="Middle-earth™ Strategy Battle Game")[0])
    elif game_code == "14":
        games.append(Game.objects.get_or_create(name=("%s" % AERONAUTICA_IMPERIALIS))[0])
    elif game_code == "30":
        games.append(Game.objects.get_or_create(name=("%s" % HORUS_HERESY))[0])
    factions = []

    faction_code = product_code[6:8] if len(product_code) >= 8 else None

    for game in games:
        faction = None
        if game.name == WARHAMMER_40K:
            if faction_code == "01":
                faction, _ = game.factions.get_or_create(name=SPACE_MARINES)
            elif faction_code == "02":
                faction, _ = game.factions.get_or_create(name=CHAOS_SPACE_MARINES)
            elif faction_code == "03":
                faction, _ = game.factions.get_or_create(name=ORKS)
            elif faction_code == "04":
                faction, _ = game.factions.get_or_create(name=CRAFTWORLDS)
            elif faction_code == "05":
                faction, _ = game.factions.get_or_create(name=ASTRA_MILITARUM)
            elif faction_code == "06":
                faction, _ = game.factions.get_or_create(name=TYRANIDS)
            elif faction_code == "07":
                faction, _ = game.factions.get_or_create(name=GREY_KNIGHTS)
            elif faction_code == "08":
                faction, _ = game.factions.get_or_create(name=IMPERIUM_OF_MAN)
            elif faction_code == "09":
                faction, _ = game.factions.get_or_create(name=DEATHWATCH)
            elif faction_code == "10":
                faction, _ = game.factions.get_or_create(name=NECRONS)
            elif faction_code == "12":
                faction, _ = game.factions.get_or_create(name=DRUKHARI)
            elif faction_code == "13":
                faction, _ = game.factions.get_or_create(name=T_AU_EMPIRE)
            elif faction_code == "16":
                faction, _ = game.factions.get_or_create(name=ADEPTUS_MECHANICUS)
            elif faction_code == "17":
                faction, _ = game.factions.get_or_create(name=GENESTEALER_CULTS)
        elif game.name == AGE_OF_SIGMAR:
            if faction_code == "01":  # Chaos, probably old Warriors of Chaos?
                faction, _ = game.factions.get_or_create(name=GRAND_ALLIANCE_CHAOS)
            elif faction_code == "02":  # Empire/Humans
                faction, _ = game.factions.get_or_create(name=CITIES_OF_SIGMAR)
            elif faction_code == "04":  # Wood elves
                faction, _ = game.factions.get_or_create(name=SYLVANETH)
            # 5 is dwarves, but could be either variety so leaving uncategorized
            elif faction_code == "06":
                faction, _ = game.factions.get_or_create(name=SKAVEN)
            elif faction_code == "07":  # Vampire counts
                faction, _ = game.factions.get_or_create(name=GRAND_ALLIANCE_DEATH)
            elif faction_code == "08":
                faction, _ = game.factions.get_or_create(name=SERAPHON)
            # 9 is orks and goblins, which is difficult because they are currently two separate factions
            elif faction_code == "09":
                faction, _ = game.factions.get_or_create(name=ALLIANCE_DESTRUCTION)
            elif faction_code == "10":
                faction, _ = game.factions.get_or_create(name=LUMINETH_REALM_LORDS)
            elif faction_code == "12":
                faction, _ = game.factions.get_or_create(name=DAUGHTERS_OF_KHAINE)
            elif faction_code == "13":
                faction, _ = game.factions.get_or_create(name=OGOR_MAWTRIBES)
            elif faction_code == "16":
                faction, _ = game.factions.get_or_create(name=BEASTS_OF_CHAOS)
            elif faction_code == "18":
                faction, _ = game.factions.get_or_create(name=STORMCAST_ETERNALS)
            elif faction_code == "19":
                faction, _ = game.factions.get_or_create(name=IDONETH_DEEPKIN)
        elif game.name == BLOOD_BOWL:
            if faction_code == "01":  # Chaos
                faction, _ = game.factions.get_or_create(name="Chaos")
            elif faction_code == "02":  # Humans
                faction, _ = game.factions.get_or_create(name="Humans")
            elif faction_code == "04":  # Wood elves
                faction, _ = game.factions.get_or_create(name="Wood Elves")
            elif faction_code == "05":
                faction, _ = game.factions.get_or_create(name="Dwarves")
            elif faction_code == "06":
                faction, _ = game.factions.get_or_create(name=SKAVEN)
            elif faction_code == "08":
                faction, _ = game.factions.get_or_create(name="Lizardmen")
            elif faction_code == "09":
                faction, _ = game.factions.get_or_create(name="Orcs & Goblins")
            elif faction_code == "12":
                faction, _ = game.factions.get_or_create(name="Dark Elves")
            elif faction_code == "13":
                faction, _ = game.factions.get_or_create(name="Ogres")
        # TODO: LOTR # Orcs, Humans, Monsters, Generic. Not useful enough to make distinctions, will come back to it later.
        elif game.name == AERONAUTICA_IMPERIALIS:
            if faction_code == "01":
                faction, _ = game.factions.get_or_create(name=SPACE_MARINES)
            elif faction_code == "03":
                faction, _ = game.factions.get_or_create(name=ORKS)
            elif faction_code == "04":
                faction, _ = game.factions.get_or_create(name=CRAFTWORLDS)
            elif faction_code == "08":
                faction, _ = game.factions.get_or_create(name="Imperial Navy")
            elif faction_code == "13":
                faction, _ = game.factions.get_or_create(name=T_AU_EMPIRE)
        elif game.name == HORUS_HERESY:
            if faction_code == "01":
                faction, _ = game.factions.get_or_create(name="Adeptus Astartes")
            elif faction_code == "02":
                faction, _ = game.factions.get_or_create(name="Traitor Astartes")
            elif faction_code == "05":
                faction, _ = game.factions.get_or_create(name="Solar Auxilia")
            elif faction_code == "08":
                faction, _ = game.factions.get_or_create(name="Imperial Knights")
            elif faction_code == "16":
                faction, _ = game.factions.get_or_create(name="Mechanicum")
        elif game.name == "Legions Imperialis":
            if faction_code == "01":
                faction, _ = game.factions.get_or_create(name="Adeptus Astartes")
            elif faction_code == "05":
                faction, _ = game.factions.get_or_create(name="Solar Auxilia")

        if faction is not None:
            factions.append(faction)

    if product_code.startswith("99129915"):  # Chaos Daemons
        games.append(Game.objects.get_or_create(name=WARHAMMER_40K)[0])
        games.append(Game.objects.get_or_create(name=AGE_OF_SIGMAR)[0])
        for game in games:
            faction, _ = game.factions.get_or_create(name=CHAOS_DAEMONS)
            factions.append(faction)
    categories = []
    # hobby_products, _ = Category.objects.get_or_create(name="Hobby Products")
    # paints, _ = Category.get_or_create(name="Paints")
    # citadel_paints, _ = paints.get_children().get_or_create(name="Citadel Paints")
    # if product_code.startswith("991899"):  # Paint
    #     if product_code.startswith("99189950"):  # Base Paint
    #         categories.append(citadel_paints.get_children().get_or_create(name='Base Paints')[0])
    #     elif product_code.startswith("99189951"):  # Layer
    #         categories.append(citadel_paints.get_children().get_or_create(name='Layer Paints')[0])
    #     elif product_code.startswith("99189952"):  # Dry
    #         categories.append(citadel_paints.get_children().get_or_create(name='Drybrush Paints')[0])
    #     elif product_code.startswith("99189953"):  # Shade
    #         categories.append(citadel_paints.get_children().get_or_create(name='Shade Paints')[0])
    #     elif product_code.startswith("99189956"):  # Technical
    #         categories.append(citadel_paints.get_children().get_or_create(name='Technical Paints')[0])
    #     elif product_code.startswith("99189958"):  # Airbrush
    #         categories.append(citadel_paints.get_children().get_or_create(name='Airbrush Paints')[0])
    #     elif product_code.startswith("99189960"):  # Contrast
    #         categories.append(citadel_paints.get_children().get_or_create(name='Contrast Paints')[0])

    return games, factions, categories


def get_dist_object():
    return Distributor.objects.get(dist_name="Games Workshop")


def read_pdf_invoice(invoice_source):
    from intake.models import PoInvoiceFile
    from intake.distributors.invoice_line_utils import get_invoice_source_key

    source_key = get_invoice_source_key(invoice_source)
    if isinstance(invoice_source, PoInvoiceFile):
        pdf_file = invoice_source.file
        po = invoice_source.po
    else:
        pdf_file = invoice_source
        po_name = invoice_source.split("/")[-1].split(".")[0]  # Get file name without extension
        po_name = po_name.split("_")[1]  # inv_####_date_time
        po = PurchaseOrder.objects.get(po_number=po_name, distributor=get_dist_object())

    if not po:
        raise ValueError("Could not find purchase order for this PDF, skipping.")

    return po, get_invoice_lines(pdf_file, po, source_key=source_key)


def get_invoice_lines(pdf_file, po, source_key=None):
    import pypdf_table_extraction
    from intake.distributors.invoice_line_utils import get_invoice_source_key, money_or_none, save_invoice_line

    source_key = source_key or get_invoice_source_key(pdf_file)

    tables = pypdf_table_extraction.read_pdf(pdf_file,
                                             flavor='stream',
                                             pages="1-end",
                                             row_tol=4,
                                             )
    lines = []
    lines_that_could_not_be_parsed = []
    for i, table in enumerate(tables):
        print(f"Table {i}")
        if table.df.to_numpy()[0].tolist()[0] != 'Item #':
            continue
        df = table.df
        # Grab the first row for the new header
        new_header = df.iloc[0]
        # Take the data less the header row
        df = df[1:]
        # Set the new header
        df.columns = new_header
        # Optional: Reset the index to be contiguous
        df = df.reset_index(drop=True)
        for line in df.to_dict(orient='records'):
            if not line["Ship"] or line['Ship'] == '*\nQty':
                continue
            print(line)
            internal_line = {}
            internal_line["MSRP"] = line['MSRP']
            internal_line["Quantity"] = line['Ship']
            internal_line["Short Code"] = line['Short']
            internal_line["Description"] = line['Description']
            internal_line["Cost"] = line['Unit']
            lines.append(internal_line)

    for i, line in enumerate(lines):
        print(line)
        barcode = find_barcode_from_product(line["Short Code"])
        currency = po.distributor.currency
        try:
            quantity = round(float(line["Quantity"]))
        except (TypeError, ValueError):
            quantity = None
        cost = money_or_none(line["Cost"], currency)
        msrp = money_or_none(line["MSRP"], currency)
        subtotal = cost * quantity if cost is not None and quantity is not None else None
        invoice_line = save_invoice_line(
            po,
            source_key,
            i + 1,
            name=line["Description"],
            barcode=barcode,
            distributor_code=line["Short Code"],
            quantity=quantity,
            msrp=msrp,
            cost_per_item=cost,
            subtotal=subtotal,
        )
        if barcode is None:
            lines_that_could_not_be_parsed.append(line)
            print("Could not find product for this short code.")

            continue

        po_lines = POLine.objects.filter(po=po, barcode=barcode)
        if not po_lines.exists():
            lines_that_could_not_be_parsed.append(line)
            print("Could not find line for this product.")
            continue

        po_line = po_lines.first()
        if not po_line.expected_quantity:
            po_line.expected_quantity = round(float(line["Quantity"]))

        try:
            if not po_line.cost_per_item:
                po_line.cost_per_item = cost
            if not po_line.msrp_on_line:
                po_line.msrp_on_line = msrp

        except Exception as e:
            lines_that_could_not_be_parsed.append(line)
            print(f"Error parsing line: {e}")
            continue

        if not po_line.line_number:
            po_line.line_number = i + 1  # offset by one

        po_line.save()
        invoice_line.purchase_order_lines.add(po_line)

    return po, lines_that_could_not_be_parsed


def find_barcode_from_product(short_code):
    products = Product.objects.filter(publisher_short_sku=short_code)
    if products.count() == 1:
        product = products.first()
        return product.barcode
    if not products.exists():
        return None
    return products.order_by("-release_date").first().barcode


def find_barcode_from_article(sku):
    products = Product.objects.filter(publisher_sku=sku)
    if products.count() == 1:
        product = products.first()
        return product.barcode
    if not products.exists():
        return None
    return products.order_by("-release_date").first().barcode
