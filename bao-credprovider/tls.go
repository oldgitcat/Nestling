package main

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"errors"
	"fmt"
	"os"
)

// buildServerCreds composes the mutual-TLS credentials the provider serves
// with: it presents the projected servicedns credential bundle and requires
// each caller to present a podidentity certificate that both chains to the
// client CA bundle and carries the egress injector's SAN. Both files reload
// per connection, so rotated certificates verify without a restart.
func buildServerCreds(bundlePath, clientCAPath, requiredSAN string) (*tls.Config, error) {
	// Load both once so a missing or empty projection fails the pod promptly.
	if _, err := loadCertBundle(bundlePath); err != nil {
		return nil, err
	}
	if _, err := loadCAPool(clientCAPath); err != nil {
		return nil, err
	}
	return &tls.Config{
		MinVersion: tls.VersionTLS13,
		GetConfigForClient: func(*tls.ClientHelloInfo) (*tls.Config, error) {
			cert, err := loadCertBundle(bundlePath)
			if err != nil {
				return nil, err
			}
			pool, err := loadCAPool(clientCAPath)
			if err != nil {
				return nil, err
			}
			return &tls.Config{
				MinVersion:     tls.VersionTLS13,
				Certificates:   []tls.Certificate{cert},
				ClientAuth:     tls.RequireAndVerifyClientCert,
				ClientCAs:      pool,
				VerifyPeerCertificate: verifyClientSAN(requiredSAN),
			}, nil
		},
	}, nil
}

// verifyClientSAN checks the verified chain for the injector's SPIFFE ID.
// VerifyPeerCertificate runs after standard chain verification, so the
// first certificate is the verified leaf.
func verifyClientSAN(requiredSAN string) func([][]byte, [][]*x509.Certificate) error {
	return func(_ [][]byte, chains [][]*x509.Certificate) error {
		if len(chains) == 0 || len(chains[0]) == 0 {
			return errors.New("no verified client certificate chain")
		}
		for _, uri := range chains[0][0].URIs {
			if uri != nil && uri.String() == requiredSAN {
				return nil
			}
		}
		return fmt.Errorf("client certificate lacks required SAN %q", requiredSAN)
	}
}

// loadCertBundle parses a PEM credential bundle (leaf certificate, chain,
// private key) as emitted by the podcert projection.
func loadCertBundle(path string) (tls.Certificate, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("reading credential bundle %s: %w", path, err)
	}
	var certPEM, keyPEM []byte
	rest := raw
	for {
		var block *pem.Block
		block, rest = pem.Decode(rest)
		if block == nil {
			break
		}
		switch {
		case block.Type == "CERTIFICATE":
			certPEM = append(certPEM, pem.EncodeToMemory(block)...)
		case block.Type == "PRIVATE KEY" || len(block.Headers) > 0: // encrypted legacy keys carry headers
			if keyPEM != nil {
				return tls.Certificate{}, fmt.Errorf("credential bundle %s holds more than one private key", path)
			}
			keyPEM = pem.EncodeToMemory(block)
		}
	}
	if len(certPEM) == 0 || keyPEM == nil {
		return tls.Certificate{}, fmt.Errorf("credential bundle %s holds no certificate or no private key", path)
	}
	cert, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("parsing credential bundle %s: %w", path, err)
	}
	return cert, nil
}

// loadCAPool reads a PEM trust bundle into a certificate pool.
func loadCAPool(path string) (*x509.CertPool, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("reading CA bundle %s: %w", path, err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(raw) {
		return nil, fmt.Errorf("CA bundle %s holds no certificates", path)
	}
	return pool, nil
}
