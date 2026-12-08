package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/auth"
	"github.com/antgroup/ai-vision/aivision-cli/internal/config"
)

const traceUsage = `Native Trace discovery and deletion.

Usage:
  aiv trace session-ids --profile NAME --space UUID --agent-uuid UUID [--user-id ID] [--out FILE] SESSION_ID
  aiv trace delete --profile NAME --space UUID --agent-uuid UUID --ids-file FILE [--yes]

Use the same scope for both commands. Session discovery is read-only and emits
candidate IDs. Stop reporting and allow buffered telemetry to reach storage
before discovery. Review the exact IDs before submitting one deletion batch.
`

const (
	nativeTraceBatchLimit = 1000
	traceIDsFileLimit     = 1 << 20
	traceResponseLimit    = 64 << 20
)

var (
	nativeTraceID  = regexp.MustCompile(`^[0-9a-fA-F]{32}$`)
	traceScopeUUID = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)
	traceErrorCode = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)
)

type traceScope struct {
	Profile   string `json:"profile"`
	Endpoint  string `json:"endpoint"`
	Space     string `json:"space"`
	AgentUUID string `json:"agentUuid"`
}

type traceIDManifest struct {
	traceScope
	TraceIDs []string `json:"traceIds"`
}

type nativeTraceClient struct {
	scope    traceScope
	spaceKey string
	http     *http.Client
}

func cmdTrace(args []string) error {
	if len(args) == 0 {
		return fmt.Errorf("trace: choose session-ids or delete (see aiv trace --help)")
	}
	switch args[0] {
	case "session-ids":
		return traceSessionIDs(args[1:])
	case "delete":
		return deleteTraces(args[1:])
	case "help", "-h", "--help":
		fmt.Print(traceUsage)
		return nil
	default:
		return fmt.Errorf("trace: unknown action %q (see aiv trace --help)", args[0])
	}
}

func registerTraceScope(fs *flag.FlagSet) *traceScope {
	scope := &traceScope{}
	fs.StringVar(&scope.Profile, "profile", "", "required saved profile name")
	fs.StringVar(&scope.Space, "space", "", "required Space UUID")
	fs.StringVar(&scope.AgentUUID, "agent-uuid", "", "required native Agent UUID")
	return scope
}

func newNativeTraceClient(scope traceScope) (*nativeTraceClient, error) {
	if scope.Profile == "" || !traceScopeUUID.MatchString(scope.Space) || !traceScopeUUID.MatchString(scope.AgentUUID) {
		return nil, fmt.Errorf("explicit --profile NAME, --space UUID and --agent-uuid UUID are required")
	}
	requestedSpace := scope.Space
	scope.Space = strings.ToLower(scope.Space)
	scope.AgentUUID = strings.ToLower(scope.AgentUUID)
	cfg, err := config.Load()
	if err != nil {
		return nil, err
	}
	profile, ok := cfg.Get(scope.Profile)
	if !ok {
		return nil, fmt.Errorf("profile %q not found", scope.Profile)
	}
	endpoint, err := url.Parse(profile.Endpoint)
	if err != nil || (endpoint.Scheme != "https" && endpoint.Scheme != "http") || endpoint.Hostname() == "" ||
		endpoint.User != nil || endpoint.ForceQuery || endpoint.RawQuery != "" || endpoint.Fragment != "" {
		return nil, fmt.Errorf("profile %q must have an HTTP(S) endpoint without credentials, a query or a fragment", scope.Profile)
	}
	scope.Endpoint = strings.TrimRight(endpoint.String(), "/")
	key := strings.TrimSpace(profile.Spaces[scope.Space].SpaceKey)
	if key == "" && requestedSpace != scope.Space {
		key = strings.TrimSpace(profile.Spaces[requestedSpace].SpaceKey)
	}
	if config.ValidateSpaceKey(key) != nil {
		return nil, fmt.Errorf("profile %q has no usable saved SpaceKey for Space %s", scope.Profile, scope.Space)
	}
	return &nativeTraceClient{
		scope:    scope,
		spaceKey: key,
		http: &http.Client{
			Timeout: 60 * time.Second,
			// Keep both reads and deletion on the explicitly selected endpoint.
			CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}, nil
}

func traceSessionIDs(args []string) error {
	fs := flag.NewFlagSet("trace session-ids", flag.ContinueOnError)
	scope := registerTraceScope(fs)
	userID := fs.String("user-id", "", "match the exact reported userId")
	out := fs.String("out", "", "write candidate JSON to FILE with private permissions")
	flags, positional := splitInterspersedFlags(fs, args)
	if err := fs.Parse(flags); err != nil {
		return err
	}
	filterUser := false
	fs.Visit(func(f *flag.Flag) {
		if f.Name == "user-id" {
			filterUser = true
		}
	})
	if filterUser && *userID == "" {
		return fmt.Errorf("--user-id requires a nonempty reported userId")
	}
	if len(positional) != 1 || strings.TrimSpace(positional[0]) == "" {
		return fmt.Errorf("trace session-ids: exactly one Session ID is required")
	}
	sessionID := positional[0]
	if sessionID == "." || sessionID == ".." || strings.ContainsAny(sessionID, "/\\") {
		return fmt.Errorf("trace session-ids: the native API requires a single path segment as the Session ID")
	}
	client, err := newNativeTraceClient(*scope)
	if err != nil {
		return err
	}

	ctx := context.Background()
	if err := client.verifyScope(ctx); err != nil {
		return err
	}
	ids, err := client.sessionIDs(ctx, sessionID, *userID, filterUser)
	if err != nil {
		return err
	}
	manifest := traceIDManifest{traceScope: client.scope, TraceIDs: ids}
	if *out == "" {
		return json.NewEncoder(os.Stdout).Encode(manifest)
	}
	data, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		return err
	}
	return config.AtomicWrite(*out, append(data, '\n'))
}

func deleteTraces(args []string) error {
	fs := flag.NewFlagSet("trace delete", flag.ContinueOnError)
	scope := registerTraceScope(fs)
	idsFile := fs.String("ids-file", "", "required JSON file containing an explicit traceIds array")
	yes := fs.Bool("yes", false, "confirm this exact batch for non-interactive use")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() != 0 || *idsFile == "" {
		return fmt.Errorf("trace delete: use --ids-file FILE with an explicit traceIds array")
	}
	client, err := newNativeTraceClient(*scope)
	if err != nil {
		return err
	}
	ids, err := readTraceIDBatch(*idsFile, client.scope)
	if err != nil {
		return err
	}
	if !*yes {
		prompt := fmt.Sprintf("Submit %d Trace IDs from %q with profile %q to endpoint %s, Space %s, Agent %s?\n%s\nContinue? [y/N]",
			len(ids), *idsFile, client.scope.Profile, client.scope.Endpoint, client.scope.Space, client.scope.AgentUUID, strings.Join(ids, "\n"))
		answer, promptErr := auth.PromptLine(prompt)
		if promptErr != nil || !strings.EqualFold(answer, "y") {
			return fmt.Errorf("deletion requires confirmation (use --yes after reviewing the exact scope and batch)")
		}
	}

	ctx := context.Background()
	if err := client.verifyScope(ctx); err != nil {
		return err
	}
	payload, err := json.Marshal(struct {
		TraceIDs []string `json:"traceIds"`
	}{TraceIDs: ids})
	if err != nil {
		return err
	}
	var response struct {
		Message string `json:"message"`
	}
	header, err := client.request(ctx, http.MethodDelete, "/api/public/traces", payload, &response)
	if err != nil {
		return err
	}
	requestID := header.Get("X-Request-ID")
	if response.Message != "Trace deletion accepted" {
		return fmt.Errorf("unexpected native deletion response, result unconfirmed (X-Request-ID %q)", requestID)
	}
	return json.NewEncoder(os.Stdout).Encode(struct {
		SubmittedCount int    `json:"submittedCount"`
		RequestID      string `json:"requestId,omitempty"`
	}{SubmittedCount: len(ids), RequestID: requestID})
}

func readTraceIDBatch(path string, scope traceScope) ([]string, error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open Trace ID file: %w", err)
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, traceIDsFileLimit+1))
	if err != nil {
		return nil, fmt.Errorf("read Trace ID file: %w", err)
	}
	if len(data) > traceIDsFileLimit {
		return nil, fmt.Errorf("Trace ID file exceeds the 1 MiB limit")
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') {
		return nil, fmt.Errorf("Trace ID file must be a JSON object with a traceIds array")
	}
	var manifest traceIDManifest
	fields := map[string]any{
		"profile": &manifest.Profile, "endpoint": &manifest.Endpoint,
		"space": &manifest.Space, "agentUuid": &manifest.AgentUUID,
		"traceIds": &manifest.TraceIDs,
	}
	seen := map[string]bool{}
	for decoder.More() {
		field, err := decoder.Token()
		if err != nil {
			return nil, fmt.Errorf("invalid Trace ID file: %w", err)
		}
		name, _ := field.(string)
		target, ok := fields[name]
		if !ok || seen[name] {
			return nil, fmt.Errorf("unrecognized or duplicate field in Trace ID file")
		}
		seen[name] = true
		if err := decoder.Decode(target); err != nil {
			return nil, fmt.Errorf("invalid %s field in Trace ID file: %w", name, err)
		}
	}
	if end, err := decoder.Token(); err != nil || end != json.Delim('}') {
		return nil, fmt.Errorf("invalid Trace ID file")
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, fmt.Errorf("Trace ID file must contain exactly one JSON object")
	}
	if len(manifest.TraceIDs) < 1 || len(manifest.TraceIDs) > nativeTraceBatchLimit {
		return nil, fmt.Errorf("submit 1–%d explicit Trace IDs per invocation", nativeTraceBatchLimit)
	}
	// An ID-only batch is allowed. If scope metadata is present, all of it must match.
	if len(seen) != 1 && manifest.traceScope != scope {
		return nil, fmt.Errorf("Trace ID file scope does not match the selected profile, endpoint, Space and Agent")
	}
	for i, id := range manifest.TraceIDs {
		if !validNativeTraceID(id) {
			return nil, fmt.Errorf("Trace ID entry %d must be a nonzero 32-digit hexadecimal ID", i+1)
		}
		manifest.TraceIDs[i] = strings.ToLower(id)
	}
	return manifest.TraceIDs, nil
}

func validNativeTraceID(id string) bool {
	return nativeTraceID.MatchString(id) && id != "00000000000000000000000000000000"
}

// Verify the Space the server actually found for the saved key. A legacy
// profile may have been imported with its online scope check disabled.
func (c *nativeTraceClient) verifyScope(ctx context.Context) error {
	var response struct {
		Data []struct {
			ID           string `json:"id"`
			Organization struct {
				ID string `json:"id"`
			} `json:"organization"`
		} `json:"data"`
	}
	if _, err := c.request(ctx, http.MethodGet, "/api/public/projects", nil, &response); err != nil {
		return fmt.Errorf("verify native Trace scope: %w", err)
	}
	if len(response.Data) != 1 || response.Data[0].ID != c.scope.AgentUUID || response.Data[0].Organization.ID != c.scope.Space {
		return fmt.Errorf("native project does not match the selected Space and Agent")
	}
	return nil
}

func (c *nativeTraceClient) sessionIDs(ctx context.Context, sessionID, userID string, filterUser bool) ([]string, error) {
	var response struct {
		ID        string `json:"id"`
		ProjectID string `json:"projectId"`
		Meta      struct {
			Complete   *bool `json:"complete"`
			TotalPages int   `json:"totalPages"`
		} `json:"meta"`
		Traces []struct {
			ID        string `json:"id"`
			SessionID string `json:"sessionId"`
			UserID    string `json:"userId"`
		} `json:"traces"`
	}
	path := "/api/public/sessions/" + url.PathEscape(sessionID)
	if _, err := c.request(ctx, http.MethodGet, path, nil, &response); err != nil {
		return nil, fmt.Errorf("read native Session detail: %w", err)
	}
	if response.ID != sessionID || response.ProjectID != c.scope.AgentUUID || len(response.Traces) == 0 ||
		(response.Meta.Complete != nil && !*response.Meta.Complete) || response.Meta.TotalPages > 1 {
		return nil, fmt.Errorf("native Session detail is incomplete or does not match the selected Session and Agent")
	}
	firstUser := response.Traces[0].UserID
	seen := make(map[string]bool, len(response.Traces))
	ids := make([]string, 0, len(response.Traces))
	for _, trace := range response.Traces {
		id := strings.ToLower(trace.ID)
		if !validNativeTraceID(id) || trace.SessionID != sessionID || seen[id] {
			return nil, fmt.Errorf("native Session detail contains a missing, mismatched or duplicate Trace")
		}
		seen[id] = true
		if !filterUser && trace.UserID != firstUser {
			return nil, fmt.Errorf("Session contains more than one reported user identity; use --user-id")
		}
		if !filterUser || trace.UserID == userID {
			ids = append(ids, id)
		}
	}
	if len(ids) == 0 {
		return nil, fmt.Errorf("native Session detail contains no Traces for the reported userId")
	}
	return ids, nil
}

func (c *nativeTraceClient) request(ctx context.Context, method, path string, payload []byte, dst any) (http.Header, error) {
	req, err := http.NewRequestWithContext(ctx, method, c.scope.Endpoint+path, bytes.NewReader(payload))
	if err != nil {
		return nil, fmt.Errorf("invalid native Trace request")
	}
	req.SetBasicAuth(c.scope.AgentUUID, c.spaceKey)
	req.Header.Set("Accept", "application/json")
	if len(payload) > 0 {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		if method == http.MethodDelete {
			return nil, fmt.Errorf("native Trace deletion result unconfirmed: %w", err)
		}
		return nil, fmt.Errorf("%s native Trace API: %w", method, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, nativeTraceHTTPError(resp)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, traceResponseLimit+1))
	if err != nil || len(data) > traceResponseLimit || json.Unmarshal(data, dst) != nil {
		return nil, fmt.Errorf("%s native Trace API returned an unreadable response (X-Request-ID %q)", method, resp.Header.Get("X-Request-ID"))
	}
	return resp.Header, nil
}

func nativeTraceHTTPError(resp *http.Response) error {
	var details struct {
		Code string `json:"code"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&details)
	message := fmt.Sprintf("native Trace API returned HTTP %d", resp.StatusCode)
	if traceErrorCode.MatchString(details.Code) {
		message += " " + details.Code
	}
	if after := resp.Header.Get("Retry-After"); after != "" {
		message += fmt.Sprintf(" (Retry-After: %q)", after)
	}
	if id := resp.Header.Get("X-Request-ID"); id != "" {
		message += fmt.Sprintf(" (X-Request-ID: %q)", id)
	}
	return fmt.Errorf("%s", message)
}
