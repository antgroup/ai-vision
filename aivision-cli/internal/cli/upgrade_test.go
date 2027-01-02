//go:build !windows

package cli

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
	"gopkg.in/yaml.v3"
)

func upgradeFixture(t *testing.T, version, letter string) (upgradeRelease, map[string]string) {
	t.Helper()
	r := upgradeRelease{Version: version, Tag: "v" + version, Repository: officialReleaseRepository,
		Source: strings.Repeat(letter, 40), Build: "314.1", Channel: "stable", Images: map[string]string{},
		Databases:  map[string]string{"oceanbase": "oceanbase/oceanbase-ce@sha256:" + strings.Repeat(letter, 64)},
		Components: map[string]upgradeBuild{}}
	vars := map[string]string{"OB_BACKEND": "oceanbase", "OB_IMAGE": r.Databases["oceanbase"]}
	for key, component := range components.ServiceImageComponents() {
		pin := components.ProductImageRegistry + "/" + component.ID + "@sha256:" + strings.Repeat(letter, 64)
		r.Images[component.DockerName] = pin
		if component.DockerName != "signoz-ob" {
			r.Components[component.DockerName] = upgradeBuild{Schema: 1, Component: component.DockerName, Version: version,
				ComponentVersion: version, Source: r.Source, Build: r.Build, Channel: "stable", Dirty: new(bool), BuiltAt: "2026-11-20T01:02:03Z"}
		}
		vars[key] = pin
	}
	b, _ := json.Marshal(r)
	vars[releaseManifestVar] = base64.StdEncoding.EncodeToString(b)
	return r, vars
}

func localKit(t *testing.T, version, capability string, damage func(releaseTransport)) string {
	t.Helper()
	release, vars := upgradeFixture(t, version, "b")
	manifest, _ := json.Marshal(release)
	data, _ := yaml.Marshal(vars)
	script := fmt.Sprintf("#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'aiv %s'; else echo '%s'; fi\n", version, capability)
	files := releaseTransport{"release-manifest.json": string(manifest), upgradeVars: string(data), upgradeArchive: fixtureCLIArchive(t, script)}
	files["SHA256SUMS"] = makeReleaseChecksums(files)
	if damage != nil {
		damage(files)
	}
	dir := t.TempDir()
	for name, contents := range files {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(contents), 0600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

func TestOfflineUpgradeKit(t *testing.T) {
	for _, tc := range []struct {
		name, version, probe string
		damage               func(releaseTransport)
	}{
		{"old CLI", "0.8.1", upgradeProtocol, nil},
		{"missing capability", "0.9.0", "unsupported", nil},
		{"stripped kit", "0.9.0", upgradeProtocol, func(f releaseTransport) { delete(f, "SHA256SUMS") }},
		{"tampered CLI", "0.9.0", upgradeProtocol, func(f releaseTransport) { f[upgradeArchive] += "wrong" }},
		{"duplicate checksum", "0.9.0", upgradeProtocol, func(f releaseTransport) { f["SHA256SUMS"] += f["SHA256SUMS"] }},
		{"unexpected private override", "0.9.0", upgradeProtocol, func(f releaseTransport) {
			f[upgradeVars] += "SECRET_KEY: from-kit\n"
			f["SHA256SUMS"] = makeReleaseChecksums(f)
		}},
		{"wrong backend", "0.9.0", upgradeProtocol, func(f releaseTransport) {
			f[upgradeVars] = strings.ReplaceAll(f[upgradeVars], "oceanbase", "seekdb")
			f["SHA256SUMS"] = makeReleaseChecksums(f)
		}},
		{"mismatched pin", "0.9.0", upgradeProtocol, func(f releaseTransport) {
			f[upgradeVars] = strings.Replace(f[upgradeVars], "@sha256:b", "@sha256:c", 1)
			f["SHA256SUMS"] = makeReleaseChecksums(f)
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := stageUpgrade(localKit(t, tc.version, tc.probe, tc.damage), t.TempDir()); err == nil {
				t.Fatal("incompatible kit accepted")
			}
		})
	}
	kit, err := stageUpgrade(localKit(t, "0.9.0", upgradeProtocol, nil), t.TempDir())
	if err != nil || len(kit.overlay) != 6 || kit.overlay["OB_IMAGE"] != "" {
		t.Fatalf("invalid offline kit: %v", err)
	}
}

func managedFixture(t *testing.T) (*state.State, upgradeKit, string) {
	t.Helper()
	data, err := os.ReadFile("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}
	saved := defaultBlueprintYAML
	t.Cleanup(func() { defaultBlueprintYAML = saved })
	defaultBlueprintYAML = string(data)
	s := state.NewState(t.TempDir(), "test-upgrade")
	if err := s.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	_, vars := upgradeFixture(t, "0.7.1", "a")
	vars["BE_PORT"] = "18121"
	vars["OB_TENANT_PASSWORD"] = "private-setting"
	vars["IMAGE_PULL"] = "always"
	app, err := upgradeApp(s, vars)
	if err != nil {
		t.Fatal(err)
	}
	meta := state.DeployMeta{DatastoreBackend: "oceanbase", Namespace: s.Namespace, Blueprint: "(built-in)", Containers: map[string]string{}}
	for _, c := range app.BP.OrderedComponents() {
		meta.Containers[c.Name] = app.ContainerName(c)
	}
	if err := s.SaveMeta(meta); err != nil {
		t.Fatal(err)
	}
	if err := s.SaveVars(vars); err != nil {
		t.Fatal(err)
	}
	kit, err := stageUpgrade(localKit(t, "0.9.0", upgradeProtocol, nil), t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "aiv")
	if err := os.WriteFile(path, []byte("#!/bin/sh\necho 'aiv 0.7.1'\n"), 0755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", filepath.Dir(path)+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("AIV_VAR_BE_PORT", "19999")
	return s, kit, path
}

func validInspect(t *testing.T, app *runtime.App, started string) inspectObject {
	t.Helper()
	return func(kind, name string, out any) error {
		if kind == "image" {
			*out.(*inspectedImage) = inspectedImage{ID: name, OS: "linux", Architecture: "amd64", RepoDigests: []string{name}}
			return nil
		}
		live := out.(*inspectedContainer)
		for _, c := range app.BP.OrderedComponents() {
			if app.ContainerName(c) != name {
				continue
			}
			vars := app.ComponentVars(c)
			live.ID, live.Name, live.Image = c.Name, "/"+name, blueprint.Expand(c.Image, vars)
			live.State.Running, live.State.StartedAt = true, started
			live.Config.Labels = map[string]string{"io.aivision.product": "aivision", "aivision.forge.namespace": app.State.Namespace, "aivision.forge.component": c.Name}
			for k, v := range app.ResolveEnv(c, vars) {
				live.Config.Env = append(live.Config.Env, k+"="+v)
			}
			live.HostConfig.NetworkMode = app.DockerNetwork()
			bindings := map[string]any{}
			for _, port := range c.Ports {
				fields := strings.Split(blueprint.Expand(port, vars), ":")
				bindings[fields[2]+"/tcp"] = []map[string]string{{"HostIp": fields[0], "HostPort": fields[1]}}
			}
			raw, _ := json.Marshal(bindings)
			if err := json.Unmarshal(raw, &live.HostConfig.PortBindings); err != nil {
				t.Fatal(err)
			}
			if c.Name == "oceanbase" {
				raw = []byte(`[{"Type":"volume","Name":"aivforge-ob-data-test-upgrade","Destination":"/root/ob","RW":true},{"Type":"volume","Name":"aivforge-ob-config-test-upgrade","Destination":"/root/.obd/cluster","RW":true}]`)
			} else if c.Name == "signoz-ob" {
				raw = []byte(fmt.Sprintf(`[{"Type":"bind","Source":%q,"Destination":"/var/lib/signoz","RW":true}]`, app.Vars["SIGNOZ_METASTORE_DIR"]))
			} else {
				return nil
			}
			return json.Unmarshal(raw, &live.Mounts)
		}
		return errors.New("unknown container")
	}
}

func TestUpgradeCLIRetryNeverRedeploys(t *testing.T) {
	s, kit, path := managedFixture(t)
	var deployments, installs int
	stamp := "original"
	ops := upgradeOperations{
		check:   func(*runtime.App) error { return nil },
		inspect: func(app *runtime.App) inspectObject { return validInspect(t, app, stamp) },
		verify:  func(*runtime.App, upgradeRelease) error { return nil },
		deploy: func(app *runtime.App) error {
			deployments++
			stamp = "after"
			if app.Vars["BE_PORT"] != "18121" || app.Vars["OB_TENANT_PASSWORD"] != "private-setting" || app.Vars["IMAGE_PULL"] != "always" || !strings.HasSuffix(app.Vars["OB_IMAGE"], strings.Repeat("a", 64)) {
				t.Fatal("effective settings changed")
			}
			return s.SaveVars(app.Overrides)
		},
		replace: func(dst string) error {
			installs++
			return kit.install(dst)
		},
	}
	initial, _ := s.LoadVars()
	if err := executeUpgrade(s, kit, path, true, ops); err != nil {
		t.Fatal(err)
	}
	after, _ := s.LoadVars()
	if record, err := s.LoadUpgrade(); record != nil || err != nil || !maps.Equal(initial, after) || deployments != 0 || installs != 0 {
		t.Fatal("dry run mutated instance")
	}
	sourceDigest, _ := upgradeDigest(path)
	blocker := filepath.Join(filepath.Dir(path), "mv")
	t.Setenv("DRILL_CLI", path)
	script := `#!/bin/sh
if [ "$1" = -f ] && [ "$3" = "$DRILL_CLI" ]; then
    touch "$DRILL_CLI.attempted"
    exit 73
fi
exec /bin/mv "$@"
`
	if err := os.WriteFile(blocker, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	if err := executeUpgrade(s, kit, path, false, ops); err == nil || !strings.Contains(err.Error(), "CLI replacement failed") {
		t.Fatalf("expected CLI-only failure, got %v", err)
	}
	if err := os.Remove(blocker); err != nil {
		t.Fatal(err)
	}
	original, _ := upgradeDigest(path)
	if _, err := os.Stat(path + ".attempted"); err != nil || original != sourceDigest {
		t.Fatal("failure did not isolate the final rename")
	}
	journal, err := s.LoadUpgrade()
	if err != nil || journal.Phase != "cli_replace" || len(journal.Containers) != 6 {
		t.Fatal("missing durable retry state")
	}
	for _, name := range append(upgradeMembers, "original-vars.json") {
		info, err := os.Lstat(filepath.Join(journal.Inputs, name))
		if err != nil || info.Mode().Perm() != 0600 {
			t.Fatalf("missing protected recovery input: %s", name)
		}
	}
	if err := executeUpgrade(s, kit, path, true, ops); err != nil {
		t.Fatal(err)
	}
	afterDryRun, _ := s.LoadUpgrade()
	if afterDryRun.UpdatedAt != journal.UpdatedAt || installs != 1 {
		t.Fatal("dry-run advanced interrupted upgrade")
	}
	stamp = "foreign"
	if err := executeUpgrade(s, kit, path, false, ops); err == nil {
		t.Fatal("accepted changed deployments")
	}
	stamp = "after"
	if err := executeUpgrade(s, kit, path, false, ops); err != nil {
		t.Fatal(err)
	}
	if err := executeUpgrade(s, kit, path, false, ops); err != nil {
		t.Fatal(err)
	}
	digest, err := upgradeDigest(path)
	final, _ := s.LoadUpgrade()
	if err != nil || digest != kit.digest || deployments != 1 || installs != 2 || final.Phase != "completed" || !maps.Equal(journal.Containers, final.Containers) {
		t.Fatal("CLI recovery redeployed or drifted")
	}
}

func TestOfflineUpgradeRejectsDriftBeforeDeployment(t *testing.T) {
	s, kit, path := managedFixture(t)
	for _, fault := range []string{"missing image", "wrong platform", "old database", "wrong port", "stale ownership", "wrong bind", "private settings", "unhealthy", "prerequisites", "different CLI"} {
		t.Run(fault, func(t *testing.T) {
			if fault == "different CLI" {
				t.Setenv("PATH", t.TempDir())
			}
			ops := upgradeOperations{check: func(*runtime.App) error {
				if fault == "prerequisites" {
					return errors.New("unsupported daemon")
				}
				return nil
			}, verify: func(*runtime.App, upgradeRelease) error { return nil },
				deploy: func(*runtime.App) error { t.Fatal("stopped services"); return nil },
				inspect: func(app *runtime.App) inspectObject {
					valid := validInspect(t, app, "before")
					return func(kind, name string, out any) error {
						if err := valid(kind, name, out); err != nil {
							return err
						}
						if image, ok := out.(*inspectedImage); ok {
							if strings.HasSuffix(name, strings.Repeat("b", 64)) {
								if fault == "missing image" {
									return errors.New("absent")
								}
								if fault == "wrong platform" {
									image.Architecture = "arm64"
								}
							}
							return nil
						}
						live := out.(*inspectedContainer)
						switch fault {
						case "old database":
							if live.ID == "oceanbase" {
								live.Mounts[0].Name = "foreign"
							}
						case "wrong port":
							live.HostConfig.PortBindings = nil
						case "stale ownership":
							live.Config.Labels["aivision.forge.namespace"] = "other"
						case "wrong bind":
							if live.ID == "signoz-ob" {
								live.Mounts[0].RW = false
							}
						case "private settings":
							if live.ID == "be" {
								live.Config.Env = nil
							}
						case "unhealthy":
							live.State.Running = false
						}
						return nil
					}
				},
			}
			err := executeUpgrade(s, kit, path, false, ops)
			if err == nil || strings.Contains(err.Error(), "private-setting") {
				t.Fatalf("unsafe preflight failure: %v", err)
			}
			if record, _ := s.LoadUpgrade(); record != nil {
				t.Fatal("preflight created journal")
			}
		})
	}
}

func TestOfflineUpgradeTraceHistoryStart(t *testing.T) {
	checkUpgradeSetting(t, "AIVISION_NATIVE_TRACE_HISTORY_START", "be", "2026-10-01T00:00:00Z", "2026-12-01T00:00:00Z")
}

func TestOfflineUpgradeTraceDeletionKey(t *testing.T) {
	checkUpgradeSetting(t, "SIGNOZ_TRACE_DELETION_KEY", "signoz-ob", "fixture-before", "fixture-after")
}

func checkUpgradeSetting(t *testing.T, key, component, start, later string) {
	t.Helper()
	for _, tc := range []struct {
		name, saved, readback string
	}{
		{"matching", start, start},
		{"changed saved value", later, start},
		{"missing saved value", "", start},
		{"changed on readback", start, later},
		{"missing on readback", start, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, kit, path := managedFixture(t)
			vars, err := s.LoadVars()
			if err != nil {
				t.Fatal(err)
			}
			if tc.saved != "" {
				vars[key] = tc.saved
			}
			if err := s.SaveVars(vars); err != nil {
				t.Fatal(err)
			}
			var deployments, installs int
			ops := upgradeOperations{
				check:  func(*runtime.App) error { return nil },
				verify: func(*runtime.App, upgradeRelease) error { return nil },
				inspect: func(app *runtime.App) inspectObject {
					// 模拟独立于本地配置的运行中容器，避免把本地漂移也写进预期值。
					live := *app
					live.Vars = maps.Clone(app.Vars)
					live.Vars[key] = start
					if deployments > 0 {
						live.Vars[key] = tc.readback
					}
					return validInspect(t, &live, "running")
				},
				deploy: func(app *runtime.App) error {
					deployments++
					return s.SaveVars(app.Overrides)
				},
				replace: func(string) error { installs++; return nil },
			}
			for _, dry := range []bool{true, false} {
				err := executeUpgrade(s, kit, path, dry, ops)
				failed := tc.saved != start || (!dry && tc.readback != start)
				if (err != nil) != failed {
					t.Errorf("dry=%t: expected rejection=%t, got %v", dry, failed, err)
				}
				if err != nil && (!strings.Contains(err.Error(), "mismatch for "+component) ||
					strings.Contains(err.Error(), "private-setting") || strings.Contains(err.Error(), start) || strings.Contains(err.Error(), later)) {
					t.Errorf("unexpected or unredacted error: %v", err)
				}
				record, err := s.LoadUpgrade()
				if err != nil {
					t.Fatal(err)
				}
				switch {
				case dry || tc.saved != start:
					if deployments != 0 || installs != 0 || record != nil {
						t.Error("preflight mutated the deployment, CLI or journal")
					}
				case tc.readback != start:
					if deployments != 1 || installs != 0 || record == nil || record.Phase != "deploying" {
						t.Error("readback drift did not stop CLI replacement")
					}
				default:
					if deployments != 1 || installs != 1 || record == nil || record.Phase != "completed" {
						t.Error("matching setting did not complete the upgrade")
					}
				}
			}
		})
	}
}

func TestOfflineUpgradeReleaseIdentity(t *testing.T) {
	r, _ := upgradeFixture(t, "0.9.0", "b")
	old, _ := upgradeFixture(t, "0.7.1", "a")
	r.Components["aivision-be"] = old.Components["aivision-be"]
	if !r.valid() {
		t.Fatal("reused image should be checked against its recorded component build")
	}
	for _, tc := range []string{"reused", "wrong backend", "wrong frontend", "wrong release", "unexpected redirect"} {
		t.Run(tc, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
				if req.URL.Path != "/api/v1/version" || req.Method != http.MethodGet {
					t.Errorf("unexpected request %s %s", req.Method, req.URL.Path)
				}
				parts := maps.Clone(r.Components)
				actual := parts["aivision-be"]
				expected := map[string]any{"product_version": r.Version, "channel": r.Channel, "source_sha": r.Source, "build_id": r.Build,
					"components": parts}
				switch tc {
				case "wrong backend":
					actual.Source = r.Source
				case "wrong frontend":
					parts["aivision-fe"] = old.Components["aivision-fe"]
				case "wrong release":
					expected["source_sha"] = old.Source
				case "unexpected redirect":
					http.Redirect(w, req, "/other", http.StatusFound)
					return
				}
				json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"expected": expected, "backend": actual}})
			}))
			defer server.Close()
			if err := verifyVersion(server.URL, r); (err == nil) != (tc == "reused") {
				t.Fatalf("unexpected version check result: %v", err)
			}
		})
	}
}

func TestOfflineUpgradeRejectsAmbiguousOrUncommittedDeployment(t *testing.T) {
	s, kit, path := managedFixture(t)
	if selected, err := selectedInstallation(s.Workdir, ""); err != nil || selected.Namespace != s.Namespace {
		t.Fatalf("cannot discover managed deployment: %v", err)
	}
	other := state.NewState(s.Workdir, "another")
	if err := other.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	if err := other.SaveMeta(state.DeployMeta{Namespace: other.Namespace}); err != nil {
		t.Fatal(err)
	}
	if _, err := selectedInstallation(s.Workdir, ""); err == nil {
		t.Fatal("ambiguous target")
	}
	var calls int
	ops := upgradeOperations{
		check:   func(*runtime.App) error { return nil },
		inspect: func(app *runtime.App) inspectObject { return validInspect(t, app, "before") },
		verify:  func(*runtime.App, upgradeRelease) error { return nil },
		deploy:  func(*runtime.App) error { calls++; return nil },
		replace: func(string) error { t.Fatal("replaced CLI before confirming saved settings"); return nil },
	}
	for range 2 {
		if err := executeUpgrade(s, kit, path, false, ops); err == nil {
			t.Fatal("accepted old saved settings")
		}
	}
	if calls != 1 {
		t.Fatalf("repeated interrupted deployment %d times", calls)
	}
}
