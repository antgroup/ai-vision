package cli

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/config"
)

func TestOrdinaryCLIListsWaitForPreparedSummaries(t *testing.T) {
	for _, mode := range []string{"list", "agent-data"} {
		t.Run(mode, func(t *testing.T) {
			t.Setenv(config.EnvConfigDir, t.TempDir())
			t.Setenv(config.EnvProfile, "")
			calls := 0
			var frozenFrom, frozenTo any
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls++
				var body map[string]any
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Error(err)
				}
				if calls == 1 {
					frozenFrom, frozenTo = body["from"], body["to"]
				} else if body["from"] != frozenFrom || body["to"] != frozenTo {
					t.Errorf("CLI recomputed pending query window: %#v", body)
				}
				if calls == 1 {
					w.WriteHeader(503)
					_ = json.NewEncoder(w).Encode(map[string]any{"code": 3039, "message": "preparing", "data": map[string]any{"from": frozenFrom, "to": frozenTo}})
					return
				}
				fmt.Fprint(w, `{"code":0,"data":{"data":[{"trace_id":"prepared"}],"meta":{"totalItems":1}}}`)
			}))
			defer server.Close()
			if mode == "list" {
				out := filepath.Join(t.TempDir(), "result.json")
				err := runList([]string{"--endpoint", server.URL, "--space-key", "key", "--space", "space", "--agent-product", "product", "--format", "json", "-o", out}, "traces/list")
				if err != nil {
					t.Fatal(err)
				}
				raw, err := os.ReadFile(out)
				if err != nil {
					t.Fatal(err)
				}
				var payload struct {
					Data []map[string]any `json:"data"`
				}
				if err := json.Unmarshal(raw, &payload); err != nil || len(payload.Data) != 1 || payload.Data[0]["trace_id"] != "prepared" {
					t.Fatalf("result=%s err=%v", raw, err)
				}
			} else {
				status := installationStatus{SpaceID: "space", Product: "product"}
				checkAgentData(context.Background(), config.Profile{Endpoint: server.URL, SpaceID: "space", SpaceKey: "key"}, &status)
				if status.Data != "found" {
					t.Fatalf("onboarding data=%s detail=%s", status.Data, status.DataDetail)
				}
			}
			if calls != 2 {
				t.Fatalf("calls=%d want2", calls)
			}
		})
	}
}
