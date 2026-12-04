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

var selectStarFrom = regexp.MustCompile(`(?is)^\s*SELECT\s+\*\s+FROM\s+(\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*)`)
var simpleColumn = regexp.MustCompile(`(?is)^(\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*)(?:\s+(ASC|DESC))?$`)
var digitsOnly = regexp.MustCompile(`^\d+$`)

type browseQuery struct {
	Table string
	Order string // single column, for the plain "select" bridge method
	Desc  bool
	Limit int
	// Where and OrderBy are the raw 4D SQL clauses, for the "filter" bridge
	// method (QUERY BY SQL); set when the query has a WHERE clause or an
	// ORDER BY that is not a single column.
	Where   string
	OrderBy string
}

// filtered reports whether the bridge must evaluate SQL (QUERY BY SQL).
func (b *browseQuery) filtered() bool { return b.Where != "" || b.OrderBy != "" }

// parseBrowse recognises the queries the bridge can answer without the SQL
// server, after to4DSQL:
//
//	SELECT * FROM t [WHERE condition] [ORDER BY ...] [LIMIT n]
//
// Clause keywords are only recognised outside strings, [identifiers],
// comments and parentheses, so a subquery or a string such as
// 'x ORDER BY y' stays inside the condition.
func parseBrowse(q string) (*browseQuery, bool) {
	m := selectStarFrom.FindStringSubmatchIndex(q)
	if m == nil {
		return nil, false
	}
	unbr := func(s string) string { return strings.TrimSuffix(strings.TrimPrefix(s, "["), "]") }
	bq := &browseQuery{Table: unbr(q[m[2]:m[3]])}
	rest := strings.TrimSpace(q[m[1]:])
	rest = strings.TrimSpace(strings.TrimSuffix(rest, ";"))
	marks, ok := clauseMarks(rest)
	if !ok {
		return nil, false
	}
	// Clauses must come in order, each at most once, starting at the beginning.
	order := []string{"WHERE", "ORDER BY", "LIMIT"}
	next := 0
	for i, mk := range marks {
		k := indexOf(order, mk.word)
		if k < next || (i == 0 && mk.at != 0) {
			return nil, false
		}
		next = k + 1
		end := len(rest)
		if i+1 < len(marks) {
			end = marks[i+1].at
		}
		body := strings.TrimSpace(rest[mk.at+len(mk.word) : end])
		if body == "" {
			return nil, false
		}
		switch mk.word {
		case "WHERE":
			bq.Where = body
		case "ORDER BY":
			if sm := simpleColumn.FindStringSubmatch(body); sm != nil {
				bq.Order, bq.Desc = unbr(sm[1]), strings.EqualFold(sm[2], "DESC")
			} else {
				bq.OrderBy = body
			}
		case "LIMIT":
			if !digitsOnly.MatchString(body) || len(body) > 9 {
				return nil, false
			}
			for _, d := range body {
				bq.Limit = bq.Limit*10 + int(d-'0')
			}
		}
	}
	if len(marks) == 0 && rest != "" {
		return nil, false // e.g. an alias, a join or GROUP BY
	}
	if bq.Where != "" && bq.Order != "" {
		// QUERY BY SQL takes the ORDER BY with the condition.
		bq.OrderBy = quoteIdent(bq.Order)
		if bq.Desc {
			bq.OrderBy += " DESC"
		}
	}
	return bq, true
}

type clauseMark struct {
	word string
	at   int
}

// clauseMarks finds WHERE, ORDER BY and LIMIT at the top level of s. It
// fails on comments and unbalanced quotes, brackets or parentheses.
func clauseMarks(s string) ([]clauseMark, bool) {
	var marks []clauseMark
	depth := 0
	for i := 0; i < len(s); {
		c := s[i]
		switch {
		case c == '\'':
			j := endOfQuoted(s, i, '\'')
			if j > len(s) || s[j-1] != '\'' || j == i+1 {
				return nil, false
			}
			i = j
		case c == '[':
			j := strings.IndexByte(s[i:], ']')
			if j < 0 {
				return nil, false
			}
			i += j + 1
		case c == '(':
			depth++
			i++
		case c == ')':
			depth--
			if depth < 0 {
				return nil, false
			}
			i++
		case c == '-' && i+1 < len(s) && s[i+1] == '-', c == '/' && i+1 < len(s) && s[i+1] == '*':
			return nil, false
		case c == ';':
			return nil, false
		default:
			if depth == 0 && (i == 0 || !isIdentByte(s[i-1])) {
				if w, n := keywordAt(s, i); w != "" {
					marks = append(marks, clauseMark{w, i})
					i += n
					continue
				}
			}
			i++
		}
	}
	return marks, depth == 0
}

// keywordAt matches WHERE, ORDER BY or LIMIT at s[i] as whole words and
// returns the canonical word and the length matched.
func keywordAt(s string, i int) (string, int) {
	word := func(w string, at int) bool {
		end := at + len(w)
		return end <= len(s) && strings.EqualFold(s[at:end], w) && (end == len(s) || !isIdentByte(s[end]))
	}
	switch {
	case word("WHERE", i):
		return "WHERE", 5
	case word("LIMIT", i):
		return "LIMIT", 5
	case word("ORDER", i):
		j := i + 5
		for j < len(s) && unicodeSpace(s[j]) {
			j++
		}
		if j > i+5 && word("BY", j) {
			return "ORDER BY", j + 2 - i
		}
	}
	return "", 0
}

func isIdentByte(c byte) bool {
	return c == '_' || c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= 0x80
}

func unicodeSpace(c byte) bool { return c == ' ' || c == '\t' || c == '\n' || c == '\r' }

func indexOf(list []string, s string) int {
	for i, v := range list {
		if v == s {
			return i
		}
	}
	return -1
}
