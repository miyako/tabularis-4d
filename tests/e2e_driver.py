#!/usr/bin/env python3
"""End-to-end JSON-RPC session against the running fixture (scripts/fixture.py).

Not collected by `unittest discover` (needs a live 4D). Run it directly:

    python3 scripts/fixture.py start && python3 tests/e2e_driver.py; python3 scripts/fixture.py stop
"""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONN = {"driver": "fourd", "host": "127.0.0.1", "port": 19812, "username": "Designer", "password": ""}
BRIDGE = {"bridge_url": "http://127.0.0.1:27812", "bridge_token": "fixture-token-0123456789"}


class Driver:
    """One plugin process; requests are sent one at a time, like Tabularis."""

    def __init__(self, binary, settings):
        self.proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.seq = 0
        self.call("initialize", {"settings": settings})

    def call(self, method, params=None, **extra):
        self.seq += 1
        body = {"params": CONN, **extra} if params is None else params
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": body}) + "\n").encode())
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert reply["id"] == self.seq
        return reply

    def ok(self, method, **extra):
        reply = self.call(method, **extra)
        if "error" in reply:
            raise AssertionError(f"{method}: {reply['error']}")
        return reply["result"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(10)


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.temp.name) / "tabularis-4d"
        subprocess.run(["go", "build", "-o", str(cls.binary), "."], cwd=ROOT / "cli", check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def driver(self, **settings):
        d = Driver(self.binary, settings)
        self.addCleanup(d.close)
        return d

    def test_sql_catalog(self):
        d = self.driver()
        self.assertEqual(d.ok("test_connection"), {"success": True})
        self.assertEqual([t["name"] for t in d.ok("get_tables", schema=None)], ["Customers", "Orders"])
        cols = {c["name"]: c for c in d.ok("get_columns", table="Orders", schema=None)}
        self.assertEqual(cols["ID"]["data_type"], "INT")
        self.assertTrue(cols["ID"]["is_pk"] and cols["ID"]["is_auto_increment"])
        self.assertEqual(cols["serial"]["data_type"], "INT64")
        alpha = {c["name"]: c for c in d.ok("get_columns", table="Customers", schema=None)}
        self.assertEqual((alpha["name"]["character_maximum_length"], alpha["email"]["character_maximum_length"]), (80, 255))
        self.assertEqual(cols["placedAt"]["data_type"], "TIME")
        fks = d.ok("get_foreign_keys", table="Orders", schema=None)
        self.assertEqual((fks[0]["column_name"], fks[0]["ref_table"], fks[0]["ref_column"]), ("customerID", "Customers", "ID"))
        idx = {i["name"]: i for i in d.ok("get_indexes", table="Customers", schema=None)}
        self.assertTrue(idx["PRIMARY"]["is_primary"])
        self.assertEqual((idx["idx_email"]["column_name"], idx["idx_email"]["seq_in_index"]), ("email", 1))
        snap = d.ok("get_schema_snapshot", schema=None)
        self.assertEqual(len(snap), 2)

    def test_connection_reports_sql_errors(self):
        dead_sql = {**CONN, "port": 1}
        dead_bridge = {"bridge_url": "http://127.0.0.1:9", "bridge_token": "x" * 16}
        # SQL down while the bridge answers: still a failure, naming the SQL error.
        err = self.driver(**BRIDGE).call("test_connection", params=dead_sql)["error"]["message"]
        self.assertIn("4D SQL server 127.0.0.1:1", err)
        self.assertIn("the 4D bridge answers", err)
        # Both down: both errors.
        err = self.driver(**dead_bridge).call("test_connection", params=dead_sql)["error"]["message"]
        self.assertIn("4D SQL server 127.0.0.1:1", err)
        self.assertIn("4D bridge:", err)
        # SQL up, plugin-wide bridge unreachable: the connection works.
        self.assertEqual(self.driver(**dead_bridge).ok("test_connection"), {"success": True})
        # Bridge only: the bridge decides, and a bad token is reported.
        self.assertEqual(self.driver(use_sql_server=False, **BRIDGE).ok("test_connection", params=dead_sql),
                         {"success": True})
        err = self.driver(use_sql_server=False, bridge_url=BRIDGE["bridge_url"], bridge_token="wrong-token-0123456789"
                          ).call("test_connection")["error"]["message"]
        self.assertIn("4D bridge:", err)

    def test_sql_browse_paging(self):
        d = self.driver()
        r = d.ok("execute_query", query='SELECT * FROM "Customers" ORDER BY "ID"', limit=10, page=3, schema=None)
        self.assertEqual(r["pagination"], {"page": 3, "page_size": 10, "total_rows": r["pagination"]["total_rows"], "has_more": False})
        self.assertEqual(r["rows"][0][0], 21)
        r = d.ok("execute_query", query='SELECT * FROM (SELECT * FROM "Orders" ORDER BY "ID" LIMIT 3) AS limited_subset', limit=None, page=1)
        self.assertEqual(len(r["rows"]), 3)
        r = d.ok("execute_query", query="SELECT id, amount FROM Orders WHERE id = 2", limit=None, page=1)
        self.assertEqual(r["columns"], ["ID", "amount"])
        self.assertEqual(r["rows"], [[2, 2.5]])

    def test_sql_errors(self):
        d = self.driver()
        err = d.call("execute_query", query="SELECT nope FROM Customers", limit=None, page=1)["error"]
        self.assertIn("4D SQL error", err["message"])
        self.assertEqual(d.ok("execute_query", query="SELECT COUNT(*) FROM Orders", limit=None, page=1)["columns"], ["expression"])

    def test_sql_writes_without_bridge(self):
        d = self.driver()
        d.ok("insert_record", table="Customers", data={"name": "e2e sql", "created": "2026-01-02", "active": True})
        rows = d.ok("execute_query", query="SELECT ID, created, active FROM Customers WHERE name = 'e2e sql'", limit=None, page=1)["rows"]
        self.assertEqual(rows[0][1:], ["2026-01-02", True])
        pk = rows[0][0]
        self.assertEqual(d.ok("update_record", table="Customers", pk_col="ID", pk_val=pk, col_name="active", new_val=False), 1)
        self.assertEqual(d.ok("delete_record", table="Customers", pk_col="ID", pk_val=pk), 1)

    def test_sql_writes_reject_crafted_identifiers(self):
        # SQL only, and SQL after an unreachable bridge (the write fallback path).
        for settings in ({}, {"bridge_url": "http://127.0.0.1:9", "bridge_token": "x" * 16}):
            d = self.driver(**settings)
            before = d.ok("execute_query", query="SELECT COUNT(*) FROM Customers WHERE active = TRUE", limit=None, page=1)
            for method, extra, message in (
                    ("update_record", dict(table="Customers", pk_col="ID", pk_val=1,
                                           col_name="active] = TRUE WHERE [ID", new_val=True), "invalid column name"),
                    ("update_record", dict(table="Customers", pk_col="ID] > 0 OR [ID", pk_val=1,
                                           col_name="active", new_val=True), "invalid column name"),
                    ("update_record", dict(table="Customers", pk_col="ID", pk_val=1,
                                           col_name="nope", new_val=1), 'unknown column "nope"'),
                    ("update_record", dict(table="Customers", pk_col="ID", pk_val="1 OR 1=1",
                                           col_name="active", new_val=True), "not a number"),
                    ("delete_record", dict(table="Customers] WHERE [ID", pk_col="ID", pk_val=1), "invalid table name"),
                    ("insert_record", dict(table="Customers", data={"name": "x", "email]) VALUES ('a'); --": "b"}),
                     "invalid column name"),
                    ("fetch_blob_as_data_url", dict(table="Orders", col_name="doc] FROM [Customers", pk_map={"ID": 1}),
                     "invalid column name")):
                with self.subTest(settings=settings, method=method, message=message):
                    err = d.call(method, **extra)["error"]
                    self.assertIn(message, err["message"])
            after = d.ok("execute_query", query="SELECT COUNT(*) FROM Customers WHERE active = TRUE", limit=None, page=1)
            self.assertEqual(before["rows"], after["rows"])

    def test_hybrid_orda_writes_and_blobs(self):
        d = self.driver(**BRIDGE)
        d.ok("insert_record", table="Customers", data={"name": "e2e orda", "extra": {"k": [1, 2]}})
        rows = d.ok("execute_query", query="SELECT ID FROM Customers WHERE name = 'e2e orda'", limit=None, page=1)["rows"]
        pk = rows[0][0]
        payload = "BLOB:3:application/octet-stream:" + base64.b64encode(b"\x00\x01\x02").decode()
        self.assertEqual(d.ok("update_record", table="Orders", pk_col="ID", pk_val=1, col_name="doc", new_val=payload), 1)
        self.assertTrue(d.ok("fetch_blob_as_data_url", table="Orders", col_name="doc", pk_map={"ID": 1}).endswith(":AAEC"))
        self.assertEqual(d.ok("delete_record", table="Customers", pk_col="ID", pk_val=pk), 1)

    def test_bridge_only(self):
        d = self.driver(use_sql_server=False, **BRIDGE)
        self.assertEqual(d.ok("get_databases"), ["Fixture"])
        cols = {c["name"]: c for c in d.ok("get_columns", table="Customers", schema=None)}
        self.assertEqual(cols["extra"]["data_type"], "JSON")
        idx = d.ok("get_indexes", table="Customers", schema=None)
        self.assertTrue(all({"name", "column_name", "seq_in_index"} <= set(i) for i in idx))
        r = d.ok("execute_query", query='SELECT * FROM "Orders" ORDER BY "amount" DESC', limit=5, page=1, schema=None)
        self.assertEqual(len(r["rows"]), 5)
        self.assertTrue(r["pagination"]["has_more"])
        err = d.call("execute_query", query="SELECT COUNT(*) FROM Orders", limit=None, page=1)["error"]
        self.assertIn("only runs SELECT * FROM t [WHERE ...]", err["message"])

    def test_bridge_only_filters(self):
        d = self.driver(use_sql_server=False, **BRIDGE)

        def rows(query, limit=None, page=1):
            return d.ok("execute_query", query=query, limit=limit, page=page, schema=None)

        # A Tabularis grid filter, wrapped in limited_subset, with paging.
        r = rows('SELECT * FROM (SELECT * FROM "Customers" WHERE "email" LIKE \'c1%\' ORDER BY "ID" DESC LIMIT 50) '
                 'AS limited_subset', limit=3, page=1)
        self.assertEqual([row[0] for row in r["rows"]], [19, 18, 17])
        self.assertEqual(r["pagination"]["total_rows"], 11)  # c1, c10..c19
        self.assertTrue(r["pagination"]["has_more"])
        self.assertEqual([row[0] for row in rows('SELECT * FROM "Customers" WHERE "email" LIKE \'c1%\' '
                                                 'ORDER BY "ID" DESC', limit=3, page=4)["rows"]], [10, 1])
        # Object fields still come back as JSON through ORDA.
        r = rows('SELECT * FROM "Customers" WHERE "ID" = 2')
        self.assertEqual(r["rows"][0][6], {"rank": 2})
        # Strings containing clause keywords, a subquery and a multi-column ORDER BY.
        self.assertEqual(rows("SELECT * FROM Customers WHERE name = 'x ORDER BY y' LIMIT 5")["rows"], [])
        # (4D 21.2's IN (subquery) is wrong when the subquery column has a Cluster B-tree index,
        # as Orders.customerID does here; a scalar subquery is unaffected.)
        r = rows('SELECT * FROM "Customers" WHERE "ID" = (SELECT MAX("customerID") FROM "Orders")')
        self.assertEqual([row[0] for row in r["rows"]], [25])
        r = rows('SELECT * FROM "Orders" ORDER BY "qty" DESC, "ID" ASC LIMIT 2')
        self.assertEqual(len(r["rows"]), 2)
        # Guardrails: 4D expression references, ODBC escapes, separators, comments.
        for where, bad in ((":vSecret = 1", ":"), ("<<vSecret>> = 1", "<<"), ("{fn NOW()} IS NULL", "{")):
            with self.subTest(where=where):
                err = d.call("execute_query", query="SELECT * FROM Customers WHERE " + where,
                             limit=None, page=1)["error"]["message"]
                self.assertIn("Not allowed in a bridge where clause: " + bad, err)
        # Comments and statement separators are refused by the driver before 4D sees them.
        for where in ("ID = 1 /* x */", "ID = 1; DELETE FROM Customers"):
            err = d.call("execute_query", query="SELECT * FROM Customers WHERE " + where,
                         limit=None, page=1)["error"]["message"]
            self.assertIn("only runs SELECT * FROM t [WHERE ...]", err)
        # Quoted text may contain those characters.
        self.assertEqual(rows("SELECT * FROM Customers WHERE name = 'a:b;{c}<<d>>--e'")["rows"], [])
        # A malformed condition reports 4D's parser error.
        err = d.call("execute_query", query="SELECT * FROM Customers WHERE ID <== 5", limit=None, page=1)["error"]
        self.assertIn("4D SQL:", err["message"])
        self.assertIn("1301", err["message"])
        # Filtering never writes.
        self.assertEqual(rows('SELECT * FROM "Customers" WHERE "ID" > 0')["rows"].__len__(), 25)


if __name__ == "__main__":
    unittest.main()
