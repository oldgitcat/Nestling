package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"

	credproviderv1 "go.ate.dev/substrate/api/credprovider/v1"
)

func TestParseSecretURI(t *testing.T) {
	cases := []struct {
		uri     string
		path    string
		key     string
		wantErr bool
	}{
		{uri: "ate-secret://bao/kv/gitlab/ci-token/token", path: "kv/data/gitlab/ci-token", key: "token"},
		{uri: "ate-secret://bao/kv/harbor/robot-token/value", path: "kv/data/harbor/robot-token", key: "value"},
		{uri: "ate-secret://bao/kv/deep/nested/entry/key", path: "kv/data/deep/nested/entry", key: "key"},
		{uri: "ate-secret://bao/kv/onlypath", wantErr: true},
		{uri: "ate-secret://vault/kv/gitlab/ci-token/token", wantErr: true},
		{uri: "ate-secret://bao/other/gitlab/ci-token", wantErr: true},
		{uri: "ate-secret://bao/kv/gitlab/../secret", wantErr: true},
		{uri: "ate-secret://bao/kv/git lab/ci-token", wantErr: true},
		{uri: "https://bao/kv/gitlab/ci-token/token", wantErr: true},
	}
	for _, tc := range cases {
		path, key, err := parseSecretURI(tc.uri)
		if tc.wantErr {
			if err == nil {
				t.Errorf("parseSecretURI(%q) = %q, %q; want error", tc.uri, path, key)
			}
			continue
		}
		if err != nil {
			t.Errorf("parseSecretURI(%q): %v", tc.uri, err)
			continue
		}
		if path != tc.path || key != tc.key {
			t.Errorf("parseSecretURI(%q) = %q, %q; want %q, %q", tc.uri, path, key, tc.path, tc.key)
		}
	}
}

func TestAtespaceFromActorSPIFFEID(t *testing.T) {
	atespace, err := atespaceFromActorSPIFFEID("spiffe://cluster.local/actor/nestling/nestling-job-1")
	if err != nil {
		t.Fatalf("valid actor id rejected: %v", err)
	}
	if atespace != "nestling" {
		t.Fatalf("atespace = %q, want nestling", atespace)
	}
	for _, id := range []string{
		"",
		"https://cluster.local/actor/nestling/name",
		"spiffe://cluster.local/nestling/name",
		"spiffe://cluster.local/actor/nestling",
		"spiffe://cluster.local/actor/nestling/nested/name",
		"spiffe://cluster.local/actor//name",
	} {
		if _, err := atespaceFromActorSPIFFEID(id); err == nil {
			t.Errorf("atespaceFromActorSPIFFEID(%q) accepted an invalid id", id)
		}
	}
}

func TestFetchSecretAuthorizationAndResolution(t *testing.T) {
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Vault-Token") != "test-token" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		switch r.URL.Path {
		case "/v1/kv/data/gitlab/ci-token":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"data":{"data":{"token":"glpat-secret","other":"x"}}}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	})
	ts := httptest.NewServer(handler)
	t.Cleanup(ts.Close)

	srv := &server{
		client:          &baoClient{addr: ts.URL, token: "test-token", http: ts.Client()},
		allowedAtespace: "nestling",
	}

	resp, err := srv.FetchSecret(context.Background(), &credproviderv1.FetchSecretRequest{
		Uri:           "ate-secret://bao/kv/gitlab/ci-token/token",
		ActorSpiffeId: "spiffe://cluster.local/actor/nestling/nestling-job-1",
	})
	if err != nil {
		t.Fatalf("FetchSecret: %v", err)
	}
	if string(resp.GetOpaqueBytes()) != "glpat-secret" {
		t.Fatalf("opaque = %q, want glpat-secret", resp.GetOpaqueBytes())
	}

	// Wrong atespace: denied before any OpenBao call.
	if _, err := srv.FetchSecret(context.Background(), &credproviderv1.FetchSecretRequest{
		Uri:           "ate-secret://bao/kv/gitlab/ci-token/token",
		ActorSpiffeId: "spiffe://cluster.local/actor/other/actor-1",
	}); err == nil {
		t.Error("FetchSecret accepted a foreign atespace")
	}

	// Missing secret: NotFound, fail closed.
	if _, err := srv.FetchSecret(context.Background(), &credproviderv1.FetchSecretRequest{
		Uri:           "ate-secret://bao/kv/gitlab/missing/token",
		ActorSpiffeId: "spiffe://cluster.local/actor/nestling/nestling-job-1",
	}); err == nil {
		t.Error("FetchSecret resolved a missing secret")
	}

	// Wrong token: forbidden, never an empty credential.
	denied := &server{
		client:          &baoClient{addr: ts.URL, token: "wrong", http: ts.Client()},
		allowedAtespace: "nestling",
	}
	if _, err := denied.FetchSecret(context.Background(), &credproviderv1.FetchSecretRequest{
		Uri:           "ate-secret://bao/kv/gitlab/ci-token/token",
		ActorSpiffeId: "spiffe://cluster.local/actor/nestling/nestling-job-1",
	}); err == nil {
		t.Error("FetchSecret succeeded with a token OpenBao rejects")
	}
}
