package cli

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/config"
)

const (
	traceTestSpace = "5a4d6c6d-5c34-449f-80f9-109a589f93cd"
	traceTestAgent = "3669133a-01b7-4acf-882d-90d8a2c81daf"
	traceTestA     = "11111111111111111111111111111111"
	traceTestB     = "abcdefabcdefabcdefabcdefabcdefab"
)

func traceTestProfile(t *testing.T, endpoint string) []string {
	t.Helper()
	t.Setenv(config.EnvConfigDir, t.TempDir())
	t.Setenv(config.EnvSpaceKey, "sk-aiv-wrong-environment-key")
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	cfg.Set("work", config.Profile{Endpoint: endpoint, SpaceID: "other-space", SpaceKey: "sk-aiv-wrong-space-key",
		Spaces: map[string]config.SpaceContext{traceTestSpace: {SpaceKey: "sk-aiv-granted-test-key"}}})
	if err := cfg.Save(); err != nil {
		t.Fatal(err)
	}
	return []string{"--profile", "work", "--space", traceTestSpace, "--agent-uuid", traceTestAgent}
}

func traceTestNativeRequest(t *testing.T, r *http.Request) {
	t.Helper()
	agent, key, basic := r.BasicAuth()
	if !basic || agent != traceTestAgent || key != "sk-aiv-granted-test-key" {
		t.Error("request did not use the selected Agent and Space's native Basic credentials")
	}
	if r.URL.RawQuery != "" {
		t.Errorf("unexpected query selector %q", r.URL.RawQuery)
	}
}

func traceTestProject(t *testing.T, w http.ResponseWriter, r *http.Request, space string) {
	t.Helper()
	if r.Method != http.MethodGet {
		t.Errorf("project request method = %s, want GET", r.Method)
	}
	fmt.Fprintf(w, `{"data":[{"id":%q,"organization":{"id":%q}}]}`, traceTestAgent, space)
}

func TestNativeTraceCLIEnumeratesThenDeletesOneExplicitBatch(t *testing.T) {
	sessionID := "test?session#1"
	var deletes, projects atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		traceTestNativeRequest(t, r)
		switch r.URL.Path {
		case "/v/aiv/api/public/projects":
			projects.Add(1)
			traceTestProject(t, w, r, traceTestSpace)
		case "/v/aiv/api/public/sessions/" + sessionID:
			if r.Method != http.MethodGet {
				t.Errorf("session request method = %s, want GET", r.Method)
			}
			fmt.Fprintf(w, `{"id":%q,"projectId":%q,"traces":[{"sessionId":%q,"id":%q,"userId":"alice","input":"private prompt"},{"sessionId":%q,"id":%q,"userId":"alice-2","output":"private result"}]}`,
				sessionID, traceTestAgent, sessionID, traceTestA, sessionID, strings.ToUpper(traceTestB))
		case "/v/aiv/api/public/traces":
			deletes.Add(1)
			if r.Method != http.MethodDelete || r.Header.Get("Content-Type") != "application/json" {
				t.Errorf("incorrect deletion wire request: %s %s", r.Method, r.Header.Get("Content-Type"))
			}
			var body map[string][]string
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Error(err)
			}
			if !reflect.DeepEqual(body, map[string][]string{"traceIds": {traceTestB}}) {
				t.Errorf("deletion request = %#v, want one explicit Trace ID", body)
			}
			w.Header().Set("X-Request-ID", "request-test")
			fmt.Fprint(w, `{"message":"Trace deletion accepted"}`)
		default:
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()

	scope := traceTestProfile(t, server.URL+"/v/aiv/")
	file := filepath.Join(t.TempDir(), "trace-ids.json")
	discovery := append([]string{"session-ids"}, scope...)
	discovery = append(discovery, "--user-id", "alice-2", "--out", file, sessionID)
	if err := cmdTrace(discovery); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	var got traceIDManifest
	if err := json.Unmarshal(data, &got); err != nil {
		t.Fatal(err)
	}
	want := traceIDManifest{
		traceScope: traceScope{Profile: "work", Endpoint: server.URL + "/v/aiv", Space: traceTestSpace, AgentUUID: traceTestAgent},
		TraceIDs:   []string{traceTestB},
	}
	if !reflect.DeepEqual(got, want) || strings.Contains(string(data), "private") || strings.Contains(string(data), "sk-aiv-") {
		t.Errorf("candidate manifest = %s, want only scope and the selected ID", data)
	}

	deletion := append([]string{"delete"}, scope...)
	deletion = append(deletion, "--ids-file", file)
	err, stdout := runTraceCommandWithStdout(t, append(deletion, "--yes"))
	if err != nil {
		t.Fatal(err)
	}
	if stdout != "{\"submittedCount\":1,\"requestId\":\"request-test\"}\n" || deletes.Load() != 1 || projects.Load() != 2 {
		t.Errorf("delete stdout = %q, deletes = %d, scope reads = %d", stdout, deletes.Load(), projects.Load())
	}
}

func TestNativeTraceCLIDeleteFailsClosed(t *testing.T) {
	idFile := fmt.Sprintf(`{"traceIds":[%q]}`, traceTestA)
	oversize, err := json.Marshal(map[string][]string{"traceIds": strings.Fields(strings.Repeat(traceTestA+" ", 1001))})
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name     string
		file     string
		confirm  bool
		space    string
		code     string
		want     string
		requests int32
	}{
		{"confirmation required", idFile, false, traceTestSpace, "", "confirmation", 0},
		{"manifest scope changed", fmt.Sprintf(`{"traceIds":[%q],"space":"wrong"}`, traceTestA), true, traceTestSpace, "", "scope does not match", 0},
		{"wrong server space", idFile, true, "other", "", "project does not match", 0},
		{"too many IDs", string(oversize), true, traceTestSpace, "", "1–1000", 0},
		{"zero ID", `{"traceIds":["00000000000000000000000000000000"]}`, true, traceTestSpace, "", "nonzero", 0},
		{"duplicate field", fmt.Sprintf(`{"traceIds":[%q],"traceIds":[%q]}`, traceTestA, traceTestB), true, traceTestSpace, "", "duplicate", 0},
		{"busy", idFile, true, traceTestSpace, "source_busy", "Retry-After", 1},
		{"not deletable", idFile, true, traceTestSpace, "trace_not_deletable", "trace_not_deletable", 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var deleteRequests atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				traceTestNativeRequest(t, r)
				if r.URL.Path == "/api/public/projects" {
					traceTestProject(t, w, r, tc.space)
					return
				}
				if r.Method != http.MethodDelete || r.URL.Path != "/api/public/traces" {
					t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
				}
				deleteRequests.Add(1)
				if tc.code == "source_busy" {
					w.Header().Set("Retry-After", "15")
					w.Header().Set("X-Request-ID", "busy-request")
				}
				w.WriteHeader(http.StatusConflict)
				fmt.Fprintf(w, `{"code":%q}`, tc.code)
			}))
			defer server.Close()

			scope := traceTestProfile(t, server.URL)
			file := filepath.Join(t.TempDir(), "batch.json")
			if err := os.WriteFile(file, []byte(tc.file), 0600); err != nil {
				t.Fatal(err)
			}
			args := append([]string{"delete"}, scope...)
			args = append(args, "--ids-file", file)
			if tc.confirm {
				args = append(args, "--yes")
			} else {
				stdin, err := os.Open(os.DevNull)
				if err != nil {
					t.Fatal(err)
				}
				previous := os.Stdin
				os.Stdin = stdin
				t.Cleanup(func() {
					os.Stdin = previous
					stdin.Close()
				})
			}
			err := cmdTrace(args)
			if err == nil || !strings.Contains(err.Error(), tc.want) || deleteRequests.Load() != tc.requests {
				t.Errorf("error = %v, deletes = %d, want %q and %d", err, deleteRequests.Load(), tc.want, tc.requests)
			}
			if tc.code == "source_busy" && (err == nil || !strings.Contains(err.Error(), "HTTP 409 source_busy") ||
				!strings.Contains(err.Error(), `Retry-After: "15"`) || !strings.Contains(err.Error(), "busy-request")) {
				t.Errorf("busy error lost server retry information: %v", err)
			}
		})
	}
}

func TestNativeTraceCLIRejectsIncompleteDiscovery(t *testing.T) {
	trace := fmt.Sprintf(`{"id":%q,"sessionId":"session","userId":"alice"}`, traceTestA)
	for _, tc := range []struct {
		name   string
		status int
		body   string
	}{
		{"incomplete storage scan", 503, `{"message":"Incomplete trace scan","error":"Trace query failed"}`},
		{"partial response", 206, fmt.Sprintf(`{"id":"session","projectId":%q,"traces":[%s]}`, traceTestAgent, trace)},
		{"incomplete metadata", 200, fmt.Sprintf(`{"id":"session","projectId":%q,"traces":[%s],"meta":{"complete":false}}`, traceTestAgent, trace)},
		{"wrong Session", 200, fmt.Sprintf(`{"id":"another","projectId":%q,"traces":[%s]}`, traceTestAgent, trace)},
		{"wrong Agent", 200, fmt.Sprintf(`{"id":"session","projectId":"other","traces":[%s]}`, trace)},
		{"reused Session", 200, fmt.Sprintf(`{"id":"session","projectId":%q,"traces":[%s,{"id":%q,"sessionId":"session","userId":"bob"}]}`, traceTestAgent, trace, traceTestB)},
		{"empty Session", 200, fmt.Sprintf(`{"id":"session","projectId":%q,"traces":[]}`, traceTestAgent)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				traceTestNativeRequest(t, r)
				if r.URL.Path == "/api/public/projects" {
					traceTestProject(t, w, r, traceTestSpace)
					return
				}
				if r.Method != http.MethodGet || r.URL.Path != "/api/public/sessions/session" {
					t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
				}
				w.WriteHeader(tc.status)
				fmt.Fprint(w, tc.body)
			}))
			defer server.Close()
			scope := traceTestProfile(t, server.URL)
			file := filepath.Join(t.TempDir(), "must-not-exist.json")
			args := append([]string{"session-ids"}, scope...)
			err := cmdTrace(append(args, "--out", file, "session"))
			if err == nil {
				t.Error("incomplete discovery succeeded")
			}
			if _, err := os.Stat(file); !os.IsNotExist(err) {
				t.Errorf("incomplete discovery wrote an artifact: %v", err)
			}
		})
	}
}

func runTraceCommandWithStdout(t *testing.T, args []string) (error, string) {
	t.Helper()
	out, err := os.CreateTemp(t.TempDir(), "stdout")
	if err != nil {
		t.Fatal(err)
	}
	defer out.Close()
	previous := os.Stdout
	os.Stdout = out
	defer func() { os.Stdout = previous }()
	commandErr := cmdTrace(args)
	data, err := os.ReadFile(out.Name())
	if err != nil {
		t.Fatal(err)
	}
	return commandErr, string(data)
}

func TestNativeTraceCLIDoesNotFollowDeleteRedirect(t *testing.T) {
	var redirected atomic.Int32
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		redirected.Add(1)
		w.WriteHeader(http.StatusBadRequest)
	}))
	defer other.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		traceTestNativeRequest(t, r)
		if r.URL.Path == "/api/public/projects" {
			traceTestProject(t, w, r, traceTestSpace)
			return
		}
		w.Header().Set("Location", other.URL+"/api/public/traces")
		w.WriteHeader(http.StatusTemporaryRedirect)
	}))
	defer server.Close()

	scope := traceTestProfile(t, server.URL)
	file := filepath.Join(t.TempDir(), "batch.json")
	if err := os.WriteFile(file, []byte(fmt.Sprintf(`{"traceIds":[%q]}`, traceTestA)), 0600); err != nil {
		t.Fatal(err)
	}
	args := append([]string{"delete"}, scope...)
	err := cmdTrace(append(args, "--ids-file", file, "--yes"))
	if err == nil || !strings.Contains(err.Error(), "HTTP 307") || redirected.Load() != 0 {
		t.Errorf("error = %v, redirected requests = %d", err, redirected.Load())
	}
}
