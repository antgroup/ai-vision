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
			source := "generated"
			if overrides[key] != "" {
				source = "explicit"
			}
			if distribution.NativeOnly {
				overrides["NATIVE_PYTHON_RUNTIME"] = "true"
			}
			t.Run(file+"/"+source, func(t *testing.T) {
				app := queryControlApp(t, file, overrides)
				if err := app.EnsureDiagnosisStorageKey(); err != nil {
					t.Fatal(err)
				}
				want := app.Vars[key]
				if want == "" || (source == "explicit" && want != secret) {
					t.Fatal("expected a generated or literal private credential")
				}
				for _, name := range []string{"signoz-ob", "antcollector-gw", "be", "agentlens", "fe"} {
					c := app.BP.Component(name)
					env := app.ResolveEnv(*c, app.ComponentVars(*c))
					if name == "fe" {
						if _, exists := env[key]; exists {
							t.Fatal("frontend must not receive the diagnosis storage key")
						}
						continue
					}
					if env[mode] != "split" || env[key] != want {
						t.Errorf("%s did not receive the selected mode and literal key", name)
					}
				}
			})
		}
	}

	app := productApp(t, "oceanbase", true, map[string]string{"NATIVE_PYTHON_RUNTIME": "true"})
	resolved, _ := productRender(t, app, Options{})
	private := resolved.Services["data-backend"].Environment[key]
	if private == "" || app.Vars[key] != "" || resolved.Services["frontend"].Environment[key] != "" {
		t.Fatal("standalone export must provision a private discovery credential")
	}
	doc, files := productRender(t, productApp(t, "oceanbase", true, map[string]string{key: secret, "NATIVE_PYTHON_RUNTIME": "true"}), Options{Parameterized: true})
	for _, name := range []string{"data-backend", "ingest-gateway", "backend", "backend-bootstrap", "diagnosis"} {
		if resolved.Services[name].Environment[key] != private {
			t.Errorf("standalone export omitted the discovery credential for %s", name)
		}
		env := doc.Services[name].Environment
		if env[mode] != "${AIVISION_DIAGNOSIS_STORAGE_MODE:-split}" || env[key] != "${AIVISION_DIAGNOSIS_STORAGE_KEY:?set AIVISION_DIAGNOSIS_STORAGE_KEY in the private env file}" {
			t.Errorf("%s must use split storage and a required discovery credential", name)
		}
	}
	for _, file := range files {
		if bytes.Contains(file.Content, []byte(secret)) {
			t.Errorf("%s contains a private diagnosis storage key", file.Path)
		}
	}
}
