package main

import (
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

var httpClient = &http.Client{Timeout: bridgeReqTimeout + 10*time.Second}

const maxUnpagedRows = 10000

// 4D catalog / _USER_COLUMNS.DATA_TYPE codes.
var typeNames = map[int64]string{
	1: "BOOLEAN", 3: "SMALLINT", 4: "INT", 5: "INT64", 6: "REAL", 7: "FLOAT",
	8: "DATE", 9: "TIME", 10: "VARCHAR", 12: "PICTURE", 14: "TEXT", 18: "BLOB", 21: "OBJECT",
}

type column struct {
	Name            string  `json:"name"`
	DataType        string  `json:"data_type"`
	IsNullable      bool    `json:"is_nullable"`
	DefaultValue    any     `json:"default_value"`
	IsPK            bool    `json:"is_pk"`
	IsAutoIncrement bool    `json:"is_auto_increment"`
	CharMaxLength   *int64  `json:"character_maximum_length"`
	NumericPrec     *int64  `json:"numeric_precision"`
	NumericScale    *int64  `json:"numeric_scale"`
	Comment         *string `json:"comment"`
	code            int64
}

type fk struct {
	Name      string  `json:"name"`
	Column    string  `json:"column_name"`
	RefTable  string  `json:"ref_table"`
	RefColumn string  `json:"ref_column"`
	RefSchema *string `json:"ref_schema"`
	OnUpdate  *string `json:"on_update"`
	OnDelete  *string `json:"on_delete"`
	Seq       int     `json:"seq_in_fk"`
}

// index is one 4D index; the bridge reports this shape.
type index struct {
	Name      string   `json:"index_name"`
	Columns   []string `json:"columns"`
	IsUnique  bool     `json:"is_unique"`
	IsPrimary bool     `json:"is_primary"`
}

// indexColumn is Tabularis's Index: one row per indexed column.
type indexColumn struct {
	Name      string `json:"name"`
	Column    string `json:"column_name"`
	IsUnique  bool   `json:"is_unique"`
	IsPrimary bool   `json:"is_primary"`
	Seq       int    `json:"seq_in_index"`
}

func indexRows(ix []index) []indexColumn {
	out := []indexColumn{}
	for _, x := range ix {
		for i, c := range x.Columns {
			out = append(out, indexColumn{x.Name, c, x.IsUnique, x.IsPrimary, i + 1})
		}
	}
	return out
}

func asInt(v any) int64 {
	switch x := v.(type) {
	case int64:
		return x
	case float64:
		return int64(x)
	case bool:
		if x {
			return 1
		}
	}
	return 0
}

func asBool(v any) bool {
	b, _ := v.(bool)
	return b
}

func asString(v any) string {
	s, _ := v.(string)
	return s
}

func (s *session) tables() (any, error) {
	type table struct {
		Name    string  `json:"name"`
		Schema  *string `json:"schema"`
		Comment *string `json:"comment"`
	}
	out := []table{}
	if s.preferSQL() {
		res, err := s.query("SELECT TABLE_NAME, TEMPORARY FROM _USER_TABLES")
		if err != nil {
			return nil, err
		}
		for _, r := range res.Rows {
			if !asBool(r[1]) {
				out = append(out, table{Name: asString(r[0])})
			}
		}
	} else {
		if err := s.callBridge("tables", map[string]any{}, &out); err != nil {
			return nil, err
		}
	}
	sort.Slice(out, func(i, j int) bool { return strings.ToLower(out[i].Name) < strings.ToLower(out[j].Name) })
	return out, nil
}

func (s *session) sqlColumns(table string) ([]column, error) {
	res, err := s.query("SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, NULLABLE, AUTOINCREMENT, AUTOGENERATE, COLUMN_ID FROM _USER_COLUMNS WHERE TABLE_NAME = " + quoteString(table) + " ORDER BY COLUMN_ID")
	if err != nil {
		return nil, err
	}
	if len(res.Rows) == 0 {
		return nil, fmt.Errorf("table %q not found", table)
	}
	pk, err := s.sqlConstraintColumns(table, "P")
	if err != nil {
		return nil, err
	}
	pkSet := map[string]bool{}
	for _, f := range pk {
		pkSet[f.Column] = true
	}
	cols := make([]column, 0, len(res.Rows))
	for _, r := range res.Rows {
		code := asInt(r[1])
		c := column{Name: asString(r[0]), code: code, IsNullable: asBool(r[3]), IsAutoIncrement: asBool(r[4]) || asBool(r[5])}
		c.DataType = typeNames[code]
		if c.DataType == "" {
			c.DataType = "TYPE_" + strconv.FormatInt(code, 10)
		}
		if code == 10 {
			// DATA_LENGTH is in UTF-16 bytes; the Alpha limit is in characters.
			if n := asInt(r[2]) / 2; n > 0 {
				c.CharMaxLength = &n
			}
		}
		c.IsPK = pkSet[c.Name]
		cols = append(cols, c)
	}
	return cols, nil
}

// sqlConstraintColumns lists the columns of constraints of one kind
// ("P" primary key, "R" foreign key) on a table.
func (s *session) sqlConstraintColumns(table, kind string) ([]fk, error) {
	cons, err := s.query("SELECT CONSTRAINT_ID, CONSTRAINT_NAME, CONSTRAINT_TYPE, DELETE_RULE, RELATED_TABLE_NAME FROM _USER_CONSTRAINTS WHERE TABLE_NAME = " + quoteString(table))
	if err != nil {
		return nil, err
	}
	type meta struct{ name, del, ref string }
	want := map[string]meta{}
	for _, r := range cons.Rows {
		if strings.HasPrefix(strings.ToUpper(asString(r[2])), kind) {
			want[asString(r[0])] = meta{asString(r[1]), asString(r[3]), asString(r[4])}
		}
	}
	if len(want) == 0 {
		return nil, nil
	}
	cols, err := s.query("SELECT CONSTRAINT_ID, COLUMN_NAME, COLUMN_POSITION, RELATED_COLUMN_NAME FROM _USER_CONS_COLUMNS WHERE TABLE_NAME = " + quoteString(table) + " ORDER BY COLUMN_POSITION")
	if err != nil {
		return nil, err
	}
	var out []fk
	for _, r := range cols.Rows {
		m, ok := want[asString(r[0])]
		if !ok {
			continue
		}
		f := fk{Name: m.name, Column: asString(r[1]), RefTable: m.ref, RefColumn: asString(r[3]), Seq: int(asInt(r[2]))}
		if m.del != "" {
			d := strings.ToUpper(m.del)
			f.OnDelete = &d
		}
		if f.Name == "" {
			f.Name = "fk_" + table + "_" + f.Column
		}
		out = append(out, f)
	}
	return out, nil
}

func (s *session) columns(table string) (any, error) {
	if table == "" {
		return nil, invalidParams("table is required")
	}
	if s.preferSQL() {
		return s.sqlColumns(table)
	}
	var out []column
	err := s.callBridge("columns", map[string]any{"table": table}, &out)
	return out, err
}

func (s *session) foreignKeys(table string) (any, error) {
	if s.preferSQL() {
		f, err := s.sqlConstraintColumns(table, "R")
		if f == nil {
			f = []fk{}
		}
		return f, err
	}
	out := []fk{}
	err := s.callBridge("foreignKeys", map[string]any{"table": table}, &out)
	return out, err
}

func (s *session) indexes(table string) (any, error) {
	out := []index{}
	if !s.preferSQL() {
		err := s.callBridge("indexes", map[string]any{"table": table}, &out)
		return indexRows(out), err
	}
	ix, err := s.query("SELECT INDEX_ID, INDEX_NAME, UNIQUENESS FROM _USER_INDEXES WHERE TABLE_NAME = " + quoteString(table))
	if err != nil {
		return nil, err
	}
	cols, err := s.query("SELECT INDEX_ID, COLUMN_NAME, COLUMN_POSITION FROM _USER_IND_COLUMNS WHERE TABLE_NAME = " + quoteString(table) + " ORDER BY COLUMN_POSITION")
	if err != nil {
		return nil, err
	}
	pk, _ := s.sqlConstraintColumns(table, "P")
	byID := map[string]*index{}
	var order []string
	for _, r := range ix.Rows {
		id := asString(r[0])
		byID[id] = &index{Name: asString(r[1]), IsUnique: asBool(r[2]), Columns: []string{}}
		order = append(order, id)
	}
	for _, r := range cols.Rows {
		if x := byID[asString(r[0])]; x != nil {
			x.Columns = append(x.Columns, asString(r[1]))
		}
	}
	for _, id := range order {
		x := byID[id]
		if len(pk) == len(x.Columns) && len(pk) > 0 {
			x.IsPrimary = true
			for i := range pk {
				if pk[i].Column != x.Columns[i] {
					x.IsPrimary = false
				}
			}
		}
		if x.Name == "" {
			x.Name = table + "_" + strings.Join(x.Columns, "_")
			if x.IsPrimary {
				x.Name = "PRIMARY"
			}
		}
		out = append(out, *x)
	}
	return indexRows(out), nil
}

func (s *session) views() (any, error) {
	type view struct {
		Name   string  `json:"name"`
		Schema *string `json:"schema"`
	}
	out := []view{}
	if !s.preferSQL() {
		return out, nil
	}
	res, err := s.query("SELECT VIEW_NAME FROM _USER_VIEWS")
	if err != nil {
		return nil, err
	}
	for _, r := range res.Rows {
		out = append(out, view{Name: asString(r[0])})
	}
	return out, nil
}

func (s *session) viewColumns(view string) (any, error) {
	if err := checkIdent("view", view); err != nil {
		return nil, err
	}
	c, err := s.sql()
	if err != nil {
		return nil, err
	}
	res, err := c.exec("SELECT * FROM "+quoteIdent(view), 1, s.deadline())
	if err != nil {
		return nil, err
	}
	c.closeStatement(res.StatementID)
	out := make([]column, 0, len(res.Columns))
	for i, n := range res.Columns {
		out = append(out, column{Name: n, DataType: vkTypeName(res.Types[i]), IsNullable: true})
	}
	return out, nil
}

func vkTypeName(vk string) string {
	switch vk {
	case "VK_BOOLEAN":
		return "BOOLEAN"
	case "VK_BYTE", "VK_WORD":
		return "SMALLINT"
	case "VK_LONG":
		return "INT"
	case "VK_LONG8":
		return "INT64"
	case "VK_REAL":
		return "REAL"
	case "VK_FLOAT":
		return "FLOAT"
	case "VK_TIME", "VK_TIMESTAMP":
		return "DATE"
	case "VK_DURATION":
		return "TIME"
	case "VK_STRING":
		return "VARCHAR"
	case "VK_TEXT":
		return "TEXT"
	case "VK_IMAGE":
		return "PICTURE"
	case "VK_BLOB":
		return "BLOB"
	case "VK_BLOB_OBJ":
		return "OBJECT"
	}
	return strings.TrimPrefix(vk, "VK_")
}

func (s *session) snapshot() (any, error) {
	tv, err := s.tables()
	if err != nil {
		return nil, err
	}
	type entry struct {
		Name        string `json:"name"`
		Columns     any    `json:"columns"`
		ForeignKeys any    `json:"foreign_keys"`
	}
	var out []entry
	b, _ := jsonRoundTrip(tv)
	for _, t := range b {
		name := asString(t["name"])
		cols, err := s.columns(name)
		if err != nil {
			return nil, err
		}
		fks, err := s.foreignKeys(name)
		if err != nil {
			return nil, err
		}
		out = append(out, entry{name, cols, fks})
	}
	return out, nil
}

// ---- query execution ----

type queryResult struct {
	Columns      []string  `json:"columns"`
	Rows         [][]any   `json:"rows"`
	AffectedRows int64     `json:"affected_rows"`
	Truncated    bool      `json:"truncated"`
	Pagination   *paginate `json:"pagination,omitempty"`
	ServerTimeMS float64   `json:"server_time_ms"`
}

type paginate struct {
	Page      int  `json:"page"`
	PageSize  int  `json:"page_size"`
	TotalRows int  `json:"total_rows"`
	HasMore   bool `json:"has_more"`
}

func (s *session) executeQuery(q string, limit, page *int) (any, error) {
	q = to4DSQL(strings.TrimSpace(q))
	if q == "" {
		return nil, invalidParams("query is empty")
	}
	pageNo := 1
	if page != nil && *page > 0 {
		pageNo = *page
	}
	size := 0
	if limit != nil && *limit > 0 {
		size = *limit
	}
	start := time.Now()
	c, sqlErr := s.sql()
	if sqlErr != nil {
		if s.bridge != nil {
			if bq, ok := parseBrowse(q); ok {
				return s.bridgeBrowse(bq, pageNo, size)
			}
			return nil, fmt.Errorf("%v; without the SQL server the 4D bridge only runs SELECT * FROM t [WHERE ...] [ORDER BY ...] [LIMIT n]", sqlErr)
		}
		return nil, sqlErr
	}
	first := size
	if first == 0 {
		first = maxUnpagedRows
	}
	offset := (pageNo - 1) * size
	if offset > 0 {
		first = 1
	}
	res, err := c.exec(q, first, s.deadline())
	if err != nil {
		return nil, err
	}
	defer c.closeStatement(res.StatementID)
	out := &queryResult{Columns: s.restoreCase(res.Columns), Rows: [][]any{}, AffectedRows: res.Affected}
	if out.Columns == nil {
		out.Columns = []string{}
	}
	if res.Kind != "Result-Set" {
		out.ServerTimeMS = float64(time.Since(start).Microseconds()) / 1000
		return out, nil
	}
	rows := res.Rows
	if offset > 0 {
		rows = nil
		if offset < res.RowCount {
			last := offset + size - 1
			if last >= res.RowCount {
				last = res.RowCount - 1
			}
			rows, err = c.fetch(res, offset, last, s.deadline())
			if err != nil {
				return nil, err
			}
		}
	}
	for _, r := range rows {
		out.Rows = append(out.Rows, jsonRow(r))
	}
	out.ServerTimeMS = float64(time.Since(start).Microseconds()) / 1000
	if size > 0 {
		out.Pagination = &paginate{Page: pageNo, PageSize: size, TotalRows: res.RowCount, HasMore: offset+len(rows) < res.RowCount}
	} else if res.RowCount > len(rows) {
		out.Truncated = true
	}
	return out, nil
}

func (s *session) bridgeBrowse(bq *browseQuery, page, size int) (any, error) {
	offset := (page - 1) * size
	limit := size
	if bq.Limit > 0 && (limit == 0 || offset+limit > bq.Limit) {
		limit = bq.Limit - offset
		if limit < 0 {
			limit = 0
		}
	}
	if limit == 0 && size == 0 && bq.Limit == 0 {
		limit = maxUnpagedRows
	}
	var r struct {
		Columns []string `json:"columns"`
		Rows    [][]any  `json:"rows"`
		Total   int      `json:"total"`
	}
	var err error
	if bq.filtered() {
		// The bridge evaluates the condition with QUERY BY SQL (4D, not tool4d).
		err = s.callBridge("filter", map[string]any{"table": bq.Table, "where": bq.Where, "orderBy": bq.OrderBy, "offset": offset, "limit": limit}, &r)
	} else {
		err = s.callBridge("select", map[string]any{"table": bq.Table, "order": bq.Order, "desc": bq.Desc, "offset": offset, "limit": limit}, &r)
	}
	if err != nil {
		return nil, err
	}
	total := r.Total
	if bq.Limit > 0 && total > bq.Limit {
		total = bq.Limit
	}
	out := &queryResult{Columns: r.Columns, Rows: r.Rows}
	if out.Rows == nil {
		out.Rows = [][]any{}
	}
	if size > 0 {
		out.Pagination = &paginate{Page: page, PageSize: size, TotalRows: total, HasMore: offset+len(r.Rows) < total}
	} else if total > len(r.Rows) {
		out.Truncated = true
	}
	return out, nil
}

func jsonRow(r []any) []any {
	out := make([]any, len(r))
	for i, v := range r {
		if b, ok := v.(*blob); ok {
			switch b.Type {
			case "VK_BLOB_OBJ":
				out[i] = fmt.Sprintf("<4D object, %d bytes; read it through ORDA>", len(b.Data))
			default:
				out[i] = blobWire(b.Data, sniff(b.Data))
			}
			continue
		}
		out[i] = v
	}
	return out
}

func sniff(b []byte) string {
	if len(b) == 0 {
		return "application/octet-stream"
	}
	return strings.Split(http.DetectContentType(b), ";")[0]
}

func blobWire(b []byte, mime string) string {
	return fmt.Sprintf("BLOB:%d:%s:%s", len(b), mime, base64.StdEncoding.EncodeToString(b))
}

// ---- writes ----

func (s *session) writable() error {
	if s.p.ReadOnly {
		return errors.New("this connection is read-only")
	}
	return nil
}

func (s *session) insert(table string, data map[string]any) (any, error) {
	if err := s.writable(); err != nil {
		return nil, err
	}
	if s.bridge != nil {
		if err := s.callBridge("insert", map[string]any{"table": table, "data": data}, nil); err == nil || !isUnreachable(err) {
			return nil, err
		}
	}
	cols, err := s.typeMap(table)
	if err != nil {
		return nil, err
	}
	if len(data) == 0 {
		return nil, invalidParams("data is empty")
	}
	var names, vals []string
	keys := make([]string, 0, len(data))
	for k := range data {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		lit, err := cols.literal(k, data[k])
		if err != nil {
			return nil, err
		}
		names = append(names, quoteIdent(k))
		vals = append(vals, lit)
	}
	_, err = s.query(fmt.Sprintf("INSERT INTO %s (%s) VALUES (%s)", quoteIdent(table), strings.Join(names, ", "), strings.Join(vals, ", ")))
	return nil, err
}

func (s *session) update(table, pkCol string, pkVal any, col string, val any) (any, error) {
	if err := s.writable(); err != nil {
		return nil, err
	}
	if s.bridge != nil {
		var r struct {
			Affected int `json:"affected"`
		}
		err := s.callBridge("update", map[string]any{"table": table, "pkColumn": pkCol, "pkValue": pkVal, "column": col, "value": val}, &r)
		if err == nil {
			return r.Affected, nil
		}
		if !isUnreachable(err) {
			return nil, err
		}
	}
	cols, err := s.typeMap(table)
	if err != nil {
		return nil, err
	}
	lit, err := cols.literal(col, val)
	if err != nil {
		return nil, err
	}
	key, err := cols.literal(pkCol, pkVal)
	if err != nil {
		return nil, err
	}
	res, err := s.query(fmt.Sprintf("UPDATE %s SET %s = %s WHERE %s = %s", quoteIdent(table), quoteIdent(col), lit, quoteIdent(pkCol), key))
	if err != nil {
		return nil, err
	}
	return res.Affected, nil
}

func (s *session) deleteRow(table, pkCol string, pkVal any) (any, error) {
	if err := s.writable(); err != nil {
		return nil, err
	}
	if s.bridge != nil {
		var r struct {
			Affected int `json:"affected"`
		}
		err := s.callBridge("delete", map[string]any{"table": table, "pkColumn": pkCol, "pkValue": pkVal}, &r)
		if err == nil {
			return r.Affected, nil
		}
		if !isUnreachable(err) {
			return nil, err
		}
	}
	cols, err := s.typeMap(table)
	if err != nil {
		return nil, err
	}
	key, err := cols.literal(pkCol, pkVal)
	if err != nil {
		return nil, err
	}
	res, err := s.query(fmt.Sprintf("DELETE FROM %s WHERE %s = %s", quoteIdent(table), quoteIdent(pkCol), key))
	if err != nil {
		return nil, err
	}
	return res.Affected, nil
}

func (s *session) blob(table, col string, pk map[string]any) ([]byte, string, error) {
	if len(pk) == 0 {
		return nil, "", invalidParams("pk_map is required")
	}
	if s.bridge != nil {
		var r struct {
			Mime   string `json:"mime"`
			Base64 string `json:"base64"`
		}
		err := s.callBridge("blob", map[string]any{"table": table, "column": col, "pk": pk}, &r)
		if err == nil {
			b, err := base64.StdEncoding.DecodeString(r.Base64)
			if r.Mime == "" || r.Mime == "application/octet-stream" {
				r.Mime = sniff(b)
			}
			return b, r.Mime, err
		}
		if !isUnreachable(err) {
			return nil, "", err
		}
	}
	cols, err := s.typeMap(table)
	if err != nil {
		return nil, "", err
	}
	if _, err := cols.code(col); err != nil {
		return nil, "", err
	}
	var where []string
	for k, v := range pk {
		lit, err := cols.literal(k, v)
		if err != nil {
			return nil, "", err
		}
		where = append(where, quoteIdent(k)+" = "+lit)
	}
	sort.Strings(where)
	res, err := s.query(fmt.Sprintf("SELECT %s FROM %s WHERE %s", quoteIdent(col), quoteIdent(table), strings.Join(where, " AND ")))
	if err != nil {
		return nil, "", err
	}
	if len(res.Rows) == 0 || res.Rows[0][0] == nil {
		return nil, "", errors.New("no value")
	}
	b, ok := res.Rows[0][0].(*blob)
	if !ok {
		return nil, "", errors.New("column is not binary")
	}
	return b.Data, sniff(b.Data), nil
}

// isUnreachable distinguishes "bridge not running" from a 4D-side refusal.
func isUnreachable(err error) bool {
	var be *bridgeCallError
	return !errors.As(err, &be)
}

// columnTypes maps a table's catalog column names to 4D type codes. The SQL
// the driver generates only uses names found here, so a table or column name
// supplied by the caller can never change the statement.
type columnTypes struct {
	table string
	codes map[string]int64
}

func (s *session) typeMap(table string) (*columnTypes, error) {
	if err := checkIdent("table", table); err != nil {
		return nil, err
	}
	cols, err := s.sqlColumns(table)
	if err != nil {
		return nil, err
	}
	m := &columnTypes{table: table, codes: map[string]int64{}}
	for _, c := range cols {
		m.codes[c.Name] = c.code
	}
	return m, nil
}

// code returns a column's type code, or an error naming an unknown column.
func (m *columnTypes) code(column string) (int64, error) {
	if err := checkIdent("column", column); err != nil {
		return 0, err
	}
	c, ok := m.codes[column]
	if !ok {
		return 0, fmt.Errorf("unknown column %q in table %q", column, m.table)
	}
	return c, nil
}

// literal checks the column and renders v as a 4D SQL literal of its type.
func (m *columnTypes) literal(column string, v any) (string, error) {
	code, err := m.code(column)
	if err != nil {
		return "", err
	}
	lit, err := sqlLiteral(v, code)
	if err != nil {
		return "", fmt.Errorf("%s: %w", column, err)
	}
	return lit, nil
}

// checkIdent rejects names that cannot be written as a [bracketed] 4D SQL
// identifier: 4D SQL has no escape for "]".
func checkIdent(kind, name string) error {
	if name == "" || strings.ContainsAny(name, "]\x00\r\n") {
		return fmt.Errorf("invalid %s name %q", kind, name)
	}
	return nil
}

var numeric = regexp.MustCompile(`^-?\d+(\.\d+)?([eE][-+]?\d+)?$`)
var isoDate = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}`)
var isoTime = regexp.MustCompile(`^-?\d{1,}:\d{2}(:\d{2}(\.\d{1,3})?)?$`)

// sqlLiteral renders a JSON value from Tabularis as a 4D SQL literal for a
// column of the given 4D type code (0 when unknown).
func sqlLiteral(v any, code int64) (string, error) {
	if v == nil {
		return "NULL", nil
	}
	str := fmt.Sprint(v)
	switch code {
	case 1:
		switch x := v.(type) {
		case bool:
			if x {
				return "TRUE", nil
			}
			return "FALSE", nil
		case float64:
			if x != 0 {
				return "TRUE", nil
			}
			return "FALSE", nil
		}
		switch strings.ToLower(strings.TrimSpace(str)) {
		case "true", "1", "yes", "y", "t":
			return "TRUE", nil
		case "false", "0", "no", "n", "f", "":
			return "FALSE", nil
		}
		return "", fmt.Errorf("%q is not a boolean", str)
	case 3, 4, 5, 6, 7:
		if f, ok := v.(float64); ok {
			return strconv.FormatFloat(f, 'f', -1, 64), nil
		}
		str = strings.TrimSpace(str)
		if !numeric.MatchString(str) {
			return "", fmt.Errorf("%q is not a number", str)
		}
		return str, nil
	case 8:
		if !isoDate.MatchString(str) {
			return "", fmt.Errorf("%q is not a YYYY-MM-DD date", str)
		}
		return quoteString(str[:10]), nil
	case 9:
		if !isoTime.MatchString(str) {
			return "", fmt.Errorf("%q is not a HH:MM:SS time", str)
		}
		return quoteString(str), nil
	case 12, 18:
		if strings.HasPrefix(str, "BLOB:") {
			parts := strings.SplitN(str, ":", 4)
			if len(parts) == 4 {
				b, err := base64.StdEncoding.DecodeString(parts[3])
				if err != nil {
					return "", err
				}
				return "X'" + strings.ToUpper(hex.EncodeToString(b)) + "'", nil
			}
		}
		return "", errors.New("binary values must use the BLOB:<size>:<mime>:<base64> format")
	case 21:
		return "", errors.New("4D Object fields cannot be written through SQL; configure the 4D bridge")
	}
	switch x := v.(type) {
	case bool:
		if x {
			return "TRUE", nil
		}
		return "FALSE", nil
	case float64:
		return strconv.FormatFloat(x, 'f', -1, 64), nil
	}
	return quoteString(str), nil
}

// restoreCase maps the upper-cased aliases 4D reports for unquoted column
// references back to the catalog spelling, when that spelling is unambiguous.
func (s *session) restoreCase(cols []string) []string {
	need := false
	for _, c := range cols {
		if c != strings.ToLower(c) && c == strings.ToUpper(c) {
			need = true
		}
	}
	if !need {
		return cols
	}
	names := s.d.columnNames(s)
	out := make([]string, len(cols))
	for i, c := range cols {
		out[i] = c
		if c == strings.ToUpper(c) {
			if n, ok := names[c]; ok && n != "" {
				out[i] = n
			}
		}
	}
	return out
}
