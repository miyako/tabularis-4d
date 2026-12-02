package main

import (
	"bufio"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// selfSigned returns a certificate for names (DNS or IP) and its PEM file.
func selfSigned(t *testing.T, names ...string) (tls.Certificate, string) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: names[0]},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage:    x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth, x509.ExtKeyUsageClientAuth},
		IsCA:        true, BasicConstraintsValid: true,
	}
	for _, n := range names {
		if ip := net.ParseIP(n); ip != nil {
			tmpl.IPAddresses = append(tmpl.IPAddresses, ip)
		} else {
			tmpl.DNSNames = append(tmpl.DNSNames, n)
		}
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	keyDER, _ := x509.MarshalECPrivateKey(key)
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER})
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	path := filepath.Join(dir, "cert.pem")
	os.WriteFile(path, certPEM, 0o600)
	os.WriteFile(filepath.Join(dir, "key.pem"), keyPEM, 0o600)
	return pair, path
}

// fake4D answers every request with "<n> OK" like 4D's SQL server. With a
// certificate it speaks TLS from the first byte, as 4D does with TLS enabled.
// clientCAs, when set, requires a client certificate signed by them.
func fake4D(t *testing.T, cert *tls.Certificate, clientCAs *x509.CertPool) (string, int) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			if cert != nil {
				cfg := &tls.Config{Certificates: []tls.Certificate{*cert}}
				if clientCAs != nil {
					cfg.ClientCAs, cfg.ClientAuth = clientCAs, tls.RequireAndVerifyClientCert
				}
				c = tls.Server(c, cfg)
			}
			go func(c net.Conn) {
				defer c.Close()
				r := bufio.NewReader(c)
				for {
					line, err := r.ReadString('\n')
					if err != nil {
						return
					}
					n := strings.Fields(line)[0]
					for { // headers up to the blank line
						h, err := r.ReadString('\n')
						if err != nil {
							return
						}
						if h == "\r\n" {
							break
						}
					}
					c.Write([]byte(n + " OK\r\nSession-ID:1\r\n\r\n"))
				}
			}(c)
		}
	}()
	addr := ln.Addr().(*net.TCPAddr)
	return "127.0.0.1", addr.Port
}

func dialWith(host string, port int, sec tlsSettings) error {
	c, err := dialSQL(host, port, "Designer", "", 3*time.Second, sec)
	if err == nil {
		_, isTLS := c.conn.(*tls.Conn)
		c.Close()
		if sec.Mode != "" && sec.Mode != "disabled" && sec.Mode != "preferred" && !isTLS {
			return errTestPlain
		}
	}
	return err
}

var errTestPlain = &net.OpError{Op: "test", Err: os.ErrInvalid}

func TestTLSModes(t *testing.T) {
	cert, caFile := selfSigned(t, "127.0.0.1", "localhost")
	host, port := fake4D(t, &cert, nil)
	other, otherCA := selfSigned(t, "db.example.com")
	_ = other

	ok := []tlsSettings{
		{Mode: "required"},                    // encryption without verification
		{Mode: "require"},                     // PostgreSQL spelling
		{Mode: "preferred"},                   // TLS when the server offers it
		{Mode: "verify_ca", CA: caFile},       // chain verified
		{Mode: "verify_identity", CA: caFile}, // chain and 127.0.0.1 verified
		{Mode: "VERIFY-FULL", CA: caFile},     // case and PostgreSQL spelling
	}
	for _, sec := range ok {
		if err := dialWith(host, port, sec); err != nil {
			t.Errorf("%+v: %v", sec, err)
		}
	}
	bad := []tlsSettings{
		{Mode: "verify_ca"},                    // self-signed, not in the system roots
		{Mode: "verify_identity"},              // idem
		{Mode: "verify_ca", CA: otherCA},       // wrong CA
		{Mode: "verify_identity", CA: otherCA}, // wrong CA and name
		{Mode: "disabled"},                     // plain TCP to a TLS server
	}
	for _, sec := range bad {
		if err := dialWith(host, port, sec); err == nil {
			t.Errorf("%+v: connected, want failure", sec)
		}
	}
}

func TestTLSVerifyCAIgnoresHostName(t *testing.T) {
	cert, caFile := selfSigned(t, "db.example.com") // name does not match 127.0.0.1
	host, port := fake4D(t, &cert, nil)
	if err := dialWith(host, port, tlsSettings{Mode: "verify_ca", CA: caFile}); err != nil {
		t.Errorf("verify_ca must not check the host name: %v", err)
	}
	err := dialWith(host, port, tlsSettings{Mode: "verify_identity", CA: caFile})
	if err == nil || !strings.Contains(err.Error(), "TLS (ssl_mode verify_identity)") {
		t.Errorf("verify_identity with a mismatched name: %v", err)
	}
}

func TestTLSAgainstPlainServer(t *testing.T) {
	saved := preferredTLSWait
	preferredTLSWait = 300 * time.Millisecond
	t.Cleanup(func() { preferredTLSWait = saved })
	host, port := fake4D(t, nil, nil)
	if err := dialWith(host, port, tlsSettings{}); err != nil {
		t.Errorf("no ssl_mode: %v", err)
	}
	if err := dialWith(host, port, tlsSettings{Mode: "preferred"}); err != nil {
		t.Errorf("preferred must fall back to plain TCP: %v", err)
	}
	began := time.Now()
	if err := dialWith(host, port, tlsSettings{Mode: "preferred"}); err != nil {
		t.Errorf("preferred, second connection: %v", err)
	}
	if elapsed := time.Since(began); elapsed >= preferredTLSWait {
		t.Errorf("second preferred connection waited for TLS again (%v)", elapsed)
	}
	err := dialWith(host, port, tlsSettings{Mode: "required"})
	if err == nil || !strings.Contains(err.Error(), "Enable TLS") {
		t.Errorf("required against a plain server: %v", err)
	}
}

func TestTLSClientCertificate(t *testing.T) {
	server, caFile := selfSigned(t, "127.0.0.1")
	client, clientFile := selfSigned(t, "tabularis")
	roots := x509.NewCertPool()
	roots.AddCert(client.Leaf)
	if client.Leaf == nil {
		leaf, _ := x509.ParseCertificate(client.Certificate[0])
		roots.AddCert(leaf)
	}
	host, port := fake4D(t, &server, roots)
	keyFile := filepath.Join(filepath.Dir(clientFile), "key.pem")
	if err := dialWith(host, port, tlsSettings{Mode: "verify_identity", CA: caFile, Cert: clientFile, Key: keyFile}); err != nil {
		t.Errorf("with client certificate: %v", err)
	}
	if err := dialWith(host, port, tlsSettings{Mode: "verify_identity", CA: caFile}); err == nil {
		t.Error("server requiring a client certificate accepted none")
	}
}

func TestTLSSettingsErrors(t *testing.T) {
	_, caFile := selfSigned(t, "localhost")
	notPEM := filepath.Join(t.TempDir(), "x.pem")
	os.WriteFile(notPEM, []byte("not a certificate"), 0o600)
	for sec, want := range map[tlsSettings]string{
		{Mode: "sometimes"}:                        `unsupported ssl_mode "sometimes"`,
		{Mode: "required", CA: "/nonexistent.pem"}: "ssl_ca",
		{Mode: "required", CA: notPEM}:             "no PEM certificate",
		{Mode: "required", Cert: caFile}:           "ssl_cert and ssl_key must be given together",
	} {
		if _, _, err := sec.config("localhost"); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%+v: %v, want %q", sec, err, want)
		}
	}
	if cfg, _, err := (tlsSettings{Mode: "disabled", CA: "/ignored"}).config("h"); cfg != nil || err != nil {
		t.Errorf("disabled: %v %v", cfg, err)
	}
}

func TestTLSPoolKeySeparatesSettings(t *testing.T) {
	if (tlsSettings{Mode: "required"}).key() == (tlsSettings{Mode: "verify_identity"}).key() {
		t.Error("different modes must not share a pooled connection")
	}
}
