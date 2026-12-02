package main

import (
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"os"
	"strings"
)

// tlsSettings are Tabularis's per-connection SSL fields. 4D's SQL server
// speaks TLS from the first byte when "Enable TLS" is on (Settings > SQL);
// there is no in-protocol upgrade.
type tlsSettings struct {
	Mode string // ssl_mode
	CA   string // ssl_ca: PEM file with the CA (or self-signed) certificate
	Cert string // ssl_cert: client certificate PEM file
	Key  string // ssl_key: client key PEM file
}

type tlsMode int

const (
	tlsOff      tlsMode = iota
	tlsPrefer           // TLS, falling back to plain TCP if the handshake fails
	tlsRequire          // TLS without certificate verification
	tlsVerifyCA         // TLS, certificate chain verified, host name not checked
	tlsVerifyID         // TLS, chain and host name verified
)

// mode accepts the MySQL-style names Tabularis offers drivers with a generic
// dialect, and the PostgreSQL-style spellings for the same levels.
func (t tlsSettings) mode() (tlsMode, error) {
	switch strings.ToLower(strings.TrimSpace(t.Mode)) {
	case "", "disabled", "disable":
		return tlsOff, nil
	case "preferred", "prefer", "allow":
		return tlsPrefer, nil
	case "required", "require":
		return tlsRequire, nil
	case "verify_ca", "verify-ca":
		return tlsVerifyCA, nil
	case "verify_identity", "verify-identity", "verify-full", "verify_full":
		return tlsVerifyID, nil
	}
	return tlsOff, fmt.Errorf("unsupported ssl_mode %q (use disabled, preferred, required, verify_ca or verify_identity)", t.Mode)
}

// config returns the TLS configuration for host, or nil for plain TCP.
func (t tlsSettings) config(host string) (*tls.Config, tlsMode, error) {
	mode, err := t.mode()
	if err != nil || mode == tlsOff {
		return nil, mode, err
	}
	cfg := &tls.Config{MinVersion: tls.VersionTLS12, ServerName: host}
	if t.CA != "" {
		pem, err := os.ReadFile(t.CA)
		if err != nil {
			return nil, mode, fmt.Errorf("ssl_ca: %w", err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, mode, fmt.Errorf("ssl_ca %s: no PEM certificate found", t.CA)
		}
		cfg.RootCAs = pool
	}
	if (t.Cert == "") != (t.Key == "") {
		return nil, mode, errors.New("ssl_cert and ssl_key must be given together")
	}
	if t.Cert != "" {
		pair, err := tls.LoadX509KeyPair(t.Cert, t.Key)
		if err != nil {
			return nil, mode, fmt.Errorf("ssl_cert/ssl_key: %w", err)
		}
		cfg.Certificates = []tls.Certificate{pair}
	}
	switch mode {
	case tlsPrefer, tlsRequire:
		cfg.InsecureSkipVerify = true // encryption only, as with MySQL's REQUIRED
	case tlsVerifyCA:
		// Verify the chain against RootCAs (or the system roots) but not the name.
		cfg.InsecureSkipVerify = true
		roots := cfg.RootCAs
		cfg.VerifyPeerCertificate = func(raw [][]byte, _ [][]*x509.Certificate) error {
			return verifyChain(raw, roots)
		}
	}
	return cfg, mode, nil
}

func verifyChain(raw [][]byte, roots *x509.CertPool) error {
	if len(raw) == 0 {
		return errors.New("tls: server sent no certificate")
	}
	certs := make([]*x509.Certificate, len(raw))
	for i, b := range raw {
		c, err := x509.ParseCertificate(b)
		if err != nil {
			return err
		}
		certs[i] = c
	}
	inter := x509.NewCertPool()
	for _, c := range certs[1:] {
		inter.AddCert(c)
	}
	_, err := certs[0].Verify(x509.VerifyOptions{Roots: roots, Intermediates: inter})
	return err
}

// key identifies the settings in the connection pool.
func (t tlsSettings) key() string {
	return strings.Join([]string{strings.ToLower(strings.TrimSpace(t.Mode)), t.CA, t.Cert, t.Key}, "|")
}
