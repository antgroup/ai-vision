//go:build !windows

package upgrade

import (
	"encoding/json"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

const (
	historyStartKey   = "AIVISION_NATIVE_TRACE_HISTORY_START"
	maxWindowsKey     = "AIVISION_NATIVE_TRACE_MAX_WINDOWS"
	futureSkewKey     = "AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS"
	fixedHistoryStart = "2026-10-01T00:00:00Z"
	laterHistoryStart = "2026-12-01T00:00:00Z"
)

func testInstance(t *testing.T) (*state.State, *state.DeployMeta, string) {
	t.Helper()
	s := state.NewState(t.TempDir(), "original")
	must(t, s.EnsureDirs())
	meta := state.DeployMeta{Namespace: s.Namespace, DatastoreBackend: "oceanbase", Blueprint: "(built-in)",
		Discovered: map[string]string{"ORG_ID": "test-org"}, Components: map[string]string{}, Containers: map[string]string{}}
	for _, role := range components.All() {
		meta.Containers[role.LegacyName] = role.DockerName
		meta.Components[role.LegacyName] = "container"
	}
	must(t, s.SaveMeta(meta))
	must(t, s.SaveVars(map[string]string{}))
	return s, &meta, string(read(t, "../../../blueprints/aivision.yaml"))
}

func TestAdmissionRejectsUnsupportedDeploymentBeforeDocker(t *testing.T) {
	s, meta, embedded := testInstance(t)
	kit := &releasekit.Kit{Manifest: &releasekit.Manifest{Identity: releasekit.Identity{Version: candidate}}}
	for _, test := range []struct{ version, reason string }{
		{"0.6.1", "predates v0.7.1"}, {"0.9.0", "forward-only"}, {"1.1.0", "forward-only"}, {candidate, "different release"},
	} {
		vars, err := releasekit.ReadVars("fixture", fixtureVars(t, test.version, nil))
		must(t, err)
		must(t, s.SaveVars(vars))
		if _, err := admit(t.Context(), s, embedded, kit, ""); err == nil || !strings.Contains(err.Error(), test.reason) {
			t.Fatalf("%s admission returned %v", test.version, err)
		}
	}
	for _, vars := range []map[string]string{{"OB_MANAGED": "false"}, {"OB_BACKEND": "seekdb"}, {"OB_HOST": "external.invalid"}, {"MYSQL_HEALTH_CMD": "untrusted hook"}} {
		if _, err := targetApp(t.Context(), s, embedded, meta, vars); err == nil {
			t.Fatal("accepted an excluded datastore")
		}
	}
	meta.Blueprint = "custom.yaml"
	must(t, s.SaveMeta(*meta))
	if _, err := Discover(t.Context(), embedded, s.Workdir, s.Namespace); err == nil {
		t.Fatal("accepted a custom blueprint")
	}
	must(t, os.WriteFile(filepath.Join(s.StateDir, ".compose-state.json"), []byte("{}"), 0600))
	if _, err := Discover(t.Context(), embedded, s.Workdir, s.Namespace); err == nil {
		t.Fatal("accepted conflicting Compose ownership")
	}
	if _, err := Discover(t.Context(), embedded, s.Workdir, "../other"); err == nil {
		t.Fatal("accepted an invalid selector")
	}
	must(t, os.Remove(filepath.Join(s.StateDir, ".compose-state.json")))
	meta.Blueprint = "(built-in)"
	must(t, s.SaveMeta(*meta))
	other := state.NewState(s.Workdir, "other")
	must(t, other.EnsureDirs())
	must(t, other.SaveMeta(*meta))
	if _, err := Discover(t.Context(), embedded, s.Workdir, ""); err == nil {
		t.Fatal("guessed a namespace")
	}
}

func TestConnectionAndResourceDrift(t *testing.T) {
	s, meta, embedded := testInstance(t)
	app, err := targetApp(t.Context(), s, embedded, meta, map[string]string{"OB_TENANT_PASSWORD": "fixture-private"})
	must(t, err)
	o := &operation{app: app}
	for _, test := range []struct{ role, key string }{
		{"backend", "DB_HOST"}, {"backend", "DB_PASSWORD"}, {"backend", "SECRET_KEY"},
		{"diagnosis", "AGENTLENS_OB_URL"}, {"diagnosis", "SIGNOZ_OB_URL"},
		{"data-backend", "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN"}, {"data-backend", "SIGNOZ_TELEMETRYSTORE_PROVIDER"},
	} {
		c := *app.BP.Component(components.Legacy(test.role))
		cfg := *fakeImage("repo/" + test.role + "@digest").Config
		must(t, o.checkConfig(c, cfg, true))
		for key, val := range app.ResolveEnv(c, app.ComponentVars(c)) {
			if key == test.key {
				val = "fixture-private-drift"
			}
			cfg.Env = append(cfg.Env, key+"="+val)
		}
		err := o.checkConfig(c, cfg, false)
		if err == nil || strings.Contains(err.Error(), "fixture-private") {
			t.Fatalf("failed to reject or redact %s", test.key)
		}
	}
	c := *app.BP.Component("signoz-ob")
	fresh := func() *container {
		item := fixtureRun([]string{"--name", "signoz-ob", "--network", "ob-net",
			"--label", "io.aivision.product=aivision", "--label", "io.aivision.component=data-backend",
			"--label", "aivision.forge.namespace=original", "--label", "aivision.forge.component=signoz-ob",
			"-p", "127.0.0.1:18091:8080", "--mount", "type=bind,source=" + app.Vars["SIGNOZ_METASTORE_DIR"] + ",target=/var/lib/signoz"})
		item.State.Running = true
		return &item.container
	}
	must(t, o.checkResources(c, fresh()))
	for name, change := range map[string]func(*container){
		"wrong bind":          func(l *container) { l.Mounts[0].Source = "/elsewhere" },
		"read-only metastore": func(l *container) { l.Mounts[0].RW = false },
		"additional network":  func(l *container) { l.NetworkSettings.Networks["other"] = nil },
		"changed name":        func(l *container) { l.Name = "/another" },
		"changed port":        func(l *container) { l.NetworkSettings.Ports["8080/tcp"][0].HostPort = "7777" },
		"changed namespace":   func(l *container) { l.Config.Labels["aivision.forge.namespace"] = "elsewhere" },
	} {
		t.Run(name, func(t *testing.T) {
			live := fresh()
			change(live)
			if err := o.checkResources(c, live); err == nil {
				t.Fatal("accepted a drifted container")
			}
		})
	}
}

func TestNativeTraceHistoryStart(t *testing.T) {
	checkHistorySetting(t, historyStartKey, "", fixedHistoryStart, laterHistoryStart)
}

func TestNativeTraceHistoryLimits(t *testing.T) {
	t.Run("max-windows", func(t *testing.T) {
		checkHistorySetting(t, maxWindowsKey, "120", "137", "2")
	})
	t.Run("future-skew", func(t *testing.T) {
		checkHistorySetting(t, futureSkewKey, "300", "917", "0")
	})
}

func checkHistorySetting(t *testing.T, key, fallback, fixed, changed string) {
	t.Helper()
	s, meta, embedded := testInstance(t)
	for _, tc := range []struct {
		name, saved, live string
		match, missing    bool
	}{
		{name: "matching", saved: fixed, live: fixed, match: true},
		{name: "default", live: fallback, match: true},
		{name: "saved-changed", saved: changed, live: fixed},
		{name: "saved-missing", live: fixed},
		{name: "readback-changed", saved: fixed, live: changed},
		{name: "readback-missing", saved: fixed, missing: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			vars := map[string]string{}
			if key != historyStartKey {
				vars[historyStartKey] = fixedHistoryStart
			}
			if tc.saved != "" {
				vars[key] = tc.saved
			}
			app, err := targetApp(t.Context(), s, embedded, meta, vars)
			must(t, err)
			c := *app.BP.Component("be")
			env := app.ResolveEnv(c, app.ComponentVars(c))
			delete(env, key)
			if !tc.missing {
				env[key] = tc.live
			}
			cfg := *fakeImage("repo/backend@digest").Config
			for key, value := range env {
				cfg.Env = append(cfg.Env, key+"="+value)
			}
			err = (&operation{app: app}).checkConfig(c, cfg, false)
			if tc.match {
				must(t, err)
			} else if err == nil || err.Error() != "private setting "+key+" differs from the deployment" {
				t.Fatal("expected a redacted trace history mismatch")
			}
		})
	}
}

func TestPublishedWildcardDoesNotWidenLoopback(t *testing.T) {
	live := fixtureRun([]string{"-p", ":4318:4318"})
	live.NetworkSettings.Ports = portBindings{"4318/tcp": {{"0.0.0.0", "4318"}, {"::", "4318"}}}
	if !live.checkPorts([]string{":4318:4318"}) {
		t.Fatal("dual-stack publication no longer matches an unspecified bind")
	}
	live.HostConfig.PortBindings["4318/tcp"][0].HostIP = "127.0.0.1"
	if live.checkPorts([]string{"127.0.0.1:4318:4318"}) {
		t.Fatal("public wildcard exposure passed a loopback-only plan")
	}
}

func TestVersionRequiresObservedBackendAndExpectedBuilds(t *testing.T) {
	vars, err := releasekit.ReadVars("fixture", fixtureVars(t, candidate, nil))
	must(t, err)
	m, err := releasekit.Installed(vars)
	must(t, err)
	for _, drift := range []string{"", "backend", "frontend", "identity"} {
		builds := maps.Clone(m.Builds)
		backend := builds["aivision-be"]
		info := m.Identity
		switch drift {
		case "backend":
			backend.ID = "mismatch"
		case "frontend":
			delete(builds, "aivision-fe")
		case "identity":
			info.Source = "mismatch"
		}
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"scope": "responding_instance", "backend": backend,
				"expected": map[string]any{"product_version": info.Version, "source_sha": info.Source, "build_id": info.Build, "channel": info.Channel, "components": builds}}})
		}))
		endpoint, err := versionEndpoint(server.URL, "")
		must(t, err)
		err = verifyVersion(t.Context(), endpoint, m)
		server.Close()
		if (err == nil) != (drift == "") {
			t.Errorf("drift=%q returned %v", drift, err)
		}
	}
}

func TestCLIReplacementRejectsShadowAndRevertsFailedReadback(t *testing.T) {
	dir, other, source := t.TempDir(), t.TempDir(), t.TempDir()
	host := filepath.Join(dir, "aiv")
	old := []byte("#!/bin/sh\necho 'aiv 0.7.1'\n")
	must(t, os.WriteFile(host, old, 0755))
	must(t, os.Link(host, filepath.Join(other, "aiv")))
	t.Setenv("PATH", other+":"+dir+":"+os.Getenv("PATH"))
	if _, err := checkHostPath(host); err == nil {
		t.Fatal("accepted a shadowing hard link")
	}
	t.Setenv("PATH", dir)
	kit := &releasekit.Kit{Source: source, Dir: source, Manifest: &releasekit.Manifest{Identity: releasekit.Identity{Version: candidate}}}
	must(t, os.WriteFile(kit.Binary(), []byte("#!/bin/sh\ncase \"$0\" in */.aiv-install-*/aiv) echo 'aiv "+candidate+"';; *) exit 1;; esac\n"), 0755))
	digest, err := releasekit.BinaryDigest(kit.Binary())
	must(t, err)
	kit.Hashes = map[string]string{"aiv": digest}
	err = replaceCLI(t.Context(), kit, host, t.TempDir())
	if err == nil || !strings.Contains(err.Error(), "restored") || string(read(t, host)) != string(old) {
		t.Fatalf("failed to revert: %v", err)
	}
}
