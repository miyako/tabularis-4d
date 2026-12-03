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
	type want struct {
		table, order string
		desc         bool
		limit        int
		where, by    string
	}
	cases := map[string]want{
		"SELECT * FROM [Orders] ORDER BY [amount] DESC LIMIT 20": {"Orders", "amount", true, 20, "", ""},
		"select * from Orders limit 5;":                          {"Orders", "", false, 5, "", ""},
		"SELECT * FROM [Orders]":                                 {"Orders", "", false, 0, "", ""},
		"SELECT * FROM [Orders] WHERE [ID] = 1":                  {"Orders", "", false, 0, "[ID] = 1", ""},
		"SELECT * FROM [Customers] WHERE [name] LIKE '%a%' ORDER BY [ID] ASC LIMIT 100": {
			"Customers", "ID", false, 100, "[name] LIKE '%a%'", "[ID]"},
		"SELECT * FROM [Customers] WHERE [notes] = 'x ORDER BY y LIMIT 3' ORDER BY [ID] DESC": {
			"Customers", "ID", true, 0, "[notes] = 'x ORDER BY y LIMIT 3'", "[ID] DESC"},
		"SELECT * FROM [Customers] WHERE [ID] IN (SELECT [customerID] FROM [Orders] ORDER BY 1 LIMIT 2)": {
			"Customers", "", false, 0, "[ID] IN (SELECT [customerID] FROM [Orders] ORDER BY 1 LIMIT 2)", ""},
		"SELECT * FROM [Orders] ORDER BY [qty] DESC, [ID]": {"Orders", "", false, 0, "", "[qty] DESC, [ID]"},
		"SELECT * FROM [My Table] WHERE [where] = 'it''s'": {"My Table", "", false, 0, "[where] = 'it''s'", ""},
	}
	for q, w := range cases {
		b, ok := parseBrowse(q)
		if !ok {
			t.Errorf("%q not recognised", q)
			continue
		}
		got := want{b.Table, b.Order, b.Desc, b.Limit, b.Where, b.OrderBy}
		if got != w {
			t.Errorf("%q\n got %+v\nwant %+v", q, got, w)
		}
	}
	for _, q := range []string{
		"SELECT [ID] FROM [Orders]",
		"SELECT COUNT(*) FROM [Orders]",
		"SELECT * FROM [Orders] o WHERE o.[ID] = 1",
		"SELECT * FROM [Orders], [Customers]",
		"SELECT * FROM [Orders] GROUP BY [ID]",
		"SELECT * FROM [Orders] ORDER BY [ID] WHERE [ID] = 1",
		"SELECT * FROM [Orders] WHERE [ID] = 1 WHERE [ID] = 2",
		"SELECT * FROM [Orders] WHERE",
		"SELECT * FROM [Orders] LIMIT 5 OFFSET 2",
		"SELECT * FROM [Orders] WHERE [ID] = 1; DELETE FROM [Orders]",
		"SELECT * FROM [Orders] WHERE [ID] = 1 -- comment",
		"SELECT * FROM [Orders] WHERE [ID] = (1",
		"SELECT * FROM [Orders] WHERE [name] = 'open",
		"UPDATE [Orders] SET [qty] = 1",
	} {
		if b, ok := parseBrowse(q); ok {
			t.Errorf("%q must not be handled by the bridge: %+v", q, b)
		}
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
