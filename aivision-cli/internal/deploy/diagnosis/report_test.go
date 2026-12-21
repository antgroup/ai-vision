package diagnosis

import (
	"strings"
	"testing"
)

func TestProbeRequiresProvenReadyIdentity(t *testing.T) {
	ready := func(data []byte) bool { r, err := Parse(data); return err == nil && r.State == "ready" }
	id := strings.Repeat("a", 32)
	if !ready([]byte(`{"state":"ready","installation_id":"` + id + `"}`)) {
		t.Fatal("ready installation rejected")
	}
	for _, bad := range []string{
		`{"state":"legacy"}`, `{"state":"ready"}`, `{"state":"ready","installation_id":"broken"}`,
		`{"state":"ready","installation_id":"` + id + `","blocked":1}`,
		`{"state":"ready","installation_id":"` + id + `","run_id":"broken"}`,
		`{"state":"ready","installation_id":"` + id + `","counts":{"bad\nname":4}}`,
		`{"state":"ready","installation_id":"` + id + `","counts":{"lost":-1}}`,
		`{"state":"ready","installation_id":"` + id + `"} trailing logs`,
	} {
		if ready([]byte(bad)) {
			t.Errorf("accepted unsafe probe %s", bad)
		}
	}
}

func TestScanReportsWorkWithoutAdmittingBlockedProbe(t *testing.T) {
	data := []byte(`{"state":"ready","installation_id":"` + strings.Repeat("1", 32) + `","blocked":1,"counts":{"active_writers":1}}`)
	r, err := ParseScan(data)
	if err != nil || r.Blocked != 1 || r.Counts["active_writers"] != 1 {
		t.Fatalf("lost rollback diagnostics: %+v %v", r, err)
	}
	if _, err = Parse(data); err == nil {
		t.Fatal("unexpected blockers accepted as ready probe")
	}
}
