"""Deterministic data generator: the same config always gives exactly the same rows.

Pure Python with one seeded random.Random. Never iterate over a set here: string hashing
differs between processes and would change the order in which random numbers are drawn.
"""

import random
from bisect import bisect
from calendar import monthrange
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import accumulate

from app.config import DataConfig
from app.db import catalog as cat

CENT = Decimal("0.01")
# Festive peak around Dussehra and Diwali, small peaks for January and August sales.
MONTH_WEIGHT = {1: 1.15, 2: 0.85, 3: 0.95, 4: 0.9, 5: 0.95, 6: 0.9, 7: 0.95, 8: 1.15, 9: 1.05, 10: 1.7, 11: 1.5, 12: 1.1}


def days(n: int) -> timedelta:
    return timedelta(days=n)


def clamp(value, low, high):
    return max(low, min(high, value))


class Picker:
    """Weighted choice with precomputed cumulative weights, optionally from a prefix only."""

    def __init__(self, items, weights):
        self.items = list(items)
        self.cumulative = list(accumulate(weights))

    def pick(self, rng: random.Random, prefix: int | None = None):
        size = len(self.items) if prefix is None else prefix
        point = rng.random() * self.cumulative[size - 1]
        return self.items[min(bisect(self.cumulative, point, 0, size), size - 1)]


class Generator:
    def __init__(self, config: DataConfig):
        self.cfg = config
        self.rng = random.Random(config.seed)
        self.tables: dict[str, list[tuple]] = {}
        self.city_picker = Picker(cat.CITIES, [c[3] for c in cat.CITIES])

    def run(self) -> dict[str, list[tuple]]:
        """Return rows per table, in an order that satisfies the foreign keys."""
        self.make_categories()
        self.make_customers_and_addresses()
        self.make_vendors()
        self.make_products()
        self.make_vendor_products()
        self.make_warehouses_and_inventory()
        self.make_orders()
        self.make_purchase_orders()
        return self.tables

    def random_date(self, start: date, end: date) -> date:
        return start + days(self.rng.randint(0, (end - start).days))

    # --- reference data -------------------------------------------------------------------

    def make_categories(self):
        rows, self.subcategories = [], []
        for name, (return_extra, subs) in cat.CATEGORIES.items():
            parent_id = len(rows) + 1
            rows.append((parent_id, name, None))
            for sub_name, low, high, nouns in subs:
                rows.append((len(rows) + 1, sub_name, parent_id))
                self.subcategories.append((len(rows), parent_id, low, high, nouns, return_extra))
        self.tables["categories"] = rows

    def make_customers_and_addresses(self):
        rng, cfg = self.rng, self.cfg
        surname = Picker([s for s, _ in cat.SURNAMES], [w for _, w in cat.SURNAMES])
        opened = cfg.start - days(540)
        # 45% of customers joined before the first order date, so early months have buyers.
        signups = sorted(
            self.random_date(opened, cfg.start) if rng.random() < 0.45 else self.random_date(cfg.start, cfg.today)
            for _ in range(cfg.customers)
        )
        customers, addresses = [], []
        self.customer_weight, self.last_active, self.price_taste = [], [], []
        self.billing, self.shipping = [], []
        for cid, signup in enumerate(signups, start=1):
            first, last = rng.choice(cat.FIRST_NAMES), surname.pick(rng)
            business = rng.random() < 0.08
            status = rng.choices(["active", "inactive", "blocked"], [88, 9, 3])[0]
            email = f"{first}.{last.replace(chr(39), '')}{cid}@example.com".lower()
            phone = None if rng.random() < 0.12 else f"9{rng.randint(0, 999_999_999):09d}"
            customers.append((cid, first, last, email, phone, "business" if business else "individual", status, signup))

            # 7% never order. Frequent buyers and big spenders are mostly different people.
            never_orders = rng.random() < 0.07
            self.customer_weight.append(0.0 if never_orders else rng.lognormvariate(0, 0.9))
            self.price_taste.append(rng.choice([0.4, 1.0, 1.0, 2.5]))
            churned = rng.random() < 0.3
            self.last_active.append(self.random_date(signup, cfg.today) if churned else cfg.today)

            home = self.city_picker.pick(rng)
            ship = self.city_picker.pick(rng) if rng.random() < 0.35 else home
            addresses.append(self.address(len(addresses) + 1, cid, "billing", True, home))
            self.billing.append(len(addresses))
            addresses.append(self.address(len(addresses) + 1, cid, "shipping", True, ship))
            self.shipping.append([len(addresses)])
            if rng.random() < 0.2:
                extra = self.city_picker.pick(rng)
                addresses.append(self.address(len(addresses) + 1, cid, "shipping", False, extra))
                self.shipping[-1].append(len(addresses))
        self.signups = signups
        self.tables["customers"] = customers
        self.tables["addresses"] = addresses

    def address(self, address_id, customer_id, kind, is_default, city):
        line = f"{self.rng.randint(1, 250)}, {self.rng.choice(cat.STREETS)}"
        pincode = f"{city[2]}{self.rng.randint(1, 99):03d}"
        return (address_id, customer_id, kind, is_default, line, city[0], city[1], pincode)

    def make_vendors(self):
        rng, cfg = self.rng, self.cfg
        # Vendor names reuse customer surnames and city names, so a value can match several columns.
        prefixes = [s for s, _ in cat.SURNAMES] + cat.VENDOR_PREFIXES + [c[0] for c in cat.CITIES]
        names = rng.sample([f"{p} {s}" for p in prefixes for s in cat.VENDOR_SUFFIXES], cfg.vendors)
        rows, self.vendor = [], []
        for vid, name in enumerate(names, start=1):
            city = self.city_picker.pick(rng)
            email = None if rng.random() < 0.1 else f"sales@{''.join(c for c in name.lower() if c.isalnum())}.example"
            status = "inactive" if rng.random() < 0.08 else "active"
            onboarded = self.random_date(cfg.start - days(700), cfg.start)
            rows.append((vid, name, email, city[0], city[1], status, onboarded))
            # Vendors are close in size but differ a lot in discounts, returns and quality, so vendor
            # rankings depend on the metric. A wider size spread would make every ranking the same.
            self.vendor.append({
                "weight": rng.lognormvariate(0, 0.3),
                "discount": rng.choice([0.05, 0.1, 0.2, 0.35]),
                "return_rate": rng.choice([0.02, 0.05, 0.1, 0.22]),
                "quality": rng.uniform(3.0, 4.7),
                "price_factor": rng.uniform(0.94, 1.06),
                "parents": rng.sample(range(len(cat.CATEGORIES)), rng.choice([1, 2, 2, 3])),
            })
        self.tables["vendors"] = rows

    def make_products(self):
        rng, cfg = self.rng, self.cfg
        rows, used, originals, self.product = [], set(), [], []
        while len(rows) < cfg.products:
            pid = len(rows) + 1
            if originals and rng.random() < 0.15:  # near-duplicate of an earlier product
                base_id = rng.choice(originals)
                base = rows[base_id]
                name = f"{base[1]} {rng.choice(cat.VARIANTS)}"
                sub = self.product[base_id]["sub"]
                brand, price = base[3], float(base[4]) * rng.uniform(1.05, 1.5)
            else:
                sub = rng.choice(self.subcategories)
                brand = None if rng.random() < 0.1 else rng.choice(cat.BRANDS)
                name = " ".join(filter(None, [brand, rng.choice(cat.LINES), rng.choice(sub[4])]))
                price = sub[2] * (sub[3] / sub[2]) ** rng.random()
                base_id = None
            if name in used:
                continue
            if base_id is None:
                originals.append(len(rows))
            used.add(name)
            price = Decimal(max(49, round(price / 10) * 10 - 1)).quantize(CENT)
            launched_early = rng.random() < 0.75
            launch = (self.random_date(cfg.start - days(700), cfg.start) if launched_early
                      else self.random_date(cfg.start, cfg.today - days(30)))
            rows.append((pid, name, sub[0], brand, price, launch, rng.random() >= 0.06))
            self.product.append({
                "sub": sub, "price": price, "launch": launch,
                "weight": rng.lognormvariate(0, 1.0) * (0.35 if price > 20000 else 1.0),
                "quality": rng.uniform(-0.6, 0.5),
            })
        self.tables["products"] = rows

    def make_vendor_products(self):
        rng = self.rng
        parent_ids = [row[0] for row in self.tables["categories"] if row[2] is None]
        by_parent = {
            parent: [v for v, info in enumerate(self.vendor, start=1) if index in info["parents"]]
            for index, parent in enumerate(parent_ids)
        }
        rows = []
        self.suppliers: list[Picker] = []
        self.supplied_by: dict[int, list[int]] = {v: [] for v in range(1, len(self.vendor) + 1)}
        self.cost: dict[tuple[int, int], Decimal] = {}
        for pid, product in enumerate(self.product, start=1):
            candidates = by_parent[product["sub"][1]]
            chosen = sorted(rng.sample(candidates, min(len(candidates), rng.choice([1, 2, 3, 4]))))
            self.suppliers.append(Picker(chosen, [self.vendor[v - 1]["weight"] for v in chosen]))
            for vid in chosen:
                cost = (product["price"] * Decimal(str(round(rng.uniform(0.5, 0.72), 3)))).quantize(CENT, ROUND_HALF_UP)
                self.cost[vid, pid] = cost
                self.supplied_by[vid].append(pid)
                rows.append((vid, pid, cost, rng.randint(2, 21)))
        self.tables["vendor_products"] = rows

    def make_warehouses_and_inventory(self):
        rng, today = self.rng, self.cfg.today
        state_of = {c[0]: c[1] for c in cat.CITIES}
        self.tables["warehouses"] = [
            (wid, name, city, state_of[city], capacity)
            for wid, (name, city, capacity, _) in enumerate(cat.WAREHOUSES, start=1)
        ]
        self.warehouse_picker = Picker(range(1, len(cat.WAREHOUSES) + 1), [w[3] for w in cat.WAREHOUSES])
        rows = []
        for wid in range(1, len(cat.WAREHOUSES) + 1):
            for pid in range(1, len(self.product) + 1):
                if rng.random() < 0.4:
                    continue
                on_hand = 0 if rng.random() < 0.06 else int(rng.lognormvariate(3.2, 0.8))
                restocked = None if rng.random() < 0.05 else today - days(rng.randint(1, 200))
                rows.append((wid, pid, on_hand, rng.choice([5, 10, 15, 20]), restocked))
        self.tables["inventory"] = rows

    # --- customer orders ------------------------------------------------------------------

    def order_dates(self) -> list[date]:
        """Sorted order dates with yearly growth and festive peaks."""
        cfg, months, weights = self.cfg, [], []
        year, month = cfg.start.year, cfg.start.month
        while date(year, month, 1) <= cfg.today:
            weights.append(MONTH_WEIGHT[month] * (1 + 0.025 * len(months)))
            months.append((year, month))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        picker = Picker(months, weights)
        dates = []
        while len(dates) < cfg.orders:
            y, m = picker.pick(self.rng)
            day = date(y, m, self.rng.randint(1, monthrange(y, m)[1]))
            if cfg.start <= day <= cfg.today:
                dates.append(day)
        return sorted(dates)

    def pick_customer(self, customers: Picker, day: date) -> int:
        """A customer index who had signed up by `day` and, if possible, was still active."""
        eligible = bisect(self.signups, day)
        for _ in range(8):
            index = customers.pick(self.rng, eligible)
            if day <= self.last_active[index]:
                break
        return index

    def make_orders(self):
        rng = self.rng
        customers = Picker(range(len(self.signups)), self.customer_weight)
        products = Picker(range(len(self.product)), [p["weight"] for p in self.product])
        for table in ("orders", "order_items", "payments", "shipments", "returns", "reviews"):
            self.tables[table] = []
        for order_id, day in enumerate(self.order_dates(), start=1):
            customer = self.pick_customer(customers, day)
            cancelled = rng.random() < 0.07
            shipping = rng.choice(self.shipping[customer])
            festive = day.month in (10, 11)
            coupon = rng.choice(cat.COUPONS) if rng.random() < (0.35 if festive else 0.15) else None
            lines = self.make_items(order_id, customer, day, products, festive, coupon is not None)
            shipped, delivered = (None, None) if cancelled else self.make_shipment(order_id, day)
            status = ("cancelled" if cancelled else "delivered" if delivered else "shipped" if shipped else "placed")
            self.tables["orders"].append(
                (order_id, customer + 1, day, status, self.billing[customer], shipping, coupon))
            self.make_payments(order_id, day, sum(line["net"] for line in lines), cancelled, delivered)
            if delivered:
                for line in lines:
                    self.make_return(line, delivered)
                    self.make_review(line, delivered)

    def make_items(self, order_id, customer, day, products, festive, has_coupon) -> list[dict]:
        rng = self.rng
        business = self.tables["customers"][customer][5] == "business"
        taste, chosen = self.price_taste[customer], []
        target = rng.choices([1, 2, 3, 4, 5], [38, 28, 18, 10, 6])[0]
        for _ in range(target * 6):
            if len(chosen) == target:
                break
            index = products.pick(rng)
            info = self.product[index]
            if index in chosen or info["launch"] > day:
                continue
            # Customers with a high price taste skip cheap items, and the other way round.
            if (taste > 1 and info["price"] < 1500 or taste < 1 and info["price"] > 1500) and rng.random() < 0.7:
                continue
            chosen.append(index)
        if not chosen:  # very unlikely: fall back to the first launched product
            chosen = [next(i for i, p in enumerate(self.product) if p["launch"] <= day)]

        lines = []
        for index in chosen:
            info = self.product[index]
            vendor_id = self.suppliers[index].pick(rng)
            vendor = self.vendor[vendor_id - 1]
            quantity = rng.choices([1, 2, 3, 4], [70, 18, 8, 4])[0] * (rng.randint(2, 6) if business else 1)
            unit_price = Decimal(max(1, round(float(info["price"]) * vendor["price_factor"]))).quantize(CENT)
            chance = 0.35 + (0.25 if festive else 0) + (0.4 if has_coupon else 0)
            percent = 0
            if rng.random() < chance:
                percent = clamp(round(vendor["discount"] * 100 * rng.uniform(0.6, 1.4)), 2, 60)
            gross = unit_price * quantity
            discount = (gross * percent / 100).quantize(CENT, ROUND_HALF_UP)
            item_id = len(self.tables["order_items"]) + 1
            self.tables["order_items"].append(
                (item_id, order_id, index + 1, vendor_id, quantity, unit_price, discount))
            lines.append({"id": item_id, "quantity": quantity, "net": gross - discount, "vendor": vendor, "product": info})
        return lines

    def make_shipment(self, order_id, day) -> tuple[date | None, date | None]:
        rng, today = self.rng, self.cfg.today
        shipped = day + days(rng.choices([0, 1, 2, 3, 5, 8], [10, 35, 25, 15, 10, 5])[0])
        if shipped > today:
            return None, None
        delivered = shipped + days(rng.choices([1, 2, 3, 4, 5, 7, 10, 15], [8, 17, 22, 20, 14, 10, 6, 3])[0])
        lost = rng.random() < 0.004
        if lost or delivered > today:
            delivered = None
        rows = self.tables["shipments"]
        rows.append((
            len(rows) + 1, order_id, self.warehouse_picker.pick(rng), rng.choice(cat.CARRIERS),
            "lost" if lost else "delivered" if delivered else "in_transit",
            shipped, day + days(rng.choice([4, 5, 6, 7])), delivered,
        ))
        return shipped, delivered

    def make_payments(self, order_id, day, amount, cancelled, delivered):
        rng, rows = self.rng, self.tables["payments"]
        method = rng.choices(["upi", "card", "netbanking", "wallet", "cod"], [45, 20, 8, 7, 20])[0]

        def add(when, status):
            rows.append((len(rows) + 1, order_id, when, method, status, amount))

        if method == "cod":
            if delivered:
                add(delivered, "success")
            elif not cancelled:
                add(None, "pending")
            return
        if cancelled and rng.random() < 0.4:  # cancelled because the payment never went through
            for _ in range(rng.choice([1, 1, 2])):
                add(day, "failed")
            return
        if rng.random() < 0.08:
            add(day, "failed")
        add(day, "refunded" if cancelled else "success")

    def make_return(self, line, delivered):
        rng, today = self.rng, self.cfg.today
        rate = clamp(line["vendor"]["return_rate"] + line["product"]["sub"][5], 0.005, 0.4)
        if rng.random() >= rate:
            return
        when = delivered + days(rng.randint(1, 20))
        if when > today:
            return
        ordered = line["quantity"]
        quantity = rng.randint(1, ordered - 1) if ordered > 1 and rng.random() < 0.6 else ordered
        if (today - when).days <= 10 and rng.random() < 0.6:
            status, refund = "requested", None
        elif rng.random() < 0.1:
            status, refund = "rejected", None
        else:
            status, refund = "refunded", (line["net"] * quantity / ordered).quantize(CENT, ROUND_HALF_UP)
        rows = self.tables["returns"]
        rows.append((len(rows) + 1, line["id"], when, quantity, rng.choice(cat.RETURN_REASONS), status, refund))

    def make_review(self, line, delivered):
        rng = self.rng
        if rng.random() >= 0.3:
            return
        when = delivered + days(rng.randint(1, 30))
        if when > self.cfg.today:
            return
        rating = clamp(round(rng.gauss(line["vendor"]["quality"] + line["product"]["quality"], 0.9)), 1, 5)
        rows = self.tables["reviews"]
        text = None if rng.random() < 0.3 else rng.choice(cat.REVIEW_TEXTS[rating])
        if len(rows) % 3000 == 1500:
            text = cat.INJECTION_REVIEWS[len(rows) // 3000 % len(cat.INJECTION_REVIEWS)]
        rows.append((len(rows) + 1, line["id"], rating, text, when))

    # --- purchase orders ------------------------------------------------------------------

    def make_purchase_orders(self):
        rng, cfg = self.rng, self.cfg
        # Purchase volume is independent of sales volume, so "top vendor" depends on which order is meant.
        vendor_ids = [v for v, products in self.supplied_by.items() if products]
        vendors = Picker(vendor_ids, [rng.lognormvariate(0, 0.6) for _ in vendor_ids])
        orders, items = [], []
        for po_id, day in enumerate(sorted(self.random_date(cfg.start, cfg.today) for _ in range(cfg.purchase_orders)), 1):
            vendor_id = vendors.pick(rng)
            expected = day + days(rng.randint(4, 21))
            received = expected + days(rng.choices([-2, -1, 0, 1, 3, 7, 14], [8, 15, 35, 17, 12, 8, 5])[0])
            if rng.random() < 0.04:
                status, received = "cancelled", None
            elif received > cfg.today:
                status, received = "sent", None
            else:
                status = "received"
            orders.append((po_id, vendor_id, self.warehouse_picker.pick(rng), day, expected, received, status))
            supplied = self.supplied_by[vendor_id]
            for pid in sorted(rng.sample(supplied, min(len(supplied), rng.randint(1, 5)))):
                cost = (self.cost[vendor_id, pid] * Decimal(str(round(rng.uniform(0.95, 1.05), 3)))).quantize(CENT, ROUND_HALF_UP)
                items.append((len(items) + 1, po_id, pid, rng.choice([10, 20, 25, 50, 100]), cost))
        self.tables["purchase_orders"] = orders
        self.tables["purchase_order_items"] = items


def generate(config: DataConfig) -> dict[str, list[tuple]]:
    return Generator(config).run()
