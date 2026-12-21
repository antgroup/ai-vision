package kubernetes

import (
	"context"
	"strings"
	"testing"
)

func TestDiagnosisStorageUpgradeChecksBeforeApply(t *testing.T) {
	ctx := context.Background()
	f := newCluster()
	a, _ := testApp(t, f)
	if err := a.Cast(ctx); err != nil {
		t.Fatal(err)
	}
	ns := a.Config.Namespace
	if str(f.obj("ConfigMap", ns, "aivision-runtime"), "data", storageIdentity) != strings.Repeat("1", 32) {
		t.Fatal("missing storage identity")
	}
	f.writes = nil
	for _, response := range []string{
		`{"state":"legacy"}`,
		`{"state":"interrupted"}`,
		`{"state":"ready","installation_id":"22222222222222222222222222222222"}`,
	} {
		f.storageProbe = response
		other, _ := testApp(t, f)
		if err := other.Cast(ctx); err == nil || len(f.writes) != 0 {
			t.Fatalf("unsafe upgrade for %s: err=%v, writes=%v", response, err, f.writes)
		}
	}
	delete(f.objects, objectKey("Deployment", ns, "signoz-ob"))
	if err := a.Cast(ctx); err == nil || len(f.writes) != 0 {
		t.Fatalf("unverified storage treated as fresh: err=%v, writes=%v", err, f.writes)
	}
}

func TestDiagnosisStorageSecret(t *testing.T) {
	const mode = "AIVISION_DIAGNOSIS_STORAGE_MODE"
	const key = "AIVISION_DIAGNOSIS_STORAGE_KEY"
	const name = "aivision-diagnosis-storage"
	if err := validateOverrides(map[string]string{key: "unsafe"}); err == nil {
		t.Fatal("diagnosis storage key must never be a config override")
	}
	a, out := testApp(t, newCluster())
	ctx := context.Background()
	if a.Config.Values[mode] != "split" {
		t.Fatal("installations must default to split storage")
	}
	a.Config.Values[mode] = "legacy"
	if err := a.Config.validate(); err == nil || !strings.Contains(err.Error(), mode) {
		t.Fatal("legacy override was accepted")
	}
	a.Config.Values[mode] = "split"
	var secret string
	for range 2 {
		if err := a.ensureSecrets(ctx); err != nil {
			t.Fatal(err)
		}
		data, _, err := a.secretData(ctx, name)
		if err != nil {
			t.Fatal(err)
		}
		if data[key] == "" || (secret != "" && data[key] != secret) {
			t.Fatal("split storage requires a dedicated stable key across recasts")
		}
		secret = data[key]
		if strings.Contains(out.String(), secret) {
			t.Fatal("storage key in CLI output")
		}
		for _, file := range []string{"config.yaml", "gateway.yaml", "signoz.yaml", "agentlens.yaml", "backend.yaml", "bootstrap.yaml", "frontend.yaml"} {
			raw, err := a.render(file)
			if err != nil {
				t.Fatal(err)
			}
			rendered := string(raw)
			want := file != "config.yaml" && file != "frontend.yaml"
			if strings.Contains(rendered, name) != want {
				t.Errorf("unexpected diagnosis Secret reference in %s", file)
			}
			if (secret != "" && strings.Contains(rendered, secret)) || (file == "config.yaml" && strings.Contains(rendered, key)) {
				t.Errorf("diagnosis key leak in %s", file)
			}
			if file == "config.yaml" || file == "agentlens.yaml" || file == "signoz.yaml" || file == "gateway.yaml" {
				if !strings.Contains(rendered, mode) || !strings.Contains(rendered, "split") {
					t.Errorf("missing split mode in %s", file)
				}
			}
		}
	}
}
