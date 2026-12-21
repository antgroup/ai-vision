package generate

import (
	"bytes"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/distribution"
)

func TestDiagnosisStorageDeployment(t *testing.T) {
	const mode = "AIVISION_DIAGNOSIS_STORAGE_MODE"
	const key = "AIVISION_DIAGNOSIS_STORAGE_KEY"
	const secret = "fixture-$TOKEN-${OTHER}"
	values := map[string]string{mode: "split", key: secret}

	for _, file := range []string{"aivision-source.yaml", "aivision.yaml"} {
		if distribution.NativeOnly && file == "aivision-source.yaml" {
			continue
		}
		for _, overrides := range []map[string]string{{}, values} {
			want := "legacy"
			if overrides[mode] != "" {
				want = "split"
			}
			if distribution.NativeOnly {
				overrides["NATIVE_PYTHON_RUNTIME"] = "true"
			}
			t.Run(file+"/"+want, func(t *testing.T) {
				app := queryControlApp(t, file, overrides)
				for _, name := range []string{"signoz-ob", "antcollector-gw", "be", "agentlens", "fe"} {
					c := app.BP.Component(name)
					env := app.ResolveEnv(*c, app.ComponentVars(*c))
					if name == "fe" {
						if _, exists := env[key]; exists {
							t.Fatal("frontend must not receive the diagnosis storage key")
						}
						continue
					}
					if env[mode] != want || env[key] != overrides[key] {
						t.Errorf("%s did not receive the selected mode and literal key", name)
					}
				}
			})
		}
	}

	doc, files := productRender(t, productApp(t, "oceanbase", true, map[string]string{key: secret, "NATIVE_PYTHON_RUNTIME": "true"}), Options{Parameterized: true})
	for _, name := range []string{"data-backend", "ingest-gateway", "backend", "backend-bootstrap", "diagnosis"} {
		env := doc.Services[name].Environment
		if env[mode] != "${AIVISION_DIAGNOSIS_STORAGE_MODE:-legacy}" || env[key] != "${AIVISION_DIAGNOSIS_STORAGE_KEY:-}" {
			t.Errorf("%s must use runtime placeholders with legacy defaults", name)
		}
	}
	for _, file := range files {
		if bytes.Contains(file.Content, []byte(secret)) {
			t.Errorf("%s contains a private diagnosis storage key", file.Path)
		}
	}
}
