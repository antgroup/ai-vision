//go:build !windows

package upgrade

import (
	"archive/tar"
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"debug/buildinfo"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	goruntime "runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
	"gopkg.in/yaml.v3"
)

const candidate = "0.9.0-rc.1"

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func read(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	must(t, err)
	return data
}

func build(t *testing.T, path, version string) {
	t.Helper()
	cmd := exec.Command("go", "build", "-mod=vendor", "-ldflags", "-X github.com/antgroup/ai-vision/aivision-cli/internal/cli.Version="+version, "-o", path, ".")
	cmd.Dir = "../../.."
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build test CLI: %s", out)
	}
}

// The only real services in this test are temporary loopback HTTP servers.
// Product metadata, Docker objects and the candidate build are fixtures.
func fixtureVars(t *testing.T, version string, binary []byte) []byte {
	t.Helper()
	m := releasekit.Manifest{Repository: releasekit.Repository, Tag: "v" + version, Images: map[string]string{}, Builds: map[string]releasekit.Build{},
		Databases: map[string]string{"oceanbase": "oceanbase/oceanbase-ce@sha256:" + strings.Repeat("a", 64), "seekdb": "oceanbase/seekdb@sha256:" + strings.Repeat("b", 64)}}
	m.Version, m.Channel, m.Source, m.Build = version, "stable", strings.Repeat("1", 40), "test.1"
	if info, err := buildinfo.Read(bytes.NewReader(binary)); err == nil {
		for _, setting := range info.Settings {
			if setting.Key == "vcs.revision" {
				m.Source = setting.Value
			}
		}
	}
	if version == candidate {
		m.Channel = "rc"
	}
	values := map[string]string{"OB_BACKEND": "oceanbase", "OB_IMAGE": m.Databases["oceanbase"]}
	for key, role := range components.ServiceImageComponents() {
		digest := fmt.Sprintf("sha256:%x", sha256.Sum256([]byte(version+role.ID)))
		ref := components.ProductImageRegistry + "/" + role.ID + "@" + digest
		values[key], m.Images[role.DockerName] = ref, ref
		if role.ID == "data-backend" {
			m.Mirror = map[string]string{"mirror_ref": ref, "upstream_ref": "ghcr.io/ob-labs/signoz-ob@" + digest}
			continue
		}
		m.Builds[role.DockerName] = releasekit.Build{Schema: 1, Component: role.DockerName, Version: version, ComponentVersion: json.RawMessage(fmt.Sprintf("%q", version)), Source: m.Source,
			ID: m.Build, BuiltAt: "2026-12-01T01:02:03Z", Channel: m.Channel, Dirty: new(bool)}
	}
	data, err := json.Marshal(m)
	must(t, err)
	values[releasekit.ManifestVar] = base64.StdEncoding.EncodeToString(data)
	encoded, err := yaml.Marshal(values)
	must(t, err)
	return encoded
}

func makeKit(t *testing.T, dir string, exe []byte) {
	t.Helper()
	var archive bytes.Buffer
	gz, err := gzip.NewWriterLevel(&archive, gzip.BestSpeed)
	must(t, err)
	files := tar.NewWriter(gz)
	must(t, files.WriteHeader(&tar.Header{Name: "aiv", Mode: 0755, Size: int64(len(exe))}))
	_, err = files.Write(exe)
	must(t, err)
	must(t, files.Close())
	must(t, gz.Close())
	name, err := releasekit.Archive(goruntime.GOOS, goruntime.GOARCH)
	must(t, err)
	vars := fixtureVars(t, candidate, exe)
	values, err := releasekit.ReadVars("fixture", vars)
	must(t, err)
	raw, err := base64.StdEncoding.DecodeString(values[releasekit.ManifestVar])
	must(t, err)
	var sums bytes.Buffer
	for path, data := range map[string][]byte{name: archive.Bytes(), "release-manifest.json": raw, "release-images.vars.yaml": vars} {
		must(t, os.WriteFile(filepath.Join(dir, path), data, 0600))
		fmt.Fprintf(&sums, "%x  %s\n", sha256.Sum256(data), path)
	}
	must(t, os.WriteFile(filepath.Join(dir, "SHA256SUMS"), sums.Bytes(), 0600))
}

func fixtureHTTP(t *testing.T, dockerPath string) string {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/version" {
			w.WriteHeader(http.StatusOK)
			return
		}
		c := loadDocker(dockerPath).Containers["aivision-be"]
		for _, row := range c.Config.Env {
			if encoded, ok := strings.CutPrefix(row, releasekit.ManifestVar+"="); ok {
				raw, _ := base64.StdEncoding.DecodeString(encoded)
				var m releasekit.Manifest
				json.Unmarshal(raw, &m)
				json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
					"scope": "responding_instance", "backend": m.Builds["aivision-be"],
					"expected": map[string]any{"product_version": m.Version, "source_sha": m.Source, "build_id": m.Build, "channel": m.Channel,
						"components": map[string]any{"aivision-be": m.Builds["aivision-be"], "aivision-fe": m.Builds["aivision-fe"]}}}})
				return
			}
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	t.Cleanup(server.Close)
	return strings.TrimPrefix(server.URL, "http://127.0.0.1:")
}

func runCLI(t *testing.T, dir string, ok bool, contains string, args ...string) string {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, args[0], args[1:]...)
	cmd.Dir = dir
	out, err := cmd.CombinedOutput()
	if bytes.Contains(out, []byte("fixture-private")) || bytes.Contains(out, []byte("ambient-secret")) {
		t.Fatal("private configuration leaked to CLI output")
	}
	if ok != (err == nil) || !strings.Contains(string(out), contains) {
		t.Fatalf("unexpected result for %s: %v\n%s", args[1], err, out)
	}
	return string(out)
}

func snapshot(t *testing.T, root string) map[string]string {
	t.Helper()
	result := map[string]string{}
	must(t, filepath.Walk(root, func(path string, info os.FileInfo, err error) error {
		if err != nil {
			return err
		}
		if info.Mode().IsRegular() {
			result[path] = fmt.Sprintf("%d %s %x", info.ModTime().UnixNano(), info.Mode(), sha256.Sum256(read(t, path)))
		} else {
			result[path] = info.Mode().String()
		}
		return nil
	}))
	return result
}

func fixtureLabels(t *testing.T, releases ...string) map[string]map[string]string {
	labels := map[string]map[string]string{}
	for _, path := range releases {
		vars, err := releasekit.ReadVars(path, read(t, path))
		must(t, err)
		m, err := releasekit.Installed(vars)
		must(t, err)
		for name, build := range m.Builds {
			labels[m.Images[name]] = map[string]string{
				"org.opencontainers.image.version":  build.Version,
				"org.opencontainers.image.revision": build.Source,
				"io.aivision.build-id":              build.ID,
			}
		}
	}
	return labels
}

type deploymentFixture struct {
	state                       *state.State
	docker, host, launcher, kit string
}

func (f deploymentFixture) run(t *testing.T, ok bool, want string, flags ...string) string {
	t.Helper()
	args := []string{f.launcher, "upgrade", "--from-dir", f.kit, "--workdir", f.state.Workdir}
	return runCLI(t, filepath.Dir(f.docker), ok, want, append(args, flags...)...)
}

func (f deploymentFixture) stage(t *testing.T, want string) record {
	t.Helper()
	var rec record
	path := filepath.Join(f.state.StateDir, "upgrade", recordName)
	must(t, json.Unmarshal(read(t, path), &rec))
	if rec.Stage != want {
		t.Fatalf("expected %s, got %s", want, rec.Stage)
	}
	t.Logf("stage=%s", rec.Stage)
	return rec
}

func (f deploymentFixture) dryRun(t *testing.T, want string) {
	t.Helper()
	work, kit, docker := snapshot(t, f.state.Workdir), snapshot(t, f.kit), loadDocker(f.docker)
	t.Log(strings.TrimSpace(f.run(t, true, want, "--dry-run")))
	if !maps.Equal(snapshot(t, f.state.Workdir), work) || !maps.Equal(snapshot(t, f.kit), kit) || !reflect.DeepEqual(loadDocker(f.docker), docker) {
		t.Fatal("dry run changed deployment state, caller kit or Docker inventory")
	}
}

func (f deploymentFixture) unchanged(t *testing.T, ok bool, want, flag string) {
	t.Helper()
	// The deployment directory includes the fake Docker inventory and
	// event log. The tools root includes the writable host CLI and kit.
	base := filepath.Dir(f.docker)
	deployment, binaries := snapshot(t, base), snapshot(t, filepath.Dir(f.kit))
	output := f.run(t, ok, want, flag)
	if strings.Contains(output, fixedHistoryStart) || strings.Contains(output, laterHistoryStart) {
		t.Fatal("trace history start values leaked to the CLI")
	}
	if !maps.Equal(snapshot(t, base), deployment) || !maps.Equal(snapshot(t, filepath.Dir(f.kit)), binaries) {
		t.Fatal("upgrade changed containers, state, host CLI or release kit")
	}
	t.Logf("%s matched %q with identical Docker, deployment, CLI and kit snapshots", flag, want)
}

func TestUpgradeThroughCLI(t *testing.T) {
	if testing.Short() {
		t.Skip("builds two CLIs and runs a simulated Docker lifecycle")
	}
	root := t.TempDir()
	tools, kit := filepath.Join(root, "bin"), filepath.Join(root, "candidate")
	must(t, os.Mkdir(tools, 0700))
	must(t, os.Mkdir(kit, 0700))
	launcher, target := filepath.Join(root, "launcher"), filepath.Join(kit, "aiv")
	build(t, launcher, "dev")
	build(t, target, candidate)
	makeKit(t, kit, read(t, target))
	exe, err := os.Executable()
	must(t, err)
	must(t, os.Symlink(exe, filepath.Join(tools, "docker")))
	t.Setenv("PATH", tools+":"+os.Getenv("PATH"))
	t.Setenv("DOCKER_BIN", filepath.Join(tools, "docker"))
	t.Setenv("DOCKER_DEFAULT_PLATFORM", "linux/amd64")
	t.Setenv("GORACE", "atexit_sleep_ms=0")
	for _, row := range os.Environ() {
		key, _, _ := strings.Cut(row, "=")
		if strings.HasPrefix(key, "AIV_VAR_") {
			t.Setenv(key, "")
			must(t, os.Unsetenv(key))
		}
	}
	baseline, release := launcher, filepath.Join(root, "baseline.yaml")
	if dir := os.Getenv("AIV_TEST_UPGRADE_BASELINE"); dir != "" {
		baseline, release = filepath.Join(dir, "aiv"), filepath.Join(dir, "release-images.vars.yaml")
		runCLI(t, root, true, "aiv 0.7.1", baseline, "--version")
		t.Log("Source CLI and vars: operator-supplied v0.7.1. Docker, HTTP and 0.9.0-rc.1 are fixtures.")
	} else {
		must(t, os.WriteFile(release, fixtureVars(t, "0.7.1", nil), 0600))
		t.Log("Source: dev CLI with synthetic v0.7.1 manifest. Docker, HTTP and 0.9.0-rc.1 are fixtures.")
	}

	setup := func(t *testing.T, castFlags ...string) deploymentFixture {
		t.Helper()
		base := t.TempDir()
		host := filepath.Join(tools, "aiv")
		must(t, os.Symlink(baseline, host))
		t.Cleanup(func() { os.Remove(host) })
		docker := filepath.Join(base, "docker.json")
		labels := fixtureLabels(t, release, filepath.Join(kit, "release-images.vars.yaml"))
		(&dockerFixture{Containers: map[string]*fixtureContainer{}, Labels: labels}).save(docker)
		t.Setenv("TEST_DOCKER_STATE", docker)
		work := filepath.Join(base, "work")
		s := state.NewState(work, "example")
		sourceArgs := []string{baseline, "cast", "--namespace", "example", "--workdir", work, "--vars-file", release,
			"--var", "IMAGE_PULL=always", "--var", "SECRET_KEY=fixture-private", "--var", "DOCKER_NETWORK=demo-net"}
		for _, port := range []string{"FE_PORT", "BE_PORT", "AGENTLENS_PORT"} {
			sourceArgs = append(sourceArgs, "--var", port+"="+fixtureHTTP(t, docker))
		}
		runCLI(t, base, true, "deploy complete", append(sourceArgs, castFlags...)...)
		t.Setenv("TEST_LOCAL_ONLY", "1")
		t.Setenv("AIV_VAR_SECRET_KEY", "ambient-secret")
		t.Setenv("AIV_VAR_FE_PORT", "1")
		return deploymentFixture{state: s, docker: docker, host: host, launcher: launcher, kit: kit}
	}

	t.Run("success", func(t *testing.T) {
		f := setup(t)
		must(t, os.Remove(f.host))
		must(t, os.WriteFile(f.host, read(t, baseline), 0755))
		pins, err := releasekit.ReadVars("fixture", read(t, filepath.Join(kit, "release-images.vars.yaml")))
		must(t, err)
		t.Setenv("TEST_MISSING_IMAGE", pins["FE_IMAGE"])
		t.Setenv("TEST_ALLOW_PULL", pins["FE_IMAGE"])
		before := loadDocker(f.docker)
		t.Log(strings.TrimSpace(runCLI(t, filepath.Dir(f.docker), true, "Permanent CLI: updated",
			target, "upgrade", "--from-dir", kit, "--namespace", "example", "--workdir", f.state.Workdir, "--yes")))
		f.stage(t, completed)
		after := loadDocker(f.docker)
		events := after.Events[len(before.Events):]
		if len(events) < 2 || events[0] != "pull" || events[1] != "kill aivision-fe" || after.Cached != pins["FE_IMAGE"] {
			t.Fatal("missing image was not prepared before shutdown")
		}
		if !bytes.Equal(read(t, f.host), read(t, target)) {
			t.Fatal("installed CLI differs from the target archive")
		}
	})

	t.Run("native-trace-history-start", func(t *testing.T) {
		f := setup(t, "--var", historyStartKey+"="+fixedHistoryStart,
			"--var", maxWindowsKey+"=137", "--var", futureSkewKey+"=917")
		// Make CLI replacement possible, so a refusal must come from preflight.
		must(t, os.Remove(f.host))
		must(t, os.WriteFile(f.host, read(t, baseline), 0755))
		checkHistory := func(t *testing.T) map[string]string {
			t.Helper()
			saved, err := f.state.LoadVars()
			must(t, err)
			be := loadDocker(f.docker).Containers["aivision-be"]
			if be == nil || !be.State.Running {
				t.Fatal("missing running backend")
			}
			for key, value := range map[string]string{historyStartKey: fixedHistoryStart, maxWindowsKey: "137", futureSkewKey: "917"} {
				if saved[key] != value || !slices.Contains(be.Config.Env, key+"="+value) {
					t.Fatalf("saved and running backend must retain %s", key)
				}
			}
			return saved
		}
		original := checkHistory(t)
		for _, tc := range []struct{ name, key, value string }{
			{"saved-later", historyStartKey, laterHistoryStart},
			{"saved-missing", historyStartKey, ""},
			{"max-windows-changed", maxWindowsKey, "2"},
			{"max-windows-missing", maxWindowsKey, ""},
			{"future-skew-changed", futureSkewKey, "0"},
			{"future-skew-missing", futureSkewKey, ""},
		} {
			t.Run(tc.name, func(t *testing.T) {
				saved := maps.Clone(original)
				if tc.value == "" {
					delete(saved, tc.key)
				} else {
					saved[tc.key] = tc.value
				}
				must(t, f.state.SaveVars(saved))
				refusal := "upgrade preflight: backend: private setting " + tc.key
				t.Run("dry-run", func(t *testing.T) { f.unchanged(t, false, refusal, "--dry-run") })
				t.Run("apply", func(t *testing.T) { f.unchanged(t, false, refusal, "--yes") })
			})
		}
		t.Run("matching", func(t *testing.T) {
			must(t, f.state.SaveVars(original))
			f.unchanged(t, true, "Dry run complete", "--dry-run")
			f.run(t, true, "Permanent CLI: updated", "--yes")
			f.stage(t, completed)
			checkHistory(t)
			f.unchanged(t, true, "Already up to date", "--yes")
		})
	})

	t.Run("trace-limits-readback", func(t *testing.T) {
		for _, key := range []string{maxWindowsKey, futureSkewKey} {
			t.Run(key, func(t *testing.T) {
				f := setup(t, "--var", historyStartKey+"="+fixedHistoryStart,
					"--var", maxWindowsKey+"=137", "--var", futureSkewKey+"=917")
				must(t, os.Remove(f.host))
				must(t, os.WriteFile(f.host, read(t, baseline), 0755))
				host := snapshot(t, filepath.Dir(f.host))
				t.Setenv("TEST_DROP_BACKEND_SETTING", key)
				f.run(t, false, "backend: private setting "+key+" differs from the deployment", "--yes")
				f.stage(t, verifying)
				if !maps.Equal(snapshot(t, filepath.Dir(f.host)), host) {
					t.Fatal("failed target readback changed the host CLI")
				}
				f.unchanged(t, false, "backend: private setting "+key, "--yes")
			})
		}
	})

	t.Run("removed-after-failed-stop", func(t *testing.T) {
		f := setup(t, "--var", historyStartKey+"="+fixedHistoryStart)
		before := loadDocker(f.docker)
		// An unjournaled deployment always needs the live source containers.
		missing := loadDocker(f.docker)
		delete(missing.Containers, "aivision-be")
		missing.save(f.docker)
		f.unchanged(t, false, "cannot verify backend container", "--yes")
		before.save(f.docker)

		t.Setenv("TEST_FAIL_STOP", "aivision-be")
		output := f.run(t, false, "failed during stopping", "--yes")
		if !strings.Contains(output, "Keep the stop record") {
			t.Fatal("failed shutdown must explain how to retain recovery evidence")
		}
		rec := f.stage(t, stopping)
		failed := loadDocker(f.docker)
		backend := failed.Containers["aivision-be"]
		if backend.State.Running || !backend.State.OOMKilled || !failed.Containers["oceanbase"].State.Running ||
			rec.SourceIDs["be"] != backend.ID {
			t.Fatal("expected a failed backend stop before any database shutdown")
		}
		gate := filepath.Join(f.state.StateDir, "lifecycle-stops", "backend.json")
		evidence := read(t, gate)
		var pending map[string]string
		must(t, json.Unmarshal(evidence, &pending))
		if pending["component"] != "backend" || pending["container_id"] != backend.ID {
			t.Fatal("missing exact pending stop evidence")
		}
		t.Setenv("TEST_FAIL_STOP", "")
		f.unchanged(t, false, "backend failed shutdown", "--yes")
		runCLI(t, filepath.Dir(f.docker), true, "", filepath.Join(tools, "docker"), "rm", backend.ID)

		// Reject unrelated absence, stale or missing evidence and a rename
		// which leaves the original ID addressable under a different name.
		removed := loadDocker(f.docker)
		invalid := loadDocker(f.docker)
		invalid.Containers["renamed"] = backend
		invalid.save(f.docker)
		f.unchanged(t, false, "cannot confirm removal", "--yes")
		delete(invalid.Containers, "renamed")
		replacement := *backend
		replacement.ID = strings.Repeat("a", 64)
		invalid.Containers["aivision-be"] = &replacement
		invalid.save(f.docker)
		f.unchanged(t, false, "backend container identity changed", "--yes")
		delete(invalid.Containers, "aivision-be")
		delete(invalid.Containers, "oceanbase")
		invalid.save(f.docker)
		f.unchanged(t, false, "missing database", "--yes")
		removed.save(f.docker)
		must(t, os.Remove(gate))
		f.unchanged(t, false, "pending stop record", "--dry-run")
		for _, stale := range []map[string]string{
			{"component": "backend", "container_id": before.Containers["agentlens"].ID},
			{"component": "frontend", "container_id": backend.ID},
		} {
			data, err := json.Marshal(stale)
			must(t, err)
			must(t, os.WriteFile(gate, data, 0600))
			f.unchanged(t, false, "does not identify the original backend", "--yes")
		}
		must(t, os.WriteFile(gate, evidence, 0600))
		f.dryRun(t, "Matching interrupted deployment requires a guarded restart")

		// A second fault must not consume the evidence for the first one.
		t.Setenv("TEST_FAIL_STOP", "antcollector-gw")
		f.run(t, false, "failed during stopping", "--yes")
		f.stage(t, stopping)
		if !bytes.Equal(read(t, gate), evidence) {
			t.Fatal("a later stop failure lost the original removal evidence")
		}
		repaired := loadDocker(f.docker)
		gateway := repaired.Containers["antcollector-gw"]
		if !gateway.State.OOMKilled || !repaired.Containers["oceanbase"].State.Running {
			t.Fatal("second stop failure did not retain the database")
		}
		// The operator repairs the same gateway and stops it cleanly.
		gateway.State.OOMKilled = false
		repaired.save(f.docker)
		t.Setenv("TEST_FAIL_STOP", "")
		f.run(t, true, "skipped", "--yes", "--no-cli-replace")
		f.stage(t, completed)
		after := loadDocker(f.docker)
		if len(after.Containers) != 6 || after.Containers["aivision-be"].ID == backend.ID ||
			after.Containers["oceanbase"].Image != before.Containers["oceanbase"].Image ||
			!reflect.DeepEqual(after.Containers["oceanbase"].Mounts, before.Containers["oceanbase"].Mounts) {
			t.Fatal("recovery did not restore the backend on the original database and storage")
		}
		for _, name := range []string{"backend.json", "ingest-gateway.json"} {
			if _, err := os.Stat(filepath.Join(filepath.Dir(gate), name)); !os.IsNotExist(err) {
				t.Fatal("completed recovery retained a failed stop gate")
			}
		}
		t.Log("Recovered the removed backend and repaired gateway after consecutive stop failures. Verified the original OceanBase image and both mounts.")
	})

	t.Run("locks", func(t *testing.T) {
		f := setup(t)
		// Existing clients use this lock. Make it present on an authentic
		// v0.7.1 baseline too, then pause the upgrade at confirmation.
		release, err := f.state.AcquireDeploymentLock()
		must(t, err)
		release()
		work := snapshot(t, f.state.Workdir)
		selectors := []string{"--workdir", f.state.Workdir, "--namespace", f.state.Namespace}
		ctx, cancel := context.WithTimeout(t.Context(), 45*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, target, append([]string{"upgrade", "--from-dir", kit}, selectors...)...)
		cmd.Dir = filepath.Dir(f.docker)
		input, err := cmd.StdinPipe()
		must(t, err)
		output, err := cmd.StdoutPipe()
		must(t, err)
		must(t, cmd.Start())
		defer func() { input.Close(); cmd.Wait() }()
		scanner := bufio.NewScanner(output)
		waiting := false
		for scanner.Scan() {
			if strings.Contains(scanner.Text(), "exclusive maintenance access") {
				waiting = true
				break
			}
		}
		if !waiting {
			t.Fatal("upgrade did not reach confirmation")
		}
		blocked := make(chan bool, 1)
		go func() {
			release, err := state.AcquireDriverOwnershipLock(f.state.StateDir)
			if err == nil {
				release()
			}
			blocked <- err != nil && strings.Contains(err.Error(), "timed out waiting")
		}()
		var competitors []*exec.Cmd
		for _, action := range []string{"upgrade", "cast", "redeploy", "destroy"} {
			args := append([]string{action}, selectors...)
			if action == "upgrade" {
				args = append(args, "--from-dir", kit, "--yes")
			}
			other := exec.CommandContext(ctx, target, args...)
			other.Dir = cmd.Dir
			other.Stderr = new(bytes.Buffer)
			must(t, other.Start())
			competitors = append(competitors, other)
		}
		for _, other := range competitors {
			if err := other.Wait(); err == nil || !strings.Contains(other.Stderr.(*bytes.Buffer).String(), "lock deployment") {
				t.Errorf("concurrent %s did not stop at the shared deployment lock", other.Args[1])
			}
		}
		if !<-blocked || !maps.Equal(work, snapshot(t, f.state.Workdir)) {
			t.Fatal("upgrade did not retain both locks through confirmation")
		}
	})

	t.Run("preflight", func(t *testing.T) {
		f := setup(t)
		base, work := filepath.Dir(f.docker), f.state.Workdir
		before, err := f.state.LoadVars()
		must(t, err)
		oldState, kitBefore, original := snapshot(t, work), snapshot(t, kit), loadDocker(f.docker)
		if dir := os.Getenv("AIV_TEST_UPGRADE_INCOMPATIBLE"); dir != "" {
			runCLI(t, base, false, "predates aiv upgrade", launcher, "upgrade", "--from-dir", dir, "--workdir", work, "--yes")
			t.Log("Rejected operator-supplied pre-Phase-1 kit.")
		}
		bad := t.TempDir()
		script := `#!/bin/sh
case "$1 $2" in
  '--version ') echo 'aiv %s';;
  'upgrade --capabilities') touch probed; echo '{"protocol":2,"upgrade_apply":true}';;
  *) touch applied;;
esac
`
		makeKit(t, bad, []byte(fmt.Sprintf(script, candidate)))
		reject := func(want string) {
			t.Helper()
			runCLI(t, base, false, want, launcher, "upgrade", "--from-dir", bad, "--workdir", work, "--yes")
		}
		reject("protocol")
		if _, err := os.Stat(filepath.Join(base, "probed")); err != nil {
			t.Fatal("target CLI was never probed")
		}
		if _, err := os.Stat(filepath.Join(base, "applied")); !os.IsNotExist(err) {
			t.Fatal("incompatible CLI invoked with --apply")
		}
		must(t, os.WriteFile(filepath.Join(bad, "release-images.vars.yaml"), []byte("changed"), 0600))
		reject("SHA-256 mismatch")
		must(t, os.Remove(filepath.Join(bad, "SHA256SUMS")))
		reject("release prepare strips both")
		targetVars, err := releasekit.ReadVars("fixture", read(t, filepath.Join(kit, "release-images.vars.yaml")))
		must(t, err)
		t.Setenv("TEST_MISSING_IMAGE", targetVars["FE_IMAGE"])
		f.run(t, false, "image unavailable", "--dry-run")
		f.run(t, false, "could not pull", "--yes")
		t.Setenv("TEST_MISSING_IMAGE", before["OB_IMAGE"])
		f.run(t, false, "original OceanBase digest", "--yes")
		t.Setenv("TEST_MISSING_IMAGE", "")
		if !reflect.DeepEqual(original, loadDocker(f.docker)) {
			t.Fatal("kit or image preflight failure changed Docker state")
		}
		drift := loadDocker(f.docker)
		drift.Labels[targetVars["FE_IMAGE"]]["io.aivision.build-id"] = "other"
		drift.save(f.docker)
		f.run(t, false, "image build differs", "--yes")
		if !maps.Equal(snapshot(t, work), oldState) || !maps.Equal(snapshot(t, kit), kitBefore) || !reflect.DeepEqual(drift, loadDocker(f.docker)) {
			t.Fatal("preflight failure modified the deployment or caller kit")
		}
	})

	t.Run("partial-and-persistence", func(t *testing.T) {
		f := setup(t)
		t.Setenv("TEST_FAIL_START", "aivision-be")
		f.run(t, false, "failed during applying", "--yes")
		f.stage(t, applying)
		t.Setenv("TEST_FAIL_START", "")
		path := filepath.Join(f.state.StateDir, "vars.json")
		must(t, os.Chmod(path, 0400))
		f.run(t, false, "vars.json is not writable", "--yes")
		f.stage(t, verifying)
		healthy := loadDocker(f.docker)
		must(t, os.Chmod(path, 0600))
		f.run(t, true, "skipped", "--yes", "--no-cli-replace")
		f.stage(t, completed)
		if !reflect.DeepEqual(healthy, loadDocker(f.docker)) {
			t.Fatal("repairing persistence restarted services")
		}
	})

	t.Run("cli-only", func(t *testing.T) {
		f := setup(t)
		before, err := f.state.LoadVars()
		must(t, err)
		original, kitBefore := loadDocker(f.docker), snapshot(t, kit)
		f.dryRun(t, "current=v0.7.1 target=v"+candidate)
		t.Log(strings.TrimSpace(f.run(t, false, "Only CLI replacement remains", "--yes")))
		rec := f.stage(t, cliReplace)
		targetServices := loadDocker(f.docker)
		for name, c := range targetServices.Containers {
			if original.Containers[name].ID == c.ID {
				t.Fatal("cast did not replace " + name)
			}
			t.Logf("%s started_at before=%s after=%s", name, original.Containers[name].StartedAt, c.StartedAt)
		}
		events := targetServices.Events[len(original.Events):]
		if len(targetServices.Containers) != 6 || len(events) < 5 || !slices.Equal(events[:5],
			[]string{"kill aivision-fe", "kill agentlens", "kill aivision-be", "kill antcollector-gw", "kill signoz-ob"}) {
			t.Fatal("missing guarded reverse shutdown")
		}
		settings, err := f.state.LoadVars()
		must(t, err)
		for key, value := range before {
			if _, image := components.ServiceImageComponents()[key]; !image && key != releasekit.ManifestVar && settings[key] != value {
				t.Fatalf("saved %s changed", key)
			}
		}
		f.dryRun(t, "replacement pending")
		if _, err := os.Readlink(f.host); err != nil {
			t.Fatal("CLI replaced during pending dry run")
		}

		// Recovery must reject drift instead of falling back to a fresh cast.
		for path, want := range map[string]string{
			filepath.Join(rec.dir(), snapshotName):       "original-vars.json",
			filepath.Join(rec.Kit, "aiv"):                "preserved aiv",
			filepath.Join(f.state.StateDir, "vars.json"): "persisted target identity",
		} {
			data := read(t, path)
			must(t, os.WriteFile(path, []byte("{}"), 0600))
			f.run(t, false, want, "--yes")
			must(t, os.WriteFile(path, data, 0600))
		}
		drifted := loadDocker(f.docker)
		if !reflect.DeepEqual(drifted, targetServices) {
			t.Fatal("invalid recovery inputs triggered a redeployment")
		}
		drifted.Containers["agentlens"].State.Running = false
		drifted.save(f.docker)
		f.run(t, false, "diagnosis failed", "--yes")
		if !reflect.DeepEqual(drifted, loadDocker(f.docker)) {
			t.Fatal("drifted CLI-only retry ran cast")
		}
		delete(drifted.Containers, "agentlens")
		drifted.save(f.docker)
		f.unchanged(t, false, "cannot verify diagnosis container", "--yes")
		targetServices.save(f.docker)
		must(t, os.Remove(f.host))
		must(t, os.WriteFile(f.host, read(t, baseline), 0755))
		t.Log(strings.TrimSpace(f.run(t, true, "Permanent CLI: updated", "--yes")))
		f.stage(t, completed)
		if !bytes.Equal(read(t, f.host), read(t, target)) {
			t.Fatal("incorrect CLI installed")
		}
		runCLI(t, filepath.Dir(f.docker), true, "Already up to date", f.host, "upgrade", "--from-dir", kit, "--workdir", f.state.Workdir, "--yes")
		if !reflect.DeepEqual(targetServices, loadDocker(f.docker)) || !maps.Equal(kitBefore, snapshot(t, kit)) {
			t.Fatal("retry changed service start times or caller's kit")
		}
		t.Log("Verified CLI SHA-256, five unchanged service start times and unchanged database start time across pending dry run, retry and same-version no-op.")
	})
}
