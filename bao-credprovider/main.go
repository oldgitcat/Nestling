// Command bao-credprovider serves the Agent Substrate credential provider
// API (substrate.credprovider.v1) backed by an OpenBao kv-v2 store. The
// egress gateway calls it when a job's egress policy names a credential
// URI; the actor never holds the secret.
//
// URIs this provider serves:
//
//	ate-secret://bao/kv/<path>/<key>
//
// The last segment names a key inside the kv-v2 secret; the segments
// between kv/ and the key are the secret's path. It reads
// kv-v2 data through OpenBao's HTTP API, which is what the `bao` CLI and
// the Vault-compatible SDKs speak.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/status"

	credproviderv1 "go.ate.dev/substrate/api/credprovider/v1"
)

var segmentPattern = regexp.MustCompile(`^[a-zA-Z0-9_.-]+$`)

func envOr(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

func main() {
	listen := flag.String("listen-address", envOr("BAO_CREDPROVIDER_LISTEN", ":50051"), "gRPC listen address")
	baoAddr := flag.String("bao-address", os.Getenv("BAO_ADDR"), "OpenBao API address, e.g. http://bao.bao-system.svc:8200")
	baoToken := flag.String("bao-token", os.Getenv("BAO_TOKEN"), "OpenBao token with read on kv/data/*")
	allowedAtespace := flag.String("allowed-atespace", envOr("BAO_ALLOWED_ATESPACE", "nestling"), "the only atespace whose actors may resolve credentials")
	// The egress gateway dials this provider over mTLS: it verifies the
	// serving certificate against the servicedns trust bundle and presents
	// its podidentity client certificate, which must carry this SAN.
	serverBundle := flag.String("server-cred-bundle", "", "credential bundle (PEM key+chain) presented for serving TLS (required)")
	clientCAFile := flag.String("client-ca-file", "", "CA bundle that caller (injector) client certificates must chain to (required)")
	injectorIdentity := flag.String("injector-identity", "spiffe://cluster.local/ns/ate-system/sa/atenet-egress", "SPIFFE identity of the credential injector allowed to fetch secrets")
	flag.Parse()
	if *baoAddr == "" || *baoToken == "" {
		fmt.Fprintln(os.Stderr, "both a OpenBao address and a token are required")
		os.Exit(2)
	}
	if *serverBundle == "" || *clientCAFile == "" {
		fmt.Fprintln(os.Stderr, "both --server-cred-bundle and --client-ca-file are required")
		os.Exit(2)
	}

	creds, err := buildServerCreds(*serverBundle, *clientCAFile, *injectorIdentity)
	if err != nil {
		fmt.Fprintf(os.Stderr, "server credentials: %v\n", err)
		os.Exit(1)
	}
	lis, err := net.Listen("tcp", *listen)
	if err != nil {
		fmt.Fprintf(os.Stderr, "listen %s: %v\n", *listen, err)
		os.Exit(1)
	}
	srv := grpc.NewServer(grpc.Creds(credentials.NewTLS(creds)))
	credproviderv1.RegisterCredentialProviderServer(srv, &server{
		client:          &baoClient{addr: strings.TrimSuffix(*baoAddr, "/"), token: *baoToken, http: &http.Client{}},
		allowedAtespace: *allowedAtespace,
	})
	slog.Info("serving", "address", *listen, "bao", *baoAddr, "allowed_atespace", *allowedAtespace)
	if err := srv.Serve(lis); err != nil {
		fmt.Fprintf(os.Stderr, "serve: %v\n", err)
		os.Exit(1)
	}
}

type server struct {
	credproviderv1.UnimplementedCredentialProviderServer
	client          *baoClient
	allowedAtespace string
}

// FetchSecret resolves ate-secret://bao/kv/<path>/<key> for actors of the
// one allowed atespace. Fail closed: nothing is returned unless the actor
// identity, the URI and the OpenBao read all check out.
func (s *server) FetchSecret(ctx context.Context, req *credproviderv1.FetchSecretRequest) (*credproviderv1.FetchSecretResponse, error) {
	atespace, err := atespaceFromActorSPIFFEID(req.GetActorSpiffeId())
	if err != nil {
		return nil, status.Errorf(codes.PermissionDenied, "actor identity is required: %v", err)
	}
	if atespace != s.allowedAtespace {
		slog.WarnContext(ctx, "credential request denied: atespace",
			slog.String("atespace", atespace), slog.String("allowed", s.allowedAtespace))
		return nil, status.Errorf(codes.PermissionDenied, "atespace %q may not resolve credentials", atespace)
	}
	path, key, err := parseSecretURI(req.GetUri())
	if err != nil {
		return nil, status.Errorf(codes.InvalidArgument, "%v", err)
	}
	value, err := s.client.readKV(ctx, path, key)
	if err != nil {
		switch {
		case errors.Is(err, errNotFound):
			return nil, status.Errorf(codes.NotFound, "secret not found: %s/%s", path, key)
		case errors.Is(err, errForbidden):
			return nil, status.Errorf(codes.PermissionDenied, "OpenBao refused the read; check the provider token policy")
		default:
			return nil, status.Errorf(codes.Unavailable, "OpenBao read failed: %v", err)
		}
	}
	slog.InfoContext(ctx, "credential resolved",
		slog.String("atespace", atespace), slog.String("path", path), slog.String("key", key))
	return &credproviderv1.FetchSecretResponse{OpaqueBytes: []byte(value)}, nil
}

// atespaceFromActorSPIFFEID parses "spiffe://<trust.domain>/actor/<atespace>/<name>",
// the format ateapi mints into actor certificate URI SANs.
func atespaceFromActorSPIFFEID(id string) (string, error) {
	u, err := url.Parse(id)
	if err != nil || u.Scheme != "spiffe" || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return "", fmt.Errorf("%q is not an actor SPIFFE ID", id)
	}
	segments := strings.Split(strings.TrimPrefix(u.Path, "/"), "/")
	if len(segments) != 3 || segments[0] != "actor" {
		return "", fmt.Errorf("%q does not have format spiffe://<trust.domain>/actor/<atespace>/<name>", id)
	}
	atespace, name := segments[1], segments[2]
	if !segmentPattern.MatchString(atespace) || !segmentPattern.MatchString(name) {
		return "", fmt.Errorf("invalid atespace or actor name in %q", id)
	}
	return atespace, nil
}

// parseSecretURI splits ate-secret://bao/kv/<path>/<key> into the kv-v2
// read path (kv/data/<path>) and the key inside the secret's data.
func parseSecretURI(uri string) (path, key string, err error) {
	u, err := url.Parse(uri)
	if err != nil || u.Scheme != "ate-secret" || u.Host != "bao" {
		return "", "", fmt.Errorf("credential URI must be ate-secret://bao/kv/<path>/<key>, got %q", uri)
	}
	segments := strings.Split(strings.Trim(u.Path, "/"), "/")
	if len(segments) < 3 || segments[0] != "kv" {
		return "", "", fmt.Errorf("credential URI must be ate-secret://bao/kv/<path>/<key>, got %q", uri)
	}
	for _, segment := range segments {
		if !segmentPattern.MatchString(segment) || segment == "." || segment == ".." {
			return "", "", fmt.Errorf("invalid path segment %q in credential URI", segment)
		}
	}
	return "kv/data/" + strings.Join(segments[1:len(segments)-1], "/"), segments[len(segments)-1], nil
}
