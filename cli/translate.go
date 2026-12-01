package main

import (
	"regexp"
	"strings"
)

// to4DSQL adapts SQL written by Tabularis (or by a user who follows the ANSI
// habit) to 4D's SQL parser:
//
//   - "ident" and `ident` become [ident]: 4D only accepts brackets, while
//     Tabularis only supports " or ` as identifier quotes.
//   - The "limited_subset" wrapper Tabularis puts around browse queries
//     (SELECT * FROM (q LIMIT n) AS limited_subset) is unwrapped, because 4D
//     cannot parse derived tables.
//
// Single-quoted strings and comments are copied unchanged.
func to4DSQL(q string) string {
	q = unwrapLimitedSubset(q)
	var b strings.Builder
	b.Grow(len(q) + 8)
	for i := 0; i < len(q); {
		c := q[i]
		switch {
		case c == '\'':
			j := endOfQuoted(q, i, '\'')
			b.WriteString(q[i:j])
			i = j
		case c == '-' && i+1 < len(q) && q[i+1] == '-':
			j := strings.IndexByte(q[i:], '\n')
			if j < 0 {
				j = len(q) - i
			}
			b.WriteString(q[i : i+j])
			i += j
		case c == '/' && i+1 < len(q) && q[i+1] == '*':
			j := strings.Index(q[i+2:], "*/")
			end := len(q)
			if j >= 0 {
				end = i + 2 + j + 2
			}
			b.WriteString(q[i:end])
			i = end
		case c == '[':
			j := strings.IndexByte(q[i:], ']')
			end := len(q)
			if j >= 0 {
				end = i + j + 1
			}
			b.WriteString(q[i:end])
			i = end
		case c == '"' || c == '`':
			j := endOfQuoted(q, i, c)
			inner := q[i+1 : j]
			if strings.HasSuffix(inner, string(c)) {
				inner = inner[:len(inner)-1]
			} else {
				// unterminated: leave as is for the server to report
				b.WriteString(q[i:j])
				i = j
				continue
			}
			inner = strings.ReplaceAll(inner, string([]byte{c, c}), string(c))
			if strings.ContainsRune(inner, ']') {
				b.WriteString(q[i:j])
			} else {
				b.WriteByte('[')
				b.WriteString(inner)
				b.WriteByte(']')
			}
			i = j
		default:
			b.WriteByte(c)
			i++
		}
	}
	return b.String()
}

// endOfQuoted returns the index just past the closing quote that matches the
// opening quote at q[i], treating a doubled quote as an escape.
func endOfQuoted(q string, i int, quote byte) int {
	for j := i + 1; j < len(q); j++ {
		if q[j] == quote {
			if j+1 < len(q) && q[j+1] == quote {
				j++
				continue
			}
			return j + 1
		}
	}
	return len(q)
}

var limitedSubset = regexp.MustCompile(`(?is)^\s*SELECT\s+\*\s+FROM\s*\((.*)\)\s*(?:AS\s+)?limited_subset\s*;?\s*$`)

func unwrapLimitedSubset(q string) string {
	if m := limitedSubset.FindStringSubmatch(q); m != nil {
		return m[1]
	}
	return q
}

// quoteIdent renders a 4D SQL identifier.
func quoteIdent(name string) string { return "[" + name + "]" }

func quoteString(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

var simpleSelect = regexp.MustCompile(`(?is)^\s*SELECT\s+\*\s+FROM\s+(\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*)\s*(?:ORDER\s+BY\s+(\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*)(?:\s+(ASC|DESC))?)?\s*(?:LIMIT\s+(\d+))?\s*;?\s*$`)

type browseQuery struct {
	Table string
	Order string
	Desc  bool
	Limit int
}

// parseBrowse recognises the queries the bridge can answer without SQL:
// SELECT * FROM t [ORDER BY c [ASC|DESC]] [LIMIT n], after to4DSQL.
func parseBrowse(q string) (*browseQuery, bool) {
	m := simpleSelect.FindStringSubmatch(q)
	if m == nil {
		return nil, false
	}
	unbr := func(s string) string { return strings.TrimSuffix(strings.TrimPrefix(s, "["), "]") }
	bq := &browseQuery{Table: unbr(m[1]), Order: unbr(m[2]), Desc: strings.EqualFold(m[3], "DESC")}
	if m[4] != "" {
		for _, d := range m[4] {
			bq.Limit = bq.Limit*10 + int(d-'0')
			if bq.Limit > 1<<30 {
				break
			}
		}
	}
	return bq, true
}
