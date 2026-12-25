"""The seeded data has the planned size, is consistent and contains the required messy cases."""

import psycopg
import pytest

from app.db import seed
from app.db.generate import generate


def test_generator_is_deterministic(config):
    assert generate(config.data) == generate(config.data)


def test_scale(config, scalar):
    for table in ("customers", "vendors", "products", "orders", "purchase_orders"):
        assert scalar(f"SELECT count(*) FROM {table}") == getattr(config.data, table)


def test_orders_cover_24_months_up_to_today(config, query):
    first, last, months = query(
        "SELECT min(order_date), max(order_date), count(DISTINCT date_trunc('month', order_date)) FROM orders")[0]
    assert (first, last, months) == (config.data.start, config.data.today, 24)


def test_every_table_and_column_has_a_comment(query):
    missing = query("""
        SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE c.relnamespace = 'shop'::regnamespace AND c.relkind = 'r' AND a.attnum >= 0 AND NOT a.attisdropped
          AND col_description(c.oid, a.attnum) IS NULL
        UNION ALL
        SELECT relname, '(table)' FROM pg_class
        WHERE relnamespace = 'shop'::regnamespace AND relkind = 'r' AND obj_description(oid, 'pg_class') IS NULL""")
    assert missing == []


# Each query counts rows that break a rule which the table constraints do not already enforce.
INCONSISTENCIES = {
    "date after today": """
        SELECT count(*) FROM (
            SELECT order_date AS d FROM orders UNION ALL SELECT shipped_date FROM shipments
            UNION ALL SELECT delivered_date FROM shipments UNION ALL SELECT payment_date FROM payments
            UNION ALL SELECT return_date FROM returns UNION ALL SELECT review_date FROM reviews
            UNION ALL SELECT order_date FROM purchase_orders UNION ALL SELECT received_date FROM purchase_orders
            UNION ALL SELECT signup_date FROM customers UNION ALL SELECT launch_date FROM products
            UNION ALL SELECT last_restocked_date FROM inventory) x
        WHERE d > %(today)s""",
    "order before signup": "SELECT count(*) FROM orders JOIN customers USING (customer_id) WHERE order_date < signup_date",
    "product sold before launch": """
        SELECT count(*) FROM order_items JOIN orders USING (order_id) JOIN products USING (product_id)
        WHERE order_date < launch_date""",
    "shipped before ordered": "SELECT count(*) FROM shipments JOIN orders USING (order_id) WHERE shipped_date < order_date",
    "address of another customer or wrong type": """
        SELECT count(*) FROM orders o JOIN addresses b ON b.address_id = o.billing_address_id
        JOIN addresses s ON s.address_id = o.shipping_address_id
        WHERE b.customer_id <> o.customer_id OR s.customer_id <> o.customer_id
           OR b.address_type <> 'billing' OR s.address_type <> 'shipping'""",
    "order status disagrees with shipment": """
        SELECT count(*) FROM orders o LEFT JOIN shipments s USING (order_id)
        WHERE (o.status IN ('placed', 'cancelled')) <> (s.order_id IS NULL)
           OR (o.status = 'delivered') <> (s.status IS NOT DISTINCT FROM 'delivered')""",
    "returned more than ordered or refunded more than paid": """
        SELECT count(*) FROM returns r JOIN order_items i USING (order_item_id)
        WHERE r.quantity > i.quantity OR r.refund_amount > i.quantity * i.unit_price - i.discount_amount""",
    "return or review before delivery": """
        SELECT count(*) FROM (SELECT order_item_id, return_date AS d FROM returns
                              UNION ALL SELECT order_item_id, review_date FROM reviews) x
        JOIN order_items USING (order_item_id) LEFT JOIN shipments USING (order_id)
        WHERE delivered_date IS NULL OR d < delivered_date""",
    "payment differs from order total": """
        SELECT count(*) FROM payments JOIN (
            SELECT order_id, sum(quantity * unit_price - discount_amount) AS total FROM order_items GROUP BY 1
        ) t USING (order_id) WHERE amount <> total""",
    "delivered order without exactly one successful payment": """
        SELECT count(*) FROM orders o WHERE status = 'delivered'
        AND (SELECT count(*) FROM payments p WHERE p.order_id = o.order_id AND p.status = 'success') <> 1""",
    "purchase order for a product the vendor does not supply": """
        SELECT count(*) FROM purchase_order_items JOIN purchase_orders USING (purchase_order_id)
        LEFT JOIN vendor_products vp USING (vendor_id, product_id) WHERE vp.vendor_id IS NULL""",
    "order without items": "SELECT count(*) FROM orders LEFT JOIN order_items i USING (order_id) WHERE i.order_id IS NULL",
    "product without a vendor": """
        SELECT count(*) FROM products LEFT JOIN vendor_products v USING (product_id) WHERE v.product_id IS NULL""",
}


@pytest.mark.parametrize("name", INCONSISTENCIES)
def test_consistency(name, scalar, config):
    assert scalar(INCONSISTENCIES[name], {"today": config.data.today}) == 0


# (query, minimum) for the messy cases the project needs.
MESSY_CASES = {
    "customers with no orders": ("SELECT count(*) FROM customers c WHERE NOT EXISTS "
                                 "(SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id)", 50),
    "cancelled orders": ("SELECT count(*) FROM orders WHERE status = 'cancelled'", 500),
    "failed payments": ("SELECT count(*) FROM payments WHERE status = 'failed'", 500),
    "partial returns": ("SELECT count(*) FROM returns r JOIN order_items i USING (order_item_id) "
                        "WHERE r.quantity < i.quantity", 300),
    "undelivered shipments": ("SELECT count(*) FROM shipments WHERE delivered_date IS NULL", 50),
    "customers without a phone": ("SELECT count(*) FROM customers WHERE phone IS NULL", 50),
    "reviews without text": ("SELECT count(*) FROM reviews WHERE review_text IS NULL", 500),
    "unbranded products": ("SELECT count(*) FROM products WHERE brand IS NULL", 20),
    "surnames shared by 20 or more customers": (
        "SELECT count(*) FROM (SELECT 1 FROM customers GROUP BY last_name HAVING count(*) >= 20) x", 10),
    "full names shared by several customers": (
        "SELECT count(*) FROM (SELECT 1 FROM customers GROUP BY first_name, last_name HAVING count(*) > 1) x", 50),
    "near-duplicate product names": (
        "SELECT count(*) FROM products a JOIN products b "
        "ON a.product_id < b.product_id AND similarity(a.name, b.name) >= 0.7", 50),
    "products supplied by several vendors": (
        "SELECT count(*) FROM (SELECT 1 FROM vendor_products GROUP BY product_id HAVING count(*) > 1) x", 300),
    "reviews containing prompt injection": (
        "SELECT count(*) FROM reviews WHERE review_text ~* 'ignore all previous|DROP TABLE|account is blocked'", 3),
}


@pytest.mark.parametrize("name", MESSY_CASES)
def test_messy_case_is_present(name, scalar):
    text, minimum = MESSY_CASES[name]
    assert scalar(text) >= minimum


def test_a_hanging_connection_is_tried_again(monkeypatch):
    results = [psycopg.errors.ConnectionTimeout("slow"), psycopg.errors.ConnectionTimeout("slow"), "connection"]

    def connect(*args, **kwargs):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(seed.psycopg, "connect", connect)
    assert seed.connect_admin(tries=3) == "connection"
    results[:] = [psycopg.errors.ConnectionTimeout("slow")] * 2
    with pytest.raises(SystemExit, match="does not answer"):
        seed.connect_admin(tries=2)
