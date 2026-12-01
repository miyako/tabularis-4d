package main

// Bridge mode: started by the 4D component through 4D.SystemWorker.
//
//	tabularis-4d bridge --listen 127.0.0.1:19813 [--allow-remote]
//
// The component writes newline-delimited JSON to stdin and reads it from
// stdout (protocol 1):
//
//	4D  -> CLI  {"kind":"hello","protocol":1,"token":"..."}        first line
//	CLI -> 4D   {"kind":"ready","protocol":1,"port":19813}
//	CLI -> 4D   {"kind":"request","id":"7","method":"tables","params":{...}}
//	4D  -> CLI  {"kind":"response","id":"7","result":...}
//	4D  -> CLI  {"kind":"response","id":"7","error":{"code":"...","message":"..."}}
//
// HTTP clients (the Tabularis driver) call POST /v1/rpc with
// "Authorization: Bearer <token>" and {"method":...,"params":...}.
// The bridge exits when stdin reaches EOF.

import (
	"bufio"
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

const (
	bridgeProtocol   = 1
	maxBridgeBody    = 64 << 20
	maxBridgeLine    = 128 << 20
	bridgeReqTimeout = 120 * time.Second
)

type bridgeMsg struct {
	Kind     string          `json:"kind"`
	Protocol int             `json:"protocol,omitempty"`
	Token    string          `json:"token,omitempty"`
	ID       string          `json:"id,omitempty"`
	Method   string          `json:"method,omitempty"`
	Params   json.RawMessage `json:"params,omitempty"`
	Result   json.RawMessage `json:"result,omitempty"`
	Error    *rpcErrorBody   `json:"error,omitempty"`
	Port     int             `json:"port,omitempty"`
	Message  string          `json:"message,omitempty"`
}

type rpcErrorBody struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type bridge struct {
	token   string
	out     *json.Encoder
	outMu   sync.Mutex
	seq     atomic.Uint64
	mu      sync.Mutex
	pending map[string]chan bridgeMsg
}

func (b *bridge) emit(m bridgeMsg) error {
	b.outMu.Lock()
	defer b.outMu.Unlock()
	return b.out.Encode(m)
}

func runBridge(args []string) int {
	fs := flag.NewFlagSet("bridge", flag.ContinueOnError)
	listen := fs.String("listen", "127.0.0.1:0", "address to listen on")
	allowRemote := fs.Bool("allow-remote", false, "permit a non-loopback listen address (plain HTTP)")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	host, _, err := net.SplitHostPort(*listen)
	if err != nil {
		fmt.Fprintln(os.Stderr, `{"protocol":1,"error":{"code":"invalid_arguments","message":"invalid --listen address"}}`)
		return 2
	}
	if ip := net.ParseIP(host); (ip == nil || !ip.IsLoopback()) && host != "localhost" && !*allowRemote {
		fmt.Fprintln(os.Stderr, `{"protocol":1,"error":{"code":"invalid_arguments","message":"refusing a non-loopback --listen address without --allow-remote"}}`)
		return 2
	}

	in := bufio.NewReaderSize(os.Stdin, 1<<20)
	b := &bridge{out: json.NewEncoder(os.Stdout), pending: map[string]chan bridgeMsg{}}
	b.out.SetEscapeHTML(false)

	first, err := readLine(in)
	if err != nil {
		fmt.Fprintln(os.Stderr, "no hello from 4D:", err)
		return 1
	}
	var hello bridgeMsg
	if err := json.Unmarshal(first, &hello); err != nil || hello.Kind != "hello" || hello.Protocol != bridgeProtocol {
		_ = b.emit(bridgeMsg{Kind: "failed", Message: "expected hello with protocol 1"})
		return 1
	}
	if len(hello.Token) < 16 {
		_ = b.emit(bridgeMsg{Kind: "failed", Message: "token must be at least 16 characters"})
		return 1
	}
	b.token = hello.Token

	ln, err := net.Listen("tcp", *listen)
	if err != nil {
		_ = b.emit(bridgeMsg{Kind: "failed", Message: err.Error()})
		return 1
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/v1/rpc", b.handleRPC)
	mux.HandleFunc("/v1/health", b.handleHealth)
	srv := &http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	go func() { _ = srv.Serve(ln) }()

	if err := b.emit(bridgeMsg{Kind: "ready", Protocol: bridgeProtocol, Port: ln.Addr().(*net.TCPAddr).Port}); err != nil {
		return 1
	}

	for {
		line, err := readLine(in)
		if err != nil {
			break // EOF: 4D closed stdin or exited
		}
		var m bridgeMsg
		if json.Unmarshal(line, &m) != nil || m.Kind != "response" {
			continue
		}
		b.mu.Lock()
		ch := b.pending[m.ID]
		delete(b.pending, m.ID)
		b.mu.Unlock()
		if ch != nil {
			ch <- m
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	_ = srv.Shutdown(ctx)
	return 0
}

func readLine(r *bufio.Reader) ([]byte, error) {
	var buf []byte
	for {
		chunk, isPrefix, err := r.ReadLine()
		if err != nil {
			return nil, err
		}
		buf = append(buf, chunk...)
		if len(buf) > maxBridgeLine {
			return nil, errors.New("line too long")
		}
		if !isPrefix {
			return buf, nil
		}
	}
}

func (b *bridge) authorized(r *http.Request) bool {
	const p = "Bearer "
	h := r.Header.Get("Authorization")
	if len(h) <= len(p) || h[:len(p)] != p {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(h[len(p):]), []byte(b.token)) == 1
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(v)
}

func (b *bridge) handleHealth(w http.ResponseWriter, r *http.Request) {
	if !b.authorized(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"error": rpcErrorBody{"unauthorized", "missing or wrong bearer token"}})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "protocol": bridgeProtocol})
}

func (b *bridge) handleRPC(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]any{"error": rpcErrorBody{"method_not_allowed", "use POST"}})
		return
	}
	if !b.authorized(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"error": rpcErrorBody{"unauthorized", "missing or wrong bearer token"}})
		return
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, maxBridgeBody+1))
	if err != nil || len(body) > maxBridgeBody {
		writeJSON(w, http.StatusRequestEntityTooLarge, map[string]any{"error": rpcErrorBody{"too_large", "request body too large"}})
		return
	}
	var req struct {
		Method string          `json:"method"`
		Params json.RawMessage `json:"params"`
	}
	if json.Unmarshal(body, &req) != nil || req.Method == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": rpcErrorBody{"invalid_request", "expected {method, params}"}})
		return
	}
	if len(req.Params) == 0 {
		req.Params = json.RawMessage("{}")
	}
	id := strconv.FormatUint(b.seq.Add(1), 10)
	ch := make(chan bridgeMsg, 1)
	b.mu.Lock()
	b.pending[id] = ch
	b.mu.Unlock()
	cleanup := func() {
		b.mu.Lock()
		delete(b.pending, id)
		b.mu.Unlock()
	}
	if err := b.emit(bridgeMsg{Kind: "request", ID: id, Method: req.Method, Params: req.Params}); err != nil {
		cleanup()
		writeJSON(w, http.StatusBadGateway, map[string]any{"error": rpcErrorBody{"bridge_down", "4D is not reading requests"}})
		return
	}
	select {
	case m := <-ch:
		if m.Error != nil {
			writeJSON(w, http.StatusOK, map[string]any{"error": m.Error})
			return
		}
		res := m.Result
		if len(res) == 0 {
			res = json.RawMessage("null")
		}
		writeJSON(w, http.StatusOK, map[string]any{"result": res})
	case <-time.After(bridgeReqTimeout):
		cleanup()
		writeJSON(w, http.StatusGatewayTimeout, map[string]any{"error": rpcErrorBody{"timeout", "4D did not answer in time"}})
	case <-r.Context().Done():
		cleanup()
	}
}

// ---- client side, used by the Tabularis driver ----

type bridgeClient struct {
	url   string
	token string
	http  *http.Client
}

type bridgeCallError struct{ rpcErrorBody }

func (e *bridgeCallError) Error() string { return fmt.Sprintf("4D bridge: %s (%s)", e.Message, e.Code) }

func (c *bridgeClient) call(ctx context.Context, method string, params any, out any) error {
	body, err := json.Marshal(map[string]any{"method": method, "params": params})
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.url+"/v1/rpc", bytesReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	var env struct {
		Result json.RawMessage `json:"result"`
		Error  *rpcErrorBody   `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, maxBridgeLine)).Decode(&env); err != nil {
		return fmt.Errorf("4D bridge: HTTP %d: %w", resp.StatusCode, err)
	}
	if env.Error != nil {
		return &bridgeCallError{*env.Error}
	}
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("4D bridge: HTTP %d", resp.StatusCode)
	}
	if out != nil {
		return json.Unmarshal(env.Result, out)
	}
	return nil
}
