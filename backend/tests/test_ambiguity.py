"""Different readings of an ambiguous question must usually give different answers.

Otherwise the clarification engine would have nothing to clarify.
"""

import itertools

import pytest

# Net revenue of a line, before and after refunds. Cancelled orders are left out everywhere.
LINES = """(
    SELECT i.*, o.customer_id, o.order_date, o.billing_address_id, o.shipping_address_id,
           i.quantity * i.unit_price AS gross,
           i.quantity * i.unit_price - i.discount_amount AS net,
           i.quantity * i.unit_price - i.discount_amount - coalesce(r.refund_amount, 0) AS net_of_returns
    FROM order_items i JOIN orders o USING (order_id) LEFT JOIN returns r USING (order_item_id)
    WHERE o.status <> 'cancelled') l"""
LAST_MONTH = "BETWEEN DATE '2026-05-01' AND DATE '2026-05-31'"
REVENUE = ("gross", "net", "net_of_returns")


def top5(source, key, metric, where="true"):
    return f"SELECT {key} FROM {source} WHERE {where} GROUP BY {key} ORDER BY {metric} DESC, {key} LIMIT 5"


# Each case lists the readings of one question. Every pair of readings must give a different result.
CASES = {
    "orders last month: customer orders or purchase orders": [
        f"SELECT count(*) FROM orders WHERE order_date {LAST_MONTH}",
        f"SELECT count(*) FROM purchase_orders WHERE order_date {LAST_MONTH}",
    ],
    "orders last month: ordered, shipped or delivered": [
        f"SELECT count(*) FROM orders WHERE order_date {LAST_MONTH}",
        f"SELECT count(*) FROM shipments WHERE shipped_date {LAST_MONTH}",
        f"SELECT count(*) FROM shipments WHERE delivered_date {LAST_MONTH}",
    ],
    "last month: calendar month or last 30 days": [
        f"SELECT count(*) FROM orders WHERE order_date {LAST_MONTH}",
        "SELECT count(*) FROM orders WHERE order_date > %(today)s::date - 30",
    ],
    "this year: calendar year or Indian financial year": [
        "SELECT count(*) FROM orders WHERE order_date >= '2026-01-01'",
        "SELECT count(*) FROM orders WHERE order_date >= '2026-04-01'",
    ],
    "total revenue": [f"SELECT sum({metric}) FROM {LINES}" for metric in REVENUE],
    "top vendors by revenue": [top5(LINES, "vendor_id", f"sum({metric})") for metric in REVENUE],
    "top vendors: sales, units, rating or purchase value": [
        top5(LINES, "vendor_id", "sum(net)"),
        top5(LINES, "vendor_id", "sum(quantity)"),
        top5("order_items JOIN reviews USING (order_item_id)", "vendor_id", "avg(rating)"),
        top5("purchase_orders JOIN purchase_order_items USING (purchase_order_id)", "vendor_id",
             "sum(quantity * unit_cost)"),
    ],
    "top customers: spend or number of orders": [
        top5(LINES, "customer_id", "sum(net)"),
        top5(LINES, "customer_id", "count(DISTINCT order_id)"),
    ],
    "best products: revenue, units or rating": [
        top5(LINES, "product_id", "sum(net)"),
        top5(LINES, "product_id", "sum(quantity)"),
        top5("order_items JOIN reviews USING (order_item_id)", "product_id", "avg(rating)"),
    ],
    "active customers: account status or a recent order": [
        "SELECT count(*) FROM customers WHERE account_status = 'active'",
        "SELECT count(DISTINCT customer_id) FROM orders WHERE order_date > %(today)s::date - 90",
        "SELECT count(DISTINCT customer_id) FROM orders WHERE order_date > %(today)s::date - 365",
    ],
    "customers in Mumbai: billing or shipping city": [
        f"SELECT count(DISTINCT customer_id) FROM addresses WHERE city = 'Mumbai' AND address_type = '{kind}'"
        for kind in ("billing", "shipping")
    ],
    "sales in Mumbai: billing, shipping, vendor or warehouse city": [
        f"SELECT sum(net) FROM {LINES} JOIN addresses a ON a.address_id = l.billing_address_id WHERE a.city = 'Mumbai'",
        f"SELECT sum(net) FROM {LINES} JOIN addresses a ON a.address_id = l.shipping_address_id WHERE a.city = 'Mumbai'",
        f"SELECT sum(net) FROM {LINES} JOIN vendors v USING (vendor_id) WHERE v.city = 'Mumbai'",
        f"SELECT sum(net) FROM {LINES} JOIN shipments USING (order_id) JOIN warehouses w USING (warehouse_id) "
        "WHERE w.city = 'Mumbai'",
    ],
}


@pytest.mark.parametrize("name", CASES)
def test_readings_give_different_answers(name, query, config):
    results = [query(text, {"today": config.data.today}) for text in CASES[name]]
    for a, b in itertools.combinations(results, 2):
        assert a != b
    assert all(r and r[0][0] for r in results), "a reading returned nothing, so it proves nothing"


def test_date_columns_disagree_in_most_months(query):
    rows = query("""
        SELECT m, (SELECT count(*) FROM orders WHERE date_trunc('month', order_date) = m),
                  (SELECT count(*) FROM shipments WHERE date_trunc('month', shipped_date) = m),
                  (SELECT count(*) FROM shipments WHERE date_trunc('month', delivered_date) = m)
        FROM generate_series(timestamp '2024-07-01', '2026-06-01', '1 month') m""")
    distinct = [len(set(counts)) == 3 for _, *counts in rows]
    assert len(rows) == 24 and sum(distinct) >= 21


def test_revenue_definitions_disagree_every_month(query):
    rows = query(f"SELECT sum(gross), sum(net), sum(net_of_returns) FROM {LINES} GROUP BY date_trunc('month', order_date)")
    # At least 2% apart, so a rounding tolerance never hides the difference.
    assert len(rows) == 24 and all(g > n * 102 / 100 and n > r * 102 / 100 for g, n, r in rows)


def test_top_vendors_usually_depend_on_the_revenue_definition(query):
    """The overall top 5 could differ by luck, so check every month: each pair must differ in most of them."""
    rankings = [
        dict(query(f"""
            SELECT m, array_agg(vendor_id ORDER BY total DESC, vendor_id) FROM (
                SELECT date_trunc('month', order_date) AS m, vendor_id, sum({metric}) AS total,
                       row_number() OVER (PARTITION BY date_trunc('month', order_date)
                                          ORDER BY sum({metric}) DESC, vendor_id) AS place
                FROM {LINES} GROUP BY 1, 2) x
            WHERE place <= 5 GROUP BY m"""))
        for metric in REVENUE
    ]
    for a, b in itertools.combinations(rankings, 2):
        assert len(a) == 24 and sum(a[month] != b[month] for month in a) >= 14


def test_order_dates_shift_revenue_between_months(query):
    """Monthly revenue by order date and by delivery date differs materially in most months."""
    rows = query(f"""
        SELECT a.v, b.v FROM
            (SELECT date_trunc('month', order_date) m, sum(net) v FROM {LINES} GROUP BY 1) a JOIN
            (SELECT date_trunc('month', delivered_date) m, sum(net) v FROM {LINES} JOIN shipments USING (order_id)
             WHERE delivered_date IS NOT NULL GROUP BY 1) b USING (m)""")
    assert sum(abs(a - b) > a / 100 for a, b in rows) >= 18


def test_names_match_several_columns(scalar):
    """The same word can be a customer surname and part of a vendor name, or a city and a product name."""
    assert scalar("SELECT count(DISTINCT v.vendor_id) FROM vendors v JOIN customers c "
                  "ON split_part(v.name, ' ', 1) = c.last_name") >= 10
    assert scalar("SELECT count(*) FROM products WHERE name LIKE '%Jaipur%'") >= 3
    assert scalar("SELECT count(*) FROM addresses WHERE city = 'Jaipur'") >= 3
