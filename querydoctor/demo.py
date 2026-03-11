"""Synthetic e-commerce database with planted slow queries. All data is generated; nothing is real."""

import random
from dataclasses import dataclass

import psycopg
from psycopg import sql

DDL = """
DROP TABLE IF EXISTS order_items, orders, customers, products, audit_log CASCADE;
CREATE TABLE customers (id serial PRIMARY KEY, email text NOT NULL, name text NOT NULL, created_at timestamptz NOT NULL);
CREATE INDEX customers_email_idx ON customers (email);
CREATE TABLE products (id serial PRIMARY KEY, name text NOT NULL, price_cents int NOT NULL);
CREATE TABLE orders (id serial PRIMARY KEY, customer_id int NOT NULL, status text NOT NULL,
  total_cents int NOT NULL, created_at timestamptz NOT NULL);
CREATE TABLE order_items (id serial PRIMARY KEY, order_id int NOT NULL, product_id int NOT NULL, quantity int NOT NULL);
CREATE INDEX order_items_order_id_idx ON order_items (order_id);
CREATE TABLE audit_log (id serial PRIMARY KEY, actor_id int NOT NULL, action text NOT NULL, at timestamptz NOT NULL);
"""

DATA = """
INSERT INTO customers (email, name, created_at)
  SELECT 'user' || g || '@Example.com', 'Customer ' || g, now() - (g % 900) * interval '1 day' FROM generate_series(1, {c}) g;
INSERT INTO products (name, price_cents) SELECT 'Product ' || g, 100 + (g * 37) % 9000 FROM generate_series(1, {p}) g;
INSERT INTO orders (customer_id, status, total_cents, created_at)
  SELECT 1 + (g * 7919) % {c},
         CASE WHEN g % 20 < 14 THEN 'delivered' WHEN g % 20 < 17 THEN 'shipped' WHEN g % 20 < 19 THEN 'pending' ELSE 'cancelled' END,
         500 + (g * 31) % 20000, now() - (g % 365) * interval '1 day' - (g % 86400) * interval '1 second'
  FROM generate_series(1, {o}) g;
INSERT INTO order_items (order_id, product_id, quantity) SELECT 1 + g % {o}, 1 + (g * 13) % {p}, 1 + g % 5 FROM generate_series(1, {i}) g;
INSERT INTO audit_log (actor_id, action, at)
  SELECT 1 + (g * 17) % {c}, (ARRAY['login','view','edit'])[1 + g % 3], now() - (g % 1000) * interval '1 minute' FROM generate_series(1, {a}) g;
ANALYZE;
"""


def sizes(scale: float) -> dict[str, int]:
    n = lambda x: max(int(x * scale), 100)  # noqa: E731
    return {"c": n(20000), "p": n(2000), "o": n(200000), "i": n(600000), "a": n(200000)}


def seed(dsn: str, scale: float = 1.0) -> None:
    """(Re)create the schema and data in the database `dsn` points at."""
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(DDL)  # type: ignore[arg-type]
        c.execute(DATA.format(**sizes(scale)))  # type: ignore[arg-type]


def grant_read_only(dsn: str, role: str = "querydoctor_ro") -> None:
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(role)))


def make_sandbox_template(admin_dsn: str, template_db: str, scale: float) -> None:
    """Create (or replace) the sample database that every verification clones."""
    from psycopg import conninfo
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(template_db)))
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(template_db)))
    seed(conninfo.make_conninfo(admin_dsn, dbname=template_db), scale)


@dataclass(frozen=True)
class Planted:
    key: str
    expected: str  # index | rewrite | advisory | rejected | control
    template: str  # literal query; {} filled with a random value
    calls: int


PLANTED = [
    Planted("missing_index", "index", "SELECT id, total_cents, status FROM orders WHERE customer_id = {cid}", 300),
    Planted("function_on_column", "index", "SELECT id, name FROM customers WHERE lower(email) = '{email}'", 300),
    Planted("date_function", "rewrite", "SELECT count(*) FROM orders WHERE date(created_at) = '{day}'", 100),
    Planted("unnecessary_sort", "index",
            "SELECT id, created_at, total_cents FROM orders WHERE status = 'pending' "
            "ORDER BY created_at DESC LIMIT 20", 100),
    Planted("n_plus_one", "advisory", "SELECT product_id, quantity FROM order_items WHERE order_id = {oid}", 3000),
    Planted("write_heavy_table", "index", "SELECT id, action FROM audit_log WHERE actor_id = {cid}", 50),
    Planted("useless_index", "rejected", "SELECT id, total_cents FROM orders WHERE status = 'delivered'", 20),
    Planted("healthy_pk_lookup", "control", "SELECT name, price_cents FROM products WHERE id = {pid}", 2000),
]


def render(p: Planted, rng: random.Random, scale: float = 1.0) -> str:
    z = sizes(scale)
    return p.template.format(
        cid=rng.randint(1, z["c"]), oid=rng.randint(1, z["o"]), pid=rng.randint(1, z["p"]),
        email=f"user{rng.randint(1, z['c'])}@example.com", day=f"2026-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}")


def run_workload(dsn: str, scale: float = 1.0, seed_value: int = 7, audit_writes: int = 6000,
                 examples_out: str | None = None) -> None:
    """Run the planted queries (superuser DSN, so pg_stat_statements is reset first) plus audit_log inserts."""
    rng = random.Random(seed_value)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("SELECT pg_stat_statements_reset()")
        examples = []
        for p in PLANTED:
            for k in range(p.calls):
                q = render(p, rng, scale)
                if k == 0:
                    examples.append(q)
                c.execute(q).fetchall()  # type: ignore[call-overload]
        for k in range(audit_writes):
            c.execute("INSERT INTO audit_log (actor_id, action, at) VALUES (%s, 'login', now())", (k % 100 + 1,))
    if examples_out:
        from pathlib import Path
        Path(examples_out).parent.mkdir(parents=True, exist_ok=True)
        Path(examples_out).write_text("\n".join(examples) + "\n")
