package main

// Plugin mode: Tabularis starts the executable with no arguments and speaks
// JSON-RPC 2.0 over stdin/stdout, one message per line.

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"sync"
	"time"
)

type rpcRequest struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

func (e *rpcError) Error() string { return e.Message }

func methodNotFound(m string) error {
	return &rpcError{Code: -32601, Message: "Method not found: " + m}
}

func invalidParams(msg string) error { return &rpcError{Code: -32602, Message: msg} }

// ConnectionParams as sent by Tabularis (only the fields we use).
type connParams struct {
	Driver           string         `json:"driver"`
	Host             string         `json:"host"`
	Port             int            `json:"port"`
	Username         string         `json:"username"`
	Password         string         `json:"password"`
	Database         any            `json:"database"`
	ConnectTimeout   int            `json:"connect_timeout_secs"`
	QueryTimeoutSecs int            `json:"query_timeout_secs"`
	ReadOnly         bool           `json:"read_only"`
	SSLMode          string         `json:"ssl_mode"`
	SSLCA            string         `json:"ssl_ca"`
	SSLCert          string         `json:"ssl_cert"`
	SSLKey           string         `json:"ssl_key"`
	Extra            map[string]any `json:"extra"`
}

func (p connParams) tls() tlsSettings {
	return tlsSettings{Mode: p.SSLMode, CA: p.SSLCA, Cert: p.SSLCert, Key: p.SSLKey}
}

type driver struct {
	outMu    sync.Mutex
	out      io.Writer
	settings struct {
		sync.RWMutex
		bridgeURL   string
		bridgeToken string
		noSQL       bool
	}
	poolMu sync.Mutex
	pool   map[string]*sqlConn

	namesMu sync.Mutex
	names   map[string]string // upper-case column name -> catalog spelling ("" if ambiguous)
	namesAt time.Time
}

// columnNames returns a cached upper-case -> catalog spelling map of every
// column in the database.
func (d *driver) columnNames(s *session) map[string]string {
	d.namesMu.Lock()
	defer d.namesMu.Unlock()
	if d.names != nil && time.Since(d.namesAt) < time.Minute {
		return d.names
	}
	m := map[string]string{}
	if res, err := s.query("SELECT COLUMN_NAME FROM _USER_COLUMNS"); err == nil {
		for _, r := range res.Rows {
			n := asString(r[0])
			u := strings.ToUpper(n)
			if prev, ok := m[u]; ok && prev != n {
				m[u] = ""
			} else {
				m[u] = n
			}
		}
	}
	d.names, d.namesAt = m, time.Now()
	return m
}

func runPlugin(in io.Reader, out io.Writer) int {
	d := &driver{out: out, pool: map[string]*sqlConn{}}
	r := bufio.NewReaderSize(in, 1<<20)
	var wg sync.WaitGroup
	for {
		line, err := readLine(r)
		if err != nil {
			break
		}
		if len(strings.TrimSpace(string(line))) == 0 {
			continue
		}
		var req rpcRequest
		if err := json.Unmarshal(line, &req); err != nil {
			d.reply(json.RawMessage("null"), nil, &rpcError{Code: -32700, Message: "Parse error"})
			continue
		}
		if len(req.ID) == 0 {
			continue // notifications such as "cancel": nothing to answer
		}
		handle := func(req rpcRequest) {
			defer func() {
				if p := recover(); p != nil {
					d.reply(req.ID, nil, &rpcError{Code: -32603, Message: fmt.Sprint("internal error: ", p)})
				}
			}()
			res, err := d.dispatch(req.Method, req.Params)
			d.reply(req.ID, res, err)
		}
		if req.Method == "initialize" {
			// Settings must be in place before any later request runs.
			wg.Wait()
			handle(req)
			continue
		}
		wg.Add(1)
		go func(req rpcRequest) {
			defer wg.Done()
			handle(req)
		}(req)
	}
	wg.Wait()
	d.poolMu.Lock()
	for _, c := range d.pool {
		c.Close()
	}
	d.poolMu.Unlock()
	return 0
}

func (d *driver) reply(id json.RawMessage, result any, err error) {
	msg := map[string]any{"jsonrpc": "2.0", "id": id}
	if err != nil {
		var re *rpcError
		if !errors.As(err, &re) {
			re = &rpcError{Code: -32603, Message: err.Error()}
		}
		msg["error"] = re
	} else {
		msg["result"] = result
	}
	b, mErr := json.Marshal(msg)
	if mErr != nil {
		b, _ = json.Marshal(map[string]any{"jsonrpc": "2.0", "id": id, "error": rpcError{-32603, mErr.Error()}})
	}
	d.outMu.Lock()
	defer d.outMu.Unlock()
	_, _ = d.out.Write(append(b, '\n'))
}

type common struct {
	Params connParams `json:"params"`
	Schema *string    `json:"schema"`
	Table  string     `json:"table"`
	View   string     `json:"view"`
}

func (d *driver) dispatch(method string, raw json.RawMessage) (any, error) {
	if method == "initialize" {
		var p struct {
			Settings map[string]any `json:"settings"`
		}
		_ = json.Unmarshal(raw, &p)
		d.settings.Lock()
		d.settings.bridgeURL, _ = p.Settings["bridge_url"].(string)
		d.settings.bridgeToken, _ = p.Settings["bridge_token"].(string)
		d.settings.bridgeURL = strings.TrimRight(strings.TrimSpace(d.settings.bridgeURL), "/")
		if v, ok := p.Settings["use_sql_server"].(bool); ok {
			d.settings.noSQL = !v
		}
		d.settings.Unlock()
		return nil, nil
	}
	var c common
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &c); err != nil {
			return nil, invalidParams(err.Error())
		}
	}
	s := d.session(c.Params)
	switch method {
	case "test_connection":
		return s.test()
	case "ping":
		return s.ping()
	case "get_databases":
		return s.databases()
	case "get_schemas":
		return []string{}, nil
	case "get_tables":
		return s.tables()
	case "get_columns":
		return s.columns(c.Table)
	case "get_foreign_keys":
		return s.foreignKeys(c.Table)
	case "get_indexes":
		return s.indexes(c.Table)
	case "get_views":
		return s.views()
	case "get_view_columns":
		return s.viewColumns(c.View)
	case "get_view_definition":
		return "", nil
	case "get_routines", "get_triggers", "get_materialized_views":
		return []any{}, nil
	case "execute_query":
		var p struct {
			Query string `json:"query"`
			Limit *int   `json:"limit"`
			Page  *int   `json:"page"`
		}
		_ = json.Unmarshal(raw, &p)
		return s.executeQuery(p.Query, p.Limit, p.Page)
	case "insert_record":
		var p struct {
			Data map[string]any `json:"data"`
		}
		_ = json.Unmarshal(raw, &p)
		return s.insert(c.Table, p.Data)
	case "update_record":
		var p struct {
			PKCol  string `json:"pk_col"`
			PKVal  any    `json:"pk_val"`
			Col    string `json:"col_name"`
			NewVal any    `json:"new_val"`
		}
		_ = json.Unmarshal(raw, &p)
		return s.update(c.Table, p.PKCol, p.PKVal, p.Col, p.NewVal)
	case "delete_record":
		var p struct {
			PKCol string `json:"pk_col"`
			PKVal any    `json:"pk_val"`
		}
		_ = json.Unmarshal(raw, &p)
		return s.deleteRow(c.Table, p.PKCol, p.PKVal)
	case "fetch_blob_as_data_url", "save_blob_to_file":
		var p struct {
			Col      string         `json:"col_name"`
			PKMap    map[string]any `json:"pk_map"`
			FilePath string         `json:"file_path"`
		}
		_ = json.Unmarshal(raw, &p)
		data, mime, err := s.blob(c.Table, p.Col, p.PKMap)
		if err != nil {
			return nil, err
		}
		if method == "save_blob_to_file" {
			if p.FilePath == "" {
				return nil, invalidParams("file_path is required")
			}
			return nil, os.WriteFile(p.FilePath, data, 0o600)
		}
		return blobWire(data, mime), nil
	case "get_schema_snapshot":
		return s.snapshot()
	case "get_all_columns_batch", "get_all_foreign_keys_batch":
		var p struct {
			Tables []string `json:"tables"`
		}
		_ = json.Unmarshal(raw, &p)
		out := map[string]any{}
		for _, t := range p.Tables {
			var v any
			var err error
			if method == "get_all_columns_batch" {
				v, err = s.columns(t)
			} else {
				v, err = s.foreignKeys(t)
			}
			if err != nil {
				return nil, err
			}
			out[t] = v
		}
		return out, nil
	}
	return nil, methodNotFound(method)
}

// session binds one request to its connection settings.
type session struct {
	d      *driver
	p      connParams
	bridge *bridgeClient
	noSQL  bool
}

func (d *driver) session(p connParams) *session {
	s := &session{d: d, p: p}
	d.settings.RLock()
	url, tok := d.settings.bridgeURL, d.settings.bridgeToken
	s.noSQL = d.settings.noSQL
	d.settings.RUnlock()
	// Per-connection overrides (connection string extras) win over settings.
	if v, ok := p.Extra["bridge_url"].(string); ok && v != "" {
		url = strings.TrimRight(v, "/")
	}
	if v, ok := p.Extra["bridge_token"].(string); ok && v != "" {
		tok = v
	}
	if url != "" {
		s.bridge = &bridgeClient{url: url, token: tok, http: httpClient}
	}
	return s
}

func (s *session) ctx() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), bridgeReqTimeout)
}

func (s *session) callBridge(method string, params any, out any) error {
	if s.bridge == nil {
		return errors.New("no 4D bridge configured")
	}
	ctx, cancel := s.ctx()
	defer cancel()
	return s.bridge.call(ctx, method, params, out)
}

func (s *session) sqlEnabled() bool { return !s.noSQL }

func (s *session) connectTimeout() time.Duration {
	if s.p.ConnectTimeout > 0 {
		return time.Duration(s.p.ConnectTimeout) * time.Second
	}
	return 10 * time.Second
}

func (s *session) deadline() time.Time {
	if s.p.QueryTimeoutSecs > 0 {
		return time.Now().Add(time.Duration(s.p.QueryTimeoutSecs) * time.Second)
	}
	return time.Now().Add(30 * time.Minute)
}

// sql returns a live pooled session for these credentials.
func (s *session) sql() (*sqlConn, error) {
	if !s.sqlEnabled() {
		return nil, errors.New("4D SQL server not configured")
	}
	port := s.p.Port
	if port == 0 && s.bridge != nil {
		var info struct {
			SQLPort int `json:"sqlPort"`
		}
		if s.callBridge("info", map[string]any{}, &info) == nil && info.SQLPort > 0 {
			port = info.SQLPort
		}
	}
	key := fmt.Sprintf("%s|%d|%s|%s|%s", s.p.Host, port, s.p.Username, s.p.Password, s.p.tls().key())
	s.d.poolMu.Lock()
	defer s.d.poolMu.Unlock()
	if c := s.d.pool[key]; c != nil && c.alive() {
		return c, nil
	}
	c, err := dialSQL(s.p.Host, port, s.p.Username, s.p.Password, s.connectTimeout(), s.p.tls())
	if err != nil {
		return nil, fmt.Errorf("4D SQL server %s:%d: %w", hostOr(s.p.Host), portOr(port), err)
	}
	s.d.pool[key] = c
	return c, nil
}

func hostOr(h string) string {
	if h == "" {
		return "127.0.0.1"
	}
	return h
}

func portOr(p int) int {
	if p == 0 {
		return 19812
	}
	return p
}

// query runs a metadata statement and returns all rows.
func (s *session) query(q string) (*sqlResult, error) {
	c, err := s.sql()
	if err != nil {
		return nil, err
	}
	res, err := c.exec(q, 100000, s.deadline())
	if err != nil {
		return nil, err
	}
	c.closeStatement(res.StatementID)
	return res, nil
}

// test is Tabularis's "Test connection". When the SQL server is enabled it
// must work: the bridge cannot stand in for it there, since queries would
// fail even though tables still list through the bridge. The bridge is
// optional while SQL works, because its URL is a plugin-wide setting that
// need not apply to every 4D connection; with SQL disabled it must work.
func (s *session) test() (any, error) {
	bridgeInfo := func() error { return s.callBridge("info", map[string]any{}, nil) }
	if s.sqlEnabled() {
		if _, err := s.query("SELECT COUNT(*) FROM _USER_SCHEMAS"); err != nil {
			msg := err.Error()
			var bridgeErr error
			if s.bridge != nil {
				bridgeErr = bridgeInfo()
			}
			switch {
			case s.bridge == nil:
			case bridgeErr == nil:
				msg += " (the 4D bridge answers, but SQL queries need the SQL server; " +
					"turn off \"Use the 4D SQL server\" to work through the bridge only)"
			default:
				msg += "; 4D bridge: " + bridgeErr.Error()
			}
			return nil, errors.New(msg)
		}
		return map[string]any{"success": true}, nil
	}
	if s.bridge == nil {
		return nil, errors.New("neither the 4D SQL server nor the 4D bridge is configured")
	}
	if err := bridgeInfo(); err != nil {
		return nil, fmt.Errorf("4D bridge: %w", err)
	}
	return map[string]any{"success": true}, nil
}

func (s *session) ping() (any, error) {
	if s.sqlEnabled() {
		if _, err := s.sql(); err == nil {
			return nil, nil
		}
	}
	_, err := s.test()
	return nil, err
}

func (s *session) databases() (any, error) {
	if s.bridge != nil {
		var info struct {
			Database string `json:"database"`
		}
		if s.callBridge("info", map[string]any{}, &info) == nil && info.Database != "" {
			return []string{info.Database}, nil
		}
	}
	return []string{"4D"}, nil
}

// preferSQL reports whether catalog reads should go to the SQL server.
func (s *session) preferSQL() bool {
	if !s.sqlEnabled() {
		return false
	}
	if s.bridge == nil {
		return true
	}
	_, err := s.sql()
	return err == nil
}
