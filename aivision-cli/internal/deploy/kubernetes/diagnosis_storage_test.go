package kubernetes

import (
	"context"
	"strings"
	"testing"
)

func TestDiagnosisStorageSecret(t *testing.T) {
	const mode = "AIVISION_DIAGNOSIS_STORAGE_MODE"
	const key = "AIVISION_DIAGNOSIS_STORAGE_KEY"
	const name = "aivision-diagnosis-storage"
	if err := validateOverrides(map[string]string{key: "unsafe"}); err == nil {
		t.Fatal("diagnosis storage key must never be a config override")
	}
	a, out := testApp(t, newCluster())
	ctx := context.Background()
	if a.Config.Values[mode] != "legacy" {
		t.Fatal("installations must default to legacy storage")
	}
	var secret string
	for _, selected := range []string{"legacy", "split", "split"} {
		a.Config.Values[mode] = selected
		if err := a.ensureSecrets(ctx); err != nil {
			t.Fatal(err)
		}
		data, obj, err := a.secretData(ctx, name)
		if err != nil {
			t.Fatal(err)
		}
		if selected == "legacy" && obj != nil {
			t.Fatal("a legacy deployment must not require a new Secret")
		}
		if selected == "split" {
			if data[key] == "" || (secret != "" && data[key] != secret) {
				t.Fatal("split storage requires a dedicated stable key across recasts")
			}
			secret = data[key]
			if strings.Contains(out.String(), secret) {
				t.Fatal("storage key in CLI output")
			}
		}
		for _, file := range []string{"config.yaml", "gateway.yaml", "signoz.yaml", "agentlens.yaml", "backend.yaml", "bootstrap.yaml", "frontend.yaml"} {
			raw, err := a.render(file)
			if err != nil {
				t.Fatal(err)
			}
			rendered := string(raw)
			want := selected == "split" && file != "config.yaml" && file != "frontend.yaml"
			if strings.Contains(rendered, name) != want {
				t.Errorf("unexpected diagnosis Secret reference in %s for %s", file, selected)
			}
			if (secret != "" && strings.Contains(rendered, secret)) || (file == "config.yaml" && strings.Contains(rendered, key)) {
				t.Errorf("diagnosis key leak in %s", file)
			}
			if file == "config.yaml" || file == "agentlens.yaml" || file == "signoz.yaml" || file == "gateway.yaml" {
				if !strings.Contains(rendered, mode) || !strings.Contains(rendered, selected) {
					t.Errorf("missing %s mode in %s", selected, file)
				}
			}
		}
	}
}
