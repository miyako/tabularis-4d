package main

import (
	"os"
	"testing"
	"time"
)

// Live tests run only when FOURD_SQL=host:port points at the fixture server
// (tests/fixture, see scripts/fixture.py). FOURD_SQL_TLS (an ssl_mode) and
// FOURD_SQL_CA run them over TLS against a server with "Enable TLS" on.
func liveSQL(t *testing.T) *sqlConn {
	addr := os.Getenv("FOURD_SQL")
	if addr == "" {
		t.Skip("FOURD_SQL not set")
	}
	host, port := splitHostPort(addr, 19812)
	sec := tlsSettings{Mode: os.Getenv("FOURD_SQL_TLS"), CA: os.Getenv("FOURD_SQL_CA")}
	c, err := dialSQL(host, port, "Designer", "", 5*time.Second, sec)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)
	return c
}

func TestLiveTypes(t *testing.T) {
	c := liveSQL(t)
	dl := time.Now().Add(10 * time.Second)
	for _, q := range []string{"SELECT * FROM Customers WHERE ID <= 2 ORDER BY ID", "SELECT * FROM Orders WHERE ID <= 2 ORDER BY ID", "SELECT COUNT(*), MAX(amount) FROM Orders"} {
		r, err := c.exec(q, 100, dl)
		if err != nil {
			t.Fatal(q, err)
		}
		t.Logf("%s\n%v %v\n%v", q, r.Columns, r.Types, r.Rows)
		c.closeStatement(r.StatementID)
	}
}

func TestLivePaging(t *testing.T) {
	c := liveSQL(t)
	dl := time.Now().Add(10 * time.Second)
	r, err := c.exec("SELECT ID, name FROM Customers ORDER BY ID", 3, dl)
	if err != nil {
		t.Fatal(err)
	}
	if r.RowCount != 25 || len(r.Rows) != 3 {
		t.Fatalf("rowcount %d sent %d", r.RowCount, len(r.Rows))
	}
	more, err := c.fetch(r, 3, 6, dl)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("fetched %v", more)
	if len(more) != 4 || more[0][0].(int64) != 4 {
		t.Fatalf("fetch got %v", more)
	}
	c.closeStatement(r.StatementID)
}

func TestLiveErrorsKeepSession(t *testing.T) {
	c := liveSQL(t)
	dl := time.Now().Add(10 * time.Second)
	if _, err := c.exec("SELECT nope FROM Customers", 10, dl); err == nil {
		t.Fatal("expected error")
	} else {
		t.Log(err)
	}
	r, err := c.exec("UPDATE Orders SET qty = qty WHERE ID <= 3", 10, dl)
	if err != nil {
		t.Fatal(err)
	}
	if r.Affected != 3 {
		t.Fatalf("affected %d", r.Affected)
	}
}
