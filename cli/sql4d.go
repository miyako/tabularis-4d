package main

// Client for the 4D SQL server network protocol (the protocol 4D's ODBC
// driver uses, TCP port 19812 by default). Written from observing a live
// 4D 21 server; see docs/sql-protocol.md for the observed wire format.
//
// Requests are text: "<id> COMMAND\r\n" followed by "Header:value\r\n" lines
// and a blank line. Responses start with "<id> OK" or "<id> ERROR", headers,
// a blank line, and for result sets a binary row stream whose length is only
// known by decoding it.

import (
	"bufio"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
	"net"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf16"
)

const maxCell = 64 << 20 // refuse single values above 64 MiB

type sqlError struct {
	Code        string
	Component   string
	Description string
}

func (e *sqlError) Error() string {
	return fmt.Sprintf("4D SQL error %s: %s", e.Code, e.Description)
}

type sqlConn struct {
	mu   sync.Mutex
	conn net.Conn
	r    *bufio.Reader
	seq  int
}

type header struct{ k, v string }

type sqlResult struct {
	Kind        string // "Result-Set", "Update-Count" or other
	StatementID string
	Columns     []string
	Types       []string
	Updatable   bool
	RowCount    int
	Rows        [][]any
	Affected    int64
}

func b64(s string) string { return base64.StdEncoding.EncodeToString([]byte(s)) }

// dialSQL opens a session. timeout bounds connect and login.
func dialSQL(host string, port int, user, password string, timeout time.Duration, sec tlsSettings) (*sqlConn, error) {
	if host == "" {
		host = "127.0.0.1"
	}
	if port == 0 {
		port = 19812
	}
	cfg, mode, err := sec.config(host)
	if err != nil {
		return nil, err
	}
	addr := net.JoinHostPort(host, strconv.Itoa(port))
	if _, plain := plainServers.Load(addr); plain && mode == tlsPrefer {
		cfg = nil // preferred, and this server already declined TLS
	}
	c, err := net.DialTimeout("tcp", addr, timeout)
	if err != nil {
		return nil, err
	}
	if cfg != nil {
		tc := tls.Client(c, cfg)
		// A plain-TCP 4D SQL server does not reject a TLS handshake, it just
		// waits; cap how long "preferred" waits before falling back.
		wait := timeout
		if mode == tlsPrefer && wait > preferredTLSWait {
			wait = preferredTLSWait
		}
		_ = tc.SetDeadline(time.Now().Add(wait))
		if err = tc.Handshake(); err == nil {
			c = tc
		} else {
			c.Close()
			if mode != tlsPrefer {
				var ne net.Error
				if errors.As(err, &ne) && ne.Timeout() {
					return nil, fmt.Errorf("TLS (ssl_mode %s): the server did not answer the TLS handshake; "+
						"is Enable TLS on in 4D's SQL settings? (%w)", sec.Mode, err)
				}
				return nil, fmt.Errorf("TLS (ssl_mode %s): %w", sec.Mode, err)
			}
			plainServers.Store(addr, true)
			if c, err = net.DialTimeout("tcp", addr, timeout); err != nil {
				return nil, err
			}
		}
	}
	s := &sqlConn{conn: c, r: bufio.NewReaderSize(c, 64<<10)}
	_ = c.SetDeadline(time.Now().Add(timeout))
	_, _, err = s.request("LOGIN", []header{
		{"USER-NAME-BASE64", b64(user)},
		{"USER-PASSWORD-BASE64", b64(password)},
		{"REPLY-WITH-BASE64-TEXT", "Y"},
		{"PROTOCOL-VERSION", "13.0"},
	})
	if err != nil {
		c.Close()
		if _, isTLS := c.(*tls.Conn); !isTLS && (errors.Is(err, io.EOF) || errors.Is(err, syscall.ECONNRESET)) {
			return nil, fmt.Errorf("%w; the server closed the connection: if Enable TLS is on in 4D's SQL "+
				"settings, set the connection's SSL mode", err)
		}
		return nil, err
	}
	_ = c.SetDeadline(time.Time{})
	return s, nil
}

// preferredTLSWait bounds the TLS attempt of ssl_mode "preferred".
var preferredTLSWait = 3 * time.Second

// plainServers remembers addresses that declined TLS under "preferred", so
// only the first connection to them waits for the handshake.
var plainServers sync.Map

func (s *sqlConn) Close() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.conn == nil {
		return
	}
	_ = s.conn.SetDeadline(time.Now().Add(2 * time.Second))
	_, _, _ = s.request("LOGOUT", nil)
	s.conn.Close()
	s.conn = nil
}

// request sends one command and reads its status line and headers.
// The caller must hold s.mu (or be the only user, as in dialSQL).
func (s *sqlConn) request(cmd string, hs []header) (string, map[string]string, error) {
	if s.conn == nil {
		return "", nil, errors.New("connection closed")
	}
	s.seq++
	var b strings.Builder
	fmt.Fprintf(&b, "%d %s\r\n", s.seq, cmd)
	for _, h := range hs {
		b.WriteString(h.k)
		b.WriteByte(':')
		b.WriteString(h.v)
		b.WriteString("\r\n")
	}
	b.WriteString("\r\n")
	if _, err := io.WriteString(s.conn, b.String()); err != nil {
		return "", nil, err
	}
	first, err := s.line()
	if err != nil {
		return "", nil, err
	}
	fields := strings.Fields(first)
	if len(fields) < 2 {
		return "", nil, fmt.Errorf("malformed 4D SQL reply %q", first)
	}
	m := map[string]string{}
	for {
		l, err := s.line()
		if err != nil {
			return "", nil, err
		}
		if l == "" {
			break
		}
		k, v, _ := strings.Cut(l, ":")
		m[strings.ToLower(strings.TrimSpace(k))] = strings.TrimSpace(v)
	}
	if fields[1] != "OK" {
		return fields[1], m, &sqlError{Code: m["error-code"], Component: m["error-component-code"], Description: m["error-description"]}
	}
	return fields[1], m, nil
}

func (s *sqlConn) line() (string, error) {
	l, err := s.r.ReadString('\n')
	if err != nil {
		return "", err
	}
	return strings.TrimRight(l, "\r\n"), nil
}

// broken marks the session unusable after a framing failure.
func (s *sqlConn) broken() {
	if s.conn != nil {
		s.conn.Close()
		s.conn = nil
	}
}

func (s *sqlConn) alive() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.conn != nil
}

// exec runs one statement and returns at most firstPage rows.
func (s *sqlConn) exec(query string, firstPage int, deadline time.Time) (*sqlResult, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.conn == nil {
		return nil, errors.New("connection closed")
	}
	_ = s.conn.SetDeadline(deadline)
	defer func() {
		if s.conn != nil {
			_ = s.conn.SetDeadline(time.Time{})
		}
	}()
	if firstPage <= 0 {
		firstPage = 1
	}
	_, h, err := s.request("EXECUTE-STATEMENT", []header{
		{"STATEMENT-BASE64", b64(query)},
		{"OUTPUT-MODE", "RELEASE"},
		{"FIRST-PAGE-SIZE", strconv.Itoa(firstPage)},
	})
	if err != nil {
		var se *sqlError
		if !errors.As(err, &se) {
			s.broken()
		}
		return nil, err
	}
	res := &sqlResult{Kind: h["result-type"], StatementID: h["statement-id"]}
	res.Types = strings.Fields(h["column-types"])
	res.RowCount, _ = strconv.Atoi(h["row-count"])
	sent, _ := strconv.Atoi(h["row-count-sent"])
	switch res.Kind {
	case "Update-Count":
		// The count arrives as a bare little-endian int64 per row sent.
		for i := 0; i < sent; i++ {
			var v int64
			if err := binary.Read(s.r, binary.LittleEndian, &v); err != nil {
				s.broken()
				return nil, err
			}
			res.Affected += v
		}
		return res, nil
	case "Result-Set":
	default:
		return res, nil
	}
	if a := h["column-aliases-base64"]; a != "" {
		raw, err := base64.StdEncoding.DecodeString(a)
		if err != nil {
			s.broken()
			return nil, fmt.Errorf("column aliases: %w", err)
		}
		res.Columns = parseAliases(string(raw), len(res.Types))
	}
	for _, u := range strings.Fields(h["column-updateability"]) {
		if u == "Y" {
			res.Updatable = true
		}
	}
	rows, err := s.readRows(sent, res.Types, res.Updatable)
	if err != nil {
		s.broken()
		return nil, err
	}
	res.Rows = rows
	return res, nil
}

// fetch reads rows [first,last] (0-based, inclusive) of an open statement.
func (s *sqlConn) fetch(res *sqlResult, first, last int, deadline time.Time) ([][]any, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.conn == nil {
		return nil, errors.New("connection closed")
	}
	_ = s.conn.SetDeadline(deadline)
	defer func() {
		if s.conn != nil {
			_ = s.conn.SetDeadline(time.Time{})
		}
	}()
	_, h, err := s.request("FETCH-RESULT", []header{
		{"STATEMENT-ID", res.StatementID},
		{"COMMAND-INDEX", "000"},
		{"FIRST-ROW-INDEX", strconv.Itoa(first)},
		{"LAST-ROW-INDEX", strconv.Itoa(last)},
		{"OUTPUT-MODE", "RELEASE"},
	})
	if err != nil {
		var se *sqlError
		if !errors.As(err, &se) {
			s.broken()
		}
		return nil, err
	}
	n := last - first + 1
	if v, ok := h["row-count-sent"]; ok {
		n, _ = strconv.Atoi(v)
	}
	rows, err := s.readRows(n, res.Types, res.Updatable)
	if err != nil {
		s.broken()
	}
	return rows, err
}

func (s *sqlConn) closeStatement(id string) {
	if id == "" {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.conn == nil {
		return
	}
	_ = s.conn.SetDeadline(time.Now().Add(5 * time.Second))
	_, _, err := s.request("CLOSE-STATEMENT", []header{{"STATEMENT-ID", id}})
	var se *sqlError
	if err != nil && !errors.As(err, &se) {
		s.broken()
	}
	if s.conn != nil {
		_ = s.conn.SetDeadline(time.Time{})
	}
}

// parseAliases splits "[ID] [name] <expression> " into names.
func parseAliases(raw string, n int) []string {
	var out []string
	for i := 0; i < len(raw); {
		switch raw[i] {
		case '[':
			end := strings.Index(raw[i:], "] ")
			if end < 0 {
				end = strings.LastIndex(raw[i:], "]")
			}
			if end < 0 {
				out = append(out, raw[i+1:])
				i = len(raw)
				continue
			}
			out = append(out, raw[i+1:i+end])
			i += end + 1
		case '<':
			end := strings.IndexByte(raw[i:], '>')
			if end < 0 {
				end = len(raw) - i - 1
			}
			out = append(out, strings.Trim(raw[i:i+end+1], "<>"))
			i += end + 1
		default:
			i++
		}
	}
	for len(out) < n {
		out = append(out, fmt.Sprintf("column%d", len(out)+1))
	}
	// Make duplicate names unique so the result maps cleanly to objects.
	seen := map[string]int{}
	for i, c := range out {
		if k := seen[c]; k > 0 {
			out[i] = fmt.Sprintf("%s_%d", c, k+1)
		}
		seen[c]++
	}
	return out[:n]
}

func (s *sqlConn) readRows(n int, types []string, updatable bool) ([][]any, error) {
	rows := make([][]any, 0, n)
	for i := 0; i < n; i++ {
		if updatable {
			var hdr [5]byte // status byte + int32 record number
			if _, err := io.ReadFull(s.r, hdr[:]); err != nil {
				return nil, err
			}
		}
		row := make([]any, len(types))
		for j, t := range types {
			v, err := s.readCell(t)
			if err != nil {
				return nil, fmt.Errorf("row %d column %d (%s): %w", i+1, j+1, t, err)
			}
			row[j] = v
		}
		rows = append(rows, row)
	}
	return rows, nil
}

func (s *sqlConn) readCell(t string) (any, error) {
	status, err := s.r.ReadByte()
	if err != nil {
		return nil, err
	}
	switch status {
	case '0':
		return nil, nil
	case '1':
	case '2':
		var code int32
		if err := binary.Read(s.r, binary.LittleEndian, &code); err != nil {
			return nil, err
		}
		return nil, fmt.Errorf("server reported cell error %d", code)
	default:
		return nil, fmt.Errorf("unexpected cell status 0x%02x", status)
	}
	le := binary.LittleEndian
	fixed := func(n int) ([]byte, error) {
		b := make([]byte, n)
		_, err := io.ReadFull(s.r, b)
		return b, err
	}
	switch t {
	case "VK_BOOLEAN":
		b, err := fixed(2)
		if err != nil {
			return nil, err
		}
		return le.Uint16(b) != 0, nil
	case "VK_BYTE", "VK_WORD":
		b, err := fixed(2)
		if err != nil {
			return nil, err
		}
		return int64(int16(le.Uint16(b))), nil
	case "VK_LONG":
		b, err := fixed(4)
		if err != nil {
			return nil, err
		}
		return int64(int32(le.Uint32(b))), nil
	case "VK_LONG8":
		b, err := fixed(8)
		if err != nil {
			return nil, err
		}
		return int64(le.Uint64(b)), nil
	case "VK_REAL":
		b, err := fixed(8)
		if err != nil {
			return nil, err
		}
		f := math.Float64frombits(le.Uint64(b))
		if math.IsNaN(f) || math.IsInf(f, 0) {
			return nil, nil
		}
		return f, nil
	case "VK_FLOAT":
		// exponent int32, sign byte, mantissa length int32, mantissa bytes
		b, err := fixed(9)
		if err != nil {
			return nil, err
		}
		size := int32(le.Uint32(b[5:9]))
		if size < 0 || size > maxCell {
			return nil, fmt.Errorf("bad float length %d", size)
		}
		if _, err := fixed(int(size)); err != nil {
			return nil, err
		}
		return "<float>", nil
	case "VK_TIMESTAMP", "VK_TIME":
		b, err := fixed(8)
		if err != nil {
			return nil, err
		}
		y, mo, d, ms := int(le.Uint16(b[0:2])), int(b[2]), int(b[3]), int(le.Uint32(b[4:8]))
		if y == 0 && mo == 0 && d == 0 {
			if ms == 0 {
				return nil, nil
			}
			return fmtDuration(int64(ms)), nil
		}
		if ms == 0 {
			return fmt.Sprintf("%04d-%02d-%02d", y, mo, d), nil
		}
		return fmt.Sprintf("%04d-%02d-%02dT%s", y, mo, d, fmtDuration(int64(ms))), nil
	case "VK_DURATION":
		b, err := fixed(8)
		if err != nil {
			return nil, err
		}
		return fmtDuration(int64(le.Uint64(b))), nil
	case "VK_STRING", "VK_TEXT":
		b, err := fixed(4)
		if err != nil {
			return nil, err
		}
		n := int32(le.Uint32(b))
		if n < 0 { // UTF-16LE, -n code units
			n = -n
			if int64(n)*2 > maxCell {
				return nil, fmt.Errorf("string too long")
			}
			raw, err := fixed(int(n) * 2)
			if err != nil {
				return nil, err
			}
			u := make([]uint16, n)
			for i := range u {
				u[i] = le.Uint16(raw[2*i:])
			}
			return string(utf16.Decode(u)), nil
		}
		if n > maxCell {
			return nil, fmt.Errorf("string too long")
		}
		raw, err := fixed(int(n))
		if err != nil {
			return nil, err
		}
		return string(raw), nil
	case "VK_BLOB", "VK_BLOB_OBJ", "VK_IMAGE":
		b, err := fixed(4)
		if err != nil {
			return nil, err
		}
		n := int32(le.Uint32(b))
		if n < 0 || n > maxCell {
			return nil, fmt.Errorf("bad blob length %d", n)
		}
		raw, err := fixed(int(n))
		if err != nil {
			return nil, err
		}
		return blobValue(t, raw), nil
	}
	return nil, fmt.Errorf("unsupported 4D SQL type %s", t)
}

type blob struct {
	Type string
	Data []byte
}

func blobValue(t string, b []byte) any { return &blob{Type: t, Data: b} }

func fmtDuration(ms int64) string {
	neg := ms < 0
	if neg {
		ms = -ms
	}
	h, m, sec, rest := ms/3600000, ms/60000%60, ms/1000%60, ms%1000
	out := fmt.Sprintf("%02d:%02d:%02d", h, m, sec)
	if rest != 0 {
		out += fmt.Sprintf(".%03d", rest)
	}
	if neg {
		out = "-" + out
	}
	return out
}
