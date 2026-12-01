package main

import "testing"

func TestTo4DSQL(t *testing.T) {
	cases := map[string]string{
		`SELECT * FROM "Customers" WHERE "name" = 'say "hi"'`: `SELECT * FROM [Customers] WHERE [name] = 'say "hi"'`,
		"SELECT `a` FROM `b`":                                                        "SELECT [a] FROM [b]",
		`SELECT "we""ird" FROM t -- "comment"`:                                       `SELECT [we"ird] FROM t -- "comment"`,
		`SELECT 'it''s "x"' /* "c" */, [already] FROM t`:                             `SELECT 'it''s "x"' /* "c" */, [already] FROM t`,
		`SELECT * FROM (SELECT * FROM "T" ORDER BY "ID" LIMIT 50) AS limited_subset`: `SELECT * FROM [T] ORDER BY [ID] LIMIT 50`,
		`SELECT "a]b" FROM t`:                                                        `SELECT "a]b" FROM t`,
		`SELECT "open FROM t`:                                                        `SELECT "open FROM t`,
	}
	for in, want := range cases {
		if got := to4DSQL(in); got != want {
			t.Errorf("to4DSQL(%q)\n got %q\nwant %q", in, got, want)
		}
	}
}

func TestParseBrowse(t *testing.T) {
	b, ok := parseBrowse("SELECT * FROM [Orders] ORDER BY [amount] DESC LIMIT 20")
	if !ok || b.Table != "Orders" || b.Order != "amount" || !b.Desc || b.Limit != 20 {
		t.Fatalf("%+v %v", b, ok)
	}
	if _, ok := parseBrowse("SELECT * FROM [Orders] WHERE [ID] = 1"); ok {
		t.Fatal("WHERE must not be handled by the bridge")
	}
}

func TestParseAliases(t *testing.T) {
	got := parseAliases("[ID] [first name] <expression> <expression> ", 4)
	want := []string{"ID", "first name", "expression", "expression_2"}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("%v", got)
		}
	}
}
