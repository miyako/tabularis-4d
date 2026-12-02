package main

import (
	"strings"
	"testing"
)

func TestCheckIdent(t *testing.T) {
	for _, ok := range []string{"Customers", "ID", "my field", "Ünïcödé", "a[b", "x-y.z"} {
		if err := checkIdent("column", ok); err != nil {
			t.Errorf("%q: %v", ok, err)
		}
	}
	for _, bad := range []string{"", "x]", "x] = 1 OR [ID", "a\x00b", "a\nb", "a\rb"} {
		err := checkIdent("column", bad)
		if err == nil || !strings.Contains(err.Error(), "invalid column name") {
			t.Errorf("%q: %v, want rejection", bad, err)
		}
	}
}

func TestColumnTypesRejectUnknownColumns(t *testing.T) {
	m := &columnTypes{table: "Customers", codes: map[string]int64{"ID": 4, "name": 10, "active": 1}}
	if lit, err := m.literal("name", "O'Brien"); err != nil || lit != "'O''Brien'" {
		t.Errorf("name: %q %v", lit, err)
	}
	if lit, err := m.literal("ID", 7); err != nil || lit != "7" {
		t.Errorf("ID: %q %v", lit, err)
	}
	for col, want := range map[string]string{
		"nope":               `unknown column "nope" in table "Customers"`,
		"Name":               `unknown column "Name"`, // catalog spelling only
		"x] = 1 OR [ID":      "invalid column name",
		"ID] = 0; DELETE --": "invalid column name",
	} {
		if _, err := m.literal(col, "1"); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%q: %v, want %q", col, err, want)
		}
	}
	if _, err := m.literal("ID", "1 OR 1=1"); err == nil || !strings.Contains(err.Error(), "not a number") {
		t.Errorf("non-numeric key accepted: %v", err)
	}
}
