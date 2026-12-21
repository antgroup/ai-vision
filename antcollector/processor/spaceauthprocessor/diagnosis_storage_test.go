package spaceauthprocessor

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
)

const splitDescriptor = `{"installation_id":"abcdef0123456789abcdef0123456789","schema_version":1,"mode":"split","prefix":"signoz","business_table":"signoz_traces","result_table":"signoz_diagnosis_outputs"}`

func storageConfig(t *testing.T, endpoint string) {
	t.Helper()
	t.Setenv("AIVISION_DIAGNOSIS_STORAGE_MODE", "split")
	t.Setenv("AIVISION_DIAGNOSIS_STORAGE_KEY", "fixture-read")
	t.Setenv("SIGNOZ_INGEST_ENDPOINT", endpoint)
	t.Setenv("SIGNOZ_INGEST_INTERNAL_KEY", "fixture-write")
	t.Setenv("SIGNOZ_SPANS_TABLE", "")
	t.Setenv("AIVISION_BACKEND_ENDPOINT", "")
	t.Setenv("AIVISION_SPACE_ARCHIVE_ENABLED", "")
}

func TestStoragePreflight(t *testing.T) {
	for _, tc := range []struct {
		name, mode, key, table, response string
		status                           int
		ok                               bool
	}{
		{"split", "split", "fixture-read", "", splitDescriptor, 200, true},
		{"custom prefix", "split", "fixture-read", "custom_traces", strings.ReplaceAll(splitDescriptor, "signoz", "custom"), 200, true},
		{"explicit legacy", "legacy", "fixture-read", "", strings.NewReplacer("split", "legacy", "diagnosis_outputs", "traces").Replace(splitDescriptor), 200, true},
		{"legacy mismatch", "legacy", "fixture-read", "", splitDescriptor, 200, false},
		{"split mismatch", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, "split", "legacy"), 200, false},
		{"alias", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, "diagnosis_outputs", "traces"), 200, false},
		{"wrong table", "split", "fixture-read", "foo_traces", splitDescriptor, 200, false},
		{"wrong prefix", "split", "fixture-read", "1foo_traces", strings.ReplaceAll(splitDescriptor, "signoz", "1foo"), 200, false},
		{"missing installation", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, "installation_id", "other"), 200, false},
		{"short installation", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, "abcdef", ""), 200, false},
		{"uppercase installation", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, "abcdef", "ABCDEF"), 200, false},
		{"unsupported version", "split", "fixture-read", "", strings.ReplaceAll(splitDescriptor, ":1", ":2"), 200, false},
		{"bad response", "split", "fixture-read", "", "private data", 200, false},
		{"trailing bytes", "split", "fixture-read", "", splitDescriptor + "{}", 200, false},
		{"oversized", "split", "fixture-read", "", splitDescriptor + strings.Repeat(" ", 4096), 200, false},
		{"unauthorized", "split", "fixture-read", "", splitDescriptor, 401, false},
		{"missing route", "split", "fixture-read", "", splitDescriptor, 404, false},
		{"redirect", "split", "fixture-read", "", "", 302, false},
		{"missing key", "split", "", "", "", 0, false},
		{"ingest key", "split", "fixture-write", "", "", 0, false},
		{"typo", "splitt", "fixture-read", "", "", 0, false},
		{"compatible unset", "", "", "", "", 0, true},
		{"compatible legacy", "legacy", "", "", "", 0, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if tc.status == 0 || r.Method != http.MethodGet || r.URL.Path != "/v1/diagnosis-storage" ||
					r.Header.Get("X-AIVision-Diagnosis-Storage-Key") != "fixture-read" || r.Header.Get("X-Signoz-Ingest-Key") != "" {
					t.Error("unexpected capability request")
					w.WriteHeader(http.StatusBadRequest)
					return
				}
				w.Header().Set("Location", "/redirected")
				w.WriteHeader(tc.status)
				_, _ = io.WriteString(w, tc.response)
			}))
			defer server.Close()
			storageConfig(t, server.URL)
			t.Setenv("AIVISION_DIAGNOSIS_STORAGE_MODE", tc.mode)
			t.Setenv("AIVISION_DIAGNOSIS_STORAGE_KEY", tc.key)
			t.Setenv("SIGNOZ_SPANS_TABLE", tc.table)
			split, err := VerifyDiagnosisStorage(context.Background())
			if (err == nil) != tc.ok || split != (tc.ok && tc.mode == "split") {
				t.Fatalf("split=%t err=%v", split, err)
			}
			if err != nil && (strings.Contains(err.Error(), "fixture") || strings.Contains(err.Error(), "private data")) {
				t.Fatal("capability error contains a credential or response data")
			}
		})
	}
}

func TestSplitStartupBlocksBeforeServing(t *testing.T) {
	server := httptest.NewServer(http.NotFoundHandler())
	defer server.Close()
	storageConfig(t, server.URL)
	p := newTracePipeline(t, func(context.Context, ptrace.Traces) error { return nil })
	if err := p.Start(context.Background(), nil); err == nil {
		t.Fatal("startup must fail when the configured split provider cannot be verified")
	}
}

func newTracePipeline(t *testing.T, forward consumer.ConsumeTracesFunc) processor.Traces {
	t.Helper()
	sink, err := consumer.NewTraces(forward)
	if err != nil {
		t.Fatal(err)
	}
	factory := NewFactory()
	p, err := factory.CreateTracesProcessor(context.Background(), processor.CreateSettings{ID: component.NewID(componentType)}, factory.CreateDefaultConfig(), sink)
	if err != nil {
		t.Fatal(err)
	}
	return p
}
