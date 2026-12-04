package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

var (
	errNotFound  = errors.New("not found")
	errForbidden = errors.New("forbidden")
)

// baoClient reads kv-v2 secrets through OpenBao's HTTP API with a static
// scoped token. KISS by design: plain requests, no SDK, no token renewal.
// Upgrade path: Kubernetes auth via the openbao-k8s client.
type baoClient struct {
	addr  string
	token string
	http  *http.Client
}

// readKV returns the value of key from the kv-v2 secret at the kv-v2
// logical path (for example kv/data/gitlab/ci-token).
func (c *baoClient) readKV(ctx context.Context, path, key string) (string, error) {
	url := c.addr + "/v1/" + path
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("X-Vault-Token", c.token)
	resp, err := c.http.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return "", err
	}
	switch resp.StatusCode {
	case http.StatusOK:
	case http.StatusNotFound:
		return "", fmt.Errorf("%w: %s", errNotFound, path)
	case http.StatusForbidden:
		return "", fmt.Errorf("%w: %s", errForbidden, path)
	default:
		return "", fmt.Errorf("openbao returned %d for %s: %s", resp.StatusCode, path, strings.TrimSpace(string(body)))
	}

	var payload struct {
		Data struct {
			Data map[string]any `json:"data"`
		} `json:"data"`
	}
	if err := json.Unmarshal(body, &payload); err != nil {
		return "", fmt.Errorf("decoding openbao response for %s: %w", path, err)
	}
	value, ok := payload.Data.Data[key]
	if !ok {
		return "", fmt.Errorf("%w: key %q not present in %s", errNotFound, key, path)
	}
	text, ok := value.(string)
	if !ok {
		return "", fmt.Errorf("value of key %q in %s is not a string; the kv store holds plain values", key, path)
	}
	return text, nil
}
