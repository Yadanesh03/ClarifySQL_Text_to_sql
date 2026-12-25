-- Business schema. The comments are sent to the LLM as schema context: keep them short and factual.

CREATE TABLE categories (
    category_id        integer PRIMARY KEY,
    name               text NOT NULL UNIQUE,
    parent_category_id integer REFERENCES categories
);
COMMENT ON TABLE categories IS 'Product categories in two levels: top-level categories and their subcategories.';
COMMENT ON COLUMN categories.category_id IS 'Category ID.';
COMMENT ON COLUMN categories.name IS 'Category name.';
COMMENT ON COLUMN categories.parent_category_id IS 'Parent category; NULL for a top-level category.';

CREATE TABLE customers (
    customer_id    integer PRIMARY KEY,
    first_name     text NOT NULL,
    last_name      text NOT NULL,
    email          text NOT NULL UNIQUE,
    phone          text,
    customer_type  text NOT NULL CHECK (customer_type IN ('individual', 'business')),
    account_status text NOT NULL CHECK (account_status IN ('active', 'inactive', 'blocked')),
    signup_date    date NOT NULL
);
COMMENT ON TABLE customers IS 'People and businesses with a marketplace account. Some have never ordered.';
COMMENT ON COLUMN customers.customer_id IS 'Customer ID.';
COMMENT ON COLUMN customers.first_name IS 'First name. Names are not unique.';
COMMENT ON COLUMN customers.last_name IS 'Surname. Shared by many customers.';
COMMENT ON COLUMN customers.email IS 'Email address.';
COMMENT ON COLUMN customers.phone IS 'Mobile number; NULL if not given.';
COMMENT ON COLUMN customers.customer_type IS 'individual or business.';
COMMENT ON COLUMN customers.account_status IS 'Account setting: active, inactive or blocked. Not derived from orders.';
COMMENT ON COLUMN customers.signup_date IS 'Date the account was created.';

CREATE TABLE addresses (
    address_id   integer PRIMARY KEY,
    customer_id  integer NOT NULL REFERENCES customers,
    address_type text NOT NULL CHECK (address_type IN ('billing', 'shipping')),
    is_default   boolean NOT NULL,
    line1        text NOT NULL,
    city         text NOT NULL,
    state        text NOT NULL,
    pincode      text NOT NULL
);
CREATE INDEX ON addresses (customer_id);
CREATE UNIQUE INDEX one_default_address ON addresses (customer_id, address_type) WHERE is_default;
COMMENT ON TABLE addresses IS 'Customer addresses. Each customer has one billing address and one or more shipping addresses, often in different cities.';
COMMENT ON COLUMN addresses.address_id IS 'Address ID.';
COMMENT ON COLUMN addresses.customer_id IS 'Customer who owns the address.';
COMMENT ON COLUMN addresses.address_type IS 'billing or shipping.';
COMMENT ON COLUMN addresses.is_default IS 'True for the default address of this type; exactly one per customer and type.';
COMMENT ON COLUMN addresses.line1 IS 'Street address.';
COMMENT ON COLUMN addresses.city IS 'City.';
COMMENT ON COLUMN addresses.state IS 'Indian state or union territory.';
COMMENT ON COLUMN addresses.pincode IS 'Six-digit postal code.';

CREATE TABLE vendors (
    vendor_id      integer PRIMARY KEY,
    name           text NOT NULL UNIQUE,
    contact_email  text,
    city           text NOT NULL,
    state          text NOT NULL,
    status         text NOT NULL CHECK (status IN ('active', 'inactive')),
    onboarded_date date NOT NULL
);
COMMENT ON TABLE vendors IS 'Sellers that supply products to the marketplace.';
COMMENT ON COLUMN vendors.vendor_id IS 'Vendor ID.';
COMMENT ON COLUMN vendors.name IS 'Vendor business name.';
COMMENT ON COLUMN vendors.contact_email IS 'Contact email; NULL if unknown.';
COMMENT ON COLUMN vendors.city IS 'City where the vendor is based.';
COMMENT ON COLUMN vendors.state IS 'State where the vendor is based.';
COMMENT ON COLUMN vendors.status IS 'Vendor account setting: active or inactive.';
COMMENT ON COLUMN vendors.onboarded_date IS 'Date the vendor joined the marketplace.';

CREATE TABLE products (
    product_id  integer PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    category_id integer NOT NULL REFERENCES categories,
    brand       text,
    list_price  numeric(12,2) NOT NULL CHECK (list_price > 0),
    launch_date date NOT NULL,
    is_active   boolean NOT NULL
);
CREATE INDEX ON products (category_id);
COMMENT ON TABLE products IS 'Product catalogue. Some products have nearly identical names.';
COMMENT ON COLUMN products.product_id IS 'Product ID.';
COMMENT ON COLUMN products.name IS 'Product name.';
COMMENT ON COLUMN products.category_id IS 'Subcategory of the product; join to its parent for the top-level category.';
COMMENT ON COLUMN products.brand IS 'Brand; NULL if unbranded.';
COMMENT ON COLUMN products.list_price IS 'Current catalogue price in INR. The price actually charged is order_items.unit_price.';
COMMENT ON COLUMN products.launch_date IS 'Date the product was first listed.';
COMMENT ON COLUMN products.is_active IS 'False if the product is no longer listed.';

CREATE TABLE vendor_products (
    vendor_id      integer NOT NULL REFERENCES vendors,
    product_id     integer NOT NULL REFERENCES products,
    cost_price     numeric(12,2) NOT NULL CHECK (cost_price > 0),
    lead_time_days integer NOT NULL CHECK (lead_time_days > 0),
    PRIMARY KEY (vendor_id, product_id)
);
CREATE INDEX ON vendor_products (product_id);
COMMENT ON TABLE vendor_products IS 'Which vendor supplies which product. Several vendors can supply the same product.';
COMMENT ON COLUMN vendor_products.vendor_id IS 'Vendor.';
COMMENT ON COLUMN vendor_products.product_id IS 'Product.';
COMMENT ON COLUMN vendor_products.cost_price IS 'Current price per unit in INR that the marketplace pays this vendor.';
COMMENT ON COLUMN vendor_products.lead_time_days IS 'Days the vendor says it needs to deliver stock.';

CREATE TABLE warehouses (
    warehouse_id   integer PRIMARY KEY,
    name           text NOT NULL UNIQUE,
    city           text NOT NULL,
    state          text NOT NULL,
    capacity_units integer NOT NULL CHECK (capacity_units > 0)
);
COMMENT ON TABLE warehouses IS 'Marketplace warehouses that store stock and dispatch orders.';
COMMENT ON COLUMN warehouses.warehouse_id IS 'Warehouse ID.';
COMMENT ON COLUMN warehouses.name IS 'Warehouse name.';
COMMENT ON COLUMN warehouses.city IS 'City where the warehouse is located.';
COMMENT ON COLUMN warehouses.state IS 'State where the warehouse is located.';
COMMENT ON COLUMN warehouses.capacity_units IS 'Maximum number of units it can hold.';

CREATE TABLE inventory (
    warehouse_id        integer NOT NULL REFERENCES warehouses,
    product_id          integer NOT NULL REFERENCES products,
    quantity_on_hand    integer NOT NULL CHECK (quantity_on_hand >= 0),
    reorder_level       integer NOT NULL CHECK (reorder_level >= 0),
    last_restocked_date date,
    PRIMARY KEY (warehouse_id, product_id)
);
CREATE INDEX ON inventory (product_id);
COMMENT ON TABLE inventory IS 'Current stock of each product in each warehouse. No stock history is kept.';
COMMENT ON COLUMN inventory.warehouse_id IS 'Warehouse.';
COMMENT ON COLUMN inventory.product_id IS 'Product.';
COMMENT ON COLUMN inventory.quantity_on_hand IS 'Units in stock today.';
COMMENT ON COLUMN inventory.reorder_level IS 'Stock level at or below which the product should be reordered.';
COMMENT ON COLUMN inventory.last_restocked_date IS 'Date of the last restock; NULL if unknown.';

CREATE TABLE orders (
    order_id            integer PRIMARY KEY,
    customer_id         integer NOT NULL REFERENCES customers,
    order_date          date NOT NULL,
    status              text NOT NULL CHECK (status IN ('placed', 'shipped', 'delivered', 'cancelled')),
    billing_address_id  integer NOT NULL REFERENCES addresses,
    shipping_address_id integer NOT NULL REFERENCES addresses,
    coupon_code         text
);
CREATE INDEX ON orders (customer_id);
CREATE INDEX ON orders (order_date);
COMMENT ON TABLE orders IS 'Orders placed by customers. Purchases from vendors are in purchase_orders.';
COMMENT ON COLUMN orders.order_id IS 'Customer order ID.';
COMMENT ON COLUMN orders.customer_id IS 'Customer who placed the order.';
COMMENT ON COLUMN orders.order_date IS 'Date the customer placed the order.';
COMMENT ON COLUMN orders.status IS 'placed (not dispatched yet), shipped (on the way), delivered or cancelled.';
COMMENT ON COLUMN orders.billing_address_id IS 'Billing address used for the order.';
COMMENT ON COLUMN orders.shipping_address_id IS 'Address the order is delivered to.';
COMMENT ON COLUMN orders.coupon_code IS 'Coupon used; NULL if none. Its value is already in order_items.discount_amount.';

CREATE TABLE order_items (
    order_item_id   integer PRIMARY KEY,
    order_id        integer NOT NULL REFERENCES orders,
    product_id      integer NOT NULL REFERENCES products,
    vendor_id       integer NOT NULL REFERENCES vendors,
    quantity        integer NOT NULL CHECK (quantity > 0),
    unit_price      numeric(12,2) NOT NULL CHECK (unit_price > 0),
    discount_amount numeric(12,2) NOT NULL,
    FOREIGN KEY (vendor_id, product_id) REFERENCES vendor_products,
    CHECK (discount_amount >= 0 AND discount_amount < quantity * unit_price)
);
CREATE INDEX ON order_items (order_id);
CREATE INDEX ON order_items (product_id);
CREATE INDEX ON order_items (vendor_id);
COMMENT ON TABLE order_items IS 'Products in each customer order, one row per product.';
COMMENT ON COLUMN order_items.order_item_id IS 'Order line ID.';
COMMENT ON COLUMN order_items.order_id IS 'Customer order.';
COMMENT ON COLUMN order_items.product_id IS 'Product sold.';
COMMENT ON COLUMN order_items.vendor_id IS 'Vendor that supplied this line. Vendor sales and returns are calculated through it.';
COMMENT ON COLUMN order_items.quantity IS 'Units ordered.';
COMMENT ON COLUMN order_items.unit_price IS 'Price per unit in INR before discount.';
COMMENT ON COLUMN order_items.discount_amount IS 'Total discount in INR for the whole line, not per unit.';

CREATE TABLE payments (
    payment_id   integer PRIMARY KEY,
    order_id     integer NOT NULL REFERENCES orders,
    payment_date date,
    method       text NOT NULL CHECK (method IN ('upi', 'card', 'netbanking', 'wallet', 'cod')),
    status       text NOT NULL CHECK (status IN ('success', 'failed', 'pending', 'refunded')),
    amount       numeric(12,2) NOT NULL CHECK (amount > 0),
    CHECK ((payment_date IS NULL) = (status = 'pending'))
);
CREATE INDEX ON payments (order_id);
COMMENT ON TABLE payments IS 'Payment attempts for customer orders. An order can have failed attempts before a successful one.';
COMMENT ON COLUMN payments.payment_id IS 'Payment attempt ID.';
COMMENT ON COLUMN payments.order_id IS 'Customer order.';
COMMENT ON COLUMN payments.payment_date IS 'Date of the attempt; NULL while pending.';
COMMENT ON COLUMN payments.method IS 'upi, card, netbanking, wallet or cod (cash on delivery).';
COMMENT ON COLUMN payments.status IS 'success, failed, pending (cash on delivery not collected yet) or refunded (paid, then refunded because the order was cancelled).';
COMMENT ON COLUMN payments.amount IS 'Amount in INR: the order total after discounts.';

CREATE TABLE shipments (
    shipment_id            integer PRIMARY KEY,
    order_id               integer NOT NULL UNIQUE REFERENCES orders,
    warehouse_id           integer NOT NULL REFERENCES warehouses,
    carrier                text NOT NULL,
    status                 text NOT NULL CHECK (status IN ('in_transit', 'delivered', 'lost')),
    shipped_date           date NOT NULL,
    expected_delivery_date date NOT NULL,
    delivered_date         date,
    CHECK (delivered_date >= shipped_date),
    CHECK ((delivered_date IS NOT NULL) = (status = 'delivered'))
);
CREATE INDEX ON shipments (warehouse_id);
COMMENT ON TABLE shipments IS 'Dispatch and delivery of customer orders. One row per dispatched order; none for orders not dispatched or cancelled.';
COMMENT ON COLUMN shipments.shipment_id IS 'Shipment ID.';
COMMENT ON COLUMN shipments.order_id IS 'Customer order.';
COMMENT ON COLUMN shipments.warehouse_id IS 'Warehouse that dispatched the order.';
COMMENT ON COLUMN shipments.carrier IS 'Delivery company.';
COMMENT ON COLUMN shipments.status IS 'in_transit, delivered or lost.';
COMMENT ON COLUMN shipments.shipped_date IS 'Date the order left the warehouse.';
COMMENT ON COLUMN shipments.expected_delivery_date IS 'Delivery date promised to the customer.';
COMMENT ON COLUMN shipments.delivered_date IS 'Date the customer received the order; NULL if not delivered.';

CREATE TABLE returns (
    return_id     integer PRIMARY KEY,
    order_item_id integer NOT NULL UNIQUE REFERENCES order_items,
    return_date   date NOT NULL,
    quantity      integer NOT NULL CHECK (quantity > 0),
    reason        text,
    status        text NOT NULL CHECK (status IN ('requested', 'refunded', 'rejected')),
    refund_amount numeric(12,2),
    CHECK ((refund_amount IS NOT NULL) = (status = 'refunded'))
);
COMMENT ON TABLE returns IS 'Returns of order lines by customers, at most one per order line. Can cover only part of the quantity.';
COMMENT ON COLUMN returns.return_id IS 'Return ID.';
COMMENT ON COLUMN returns.order_item_id IS 'Order line being returned.';
COMMENT ON COLUMN returns.return_date IS 'Date the customer requested the return.';
COMMENT ON COLUMN returns.quantity IS 'Units returned; can be less than the quantity ordered.';
COMMENT ON COLUMN returns.reason IS 'Reason given by the customer; NULL if none.';
COMMENT ON COLUMN returns.status IS 'requested (not decided yet), refunded or rejected.';
COMMENT ON COLUMN returns.refund_amount IS 'INR refunded to the customer; NULL unless refunded.';

CREATE TABLE reviews (
    review_id     integer PRIMARY KEY,
    order_item_id integer NOT NULL UNIQUE REFERENCES order_items,
    rating        integer NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_text   text,
    review_date   date NOT NULL
);
COMMENT ON TABLE reviews IS 'Customer reviews, at most one per delivered order line. The order line gives both the product and the vendor.';
COMMENT ON COLUMN reviews.review_id IS 'Review ID.';
COMMENT ON COLUMN reviews.order_item_id IS 'Order line being reviewed.';
COMMENT ON COLUMN reviews.rating IS 'Rating from 1 (worst) to 5 (best).';
COMMENT ON COLUMN reviews.review_text IS 'Review written by the customer; NULL if only a rating was given.';
COMMENT ON COLUMN reviews.review_date IS 'Date of the review.';

CREATE TABLE purchase_orders (
    purchase_order_id integer PRIMARY KEY,
    vendor_id         integer NOT NULL REFERENCES vendors,
    warehouse_id      integer NOT NULL REFERENCES warehouses,
    order_date        date NOT NULL,
    expected_date     date NOT NULL,
    received_date     date,
    status            text NOT NULL CHECK (status IN ('sent', 'received', 'cancelled')),
    CHECK (received_date >= order_date),
    CHECK ((received_date IS NOT NULL) = (status = 'received'))
);
CREATE INDEX ON purchase_orders (vendor_id);
COMMENT ON TABLE purchase_orders IS 'Orders the marketplace places with vendors to restock warehouses.';
COMMENT ON COLUMN purchase_orders.purchase_order_id IS 'Purchase order ID.';
COMMENT ON COLUMN purchase_orders.vendor_id IS 'Vendor the stock is bought from.';
COMMENT ON COLUMN purchase_orders.warehouse_id IS 'Warehouse receiving the stock.';
COMMENT ON COLUMN purchase_orders.order_date IS 'Date the purchase order was sent to the vendor.';
COMMENT ON COLUMN purchase_orders.expected_date IS 'Date the stock is due.';
COMMENT ON COLUMN purchase_orders.received_date IS 'Date the stock arrived; NULL if not received.';
COMMENT ON COLUMN purchase_orders.status IS 'sent (waiting for stock), received or cancelled.';

CREATE TABLE purchase_order_items (
    purchase_order_item_id integer PRIMARY KEY,
    purchase_order_id      integer NOT NULL REFERENCES purchase_orders,
    product_id             integer NOT NULL REFERENCES products,
    quantity               integer NOT NULL CHECK (quantity > 0),
    unit_cost              numeric(12,2) NOT NULL CHECK (unit_cost > 0),
    UNIQUE (purchase_order_id, product_id)
);
CREATE INDEX ON purchase_order_items (product_id);
COMMENT ON TABLE purchase_order_items IS 'Products in each purchase order, one row per product.';
COMMENT ON COLUMN purchase_order_items.purchase_order_item_id IS 'Purchase order line ID.';
COMMENT ON COLUMN purchase_order_items.purchase_order_id IS 'Purchase order.';
COMMENT ON COLUMN purchase_order_items.product_id IS 'Product bought.';
COMMENT ON COLUMN purchase_order_items.quantity IS 'Units bought.';
COMMENT ON COLUMN purchase_order_items.unit_cost IS 'Price per unit in INR paid to the vendor.';
