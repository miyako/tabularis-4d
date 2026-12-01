package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net"
	"strconv"
)

func splitHostPort(addr string, def int) (string, int) {
	h, p, err := net.SplitHostPort(addr)
	if err != nil {
		return addr, def
	}
	n, err := strconv.Atoi(p)
	if err != nil {
		return h, def
	}
	return h, n
}

func bytesReader(b []byte) io.Reader { return bytes.NewReader(b) }

func jsonRoundTrip(v any) ([]map[string]any, error) {
	b, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	var out []map[string]any
	err = json.Unmarshal(b, &out)
	return out, err
}
