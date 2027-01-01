//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	goruntime "runtime"
	"slices"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
	"gopkg.in/yaml.v3"
)

//go:embed testdata/fake_docker.py
var fakeDocker string

const upgradeSecret = "upgrade-secret-value"

// upgradeHost is a v0.7.1 deployment on a fake Docker daemon. The CLI's own
// deployment code creates it, so both sides of the comparison are real.
type upgradeHost struct {
	t        *testing.T
	docker   string // fake daemon's directory
	workdir  string
	bundle   string
	cli      string // permanent aiv
	outdated bool   // the backend answers with the wrong release
}

type upgradeRelease struct {
	manifest []byte
	vars     map[string]string
}

func fakeRelease(version string) upgradeRelease {
	digest := func(name string) string { return fmt.Sprintf("@sha256:%x", sha256.Sum256([]byte(name))) }
	database := "oceanbase/oceanbase-ce" + digest("database "+version)
	images, vars := map[string]string{}, map[string]string{"OB_BACKEND": "oceanbase", "OB_IMAGE": database}
	for key, component := range components.ServiceImageComponents() {
		pin := components.ProductImageRegistry + "/" + component.ID + digest(component.ID+version)
		images[component.DockerName], vars[key] = pin, pin
	}
	channel := "stable"
	if _, suffix, found := strings.Cut(version, "-"); found {
		channel, _, _ = strings.Cut(suffix, ".")
	}
	manifest, _ := json.Marshal(map[string]any{
		"source_repository": officialReleaseRepository, "release_tag": "v" + version, "product_version": version,
		"channel": channel, "source_sha": "sha-" + version, "build_id": "build-" + version, "images": images,
		"databases": map[string]string{"oceanbase": database},
		"component_builds": map[string]any{"aivision-be": map[string]any{
			"component": "aivision-be", "product_version": version, "source_sha": "sha-" + version, "build_id": "build-" + version,
		}},
	})
	vars[releaseManifestVar] = base64.StdEncoding.EncodeToString(manifest)
	return upgradeRelease{manifest, vars}
}

func fakeCLI(version string) string {
	return fmt.Sprintf("#!/bin/sh\ncase $1 in --version) echo 'aiv %s' ;; upgrade) echo '{\"upgrade_protocol\":1}' ;; esac\n", version)
}

func writeBundle(t *testing.T, version, cli string) string {
	t.Helper()
	dir, release := t.TempDir(), fakeRelease(version)
	archive, err := releaseArchive(goruntime.GOOS, goruntime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	vars, _ := yaml.Marshal(release.vars)
	files := map[string]string{"release-manifest.json": string(release.manifest), upgradeVarsFile: string(vars), archive: fixtureCLIArchive(t, cli)}
	sums := ""
	for name, contents := range files {
		sums += fmt.Sprintf("%x  %s\n", sha256.Sum256([]byte(contents)), name)
	}
	files["SHA256SUMS"] = sums
	for name, contents := range files {
		writeFile(t, filepath.Join(dir, name), contents, 0o600)
	}
	return dir
}

func writeFile(t *testing.T, path, contents string, mode os.FileMode) {
	t.Helper()
	if err := errors.Join(os.WriteFile(path, []byte(contents), mode), os.Chmod(path, mode)); err != nil {
		t.Fatal(err)
	}
}

func newUpgradeHost(t *testing.T, settings map[string]string) *upgradeHost {
	t.Helper()
	return newUpgradeHostFrom(t, "0.7.1", settings)
}

func newUpgradeHostFrom(t *testing.T, version string, settings map[string]string) *upgradeHost {
	t.Helper()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("requires python3")
	}
	content, err := os.ReadFile("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}
	previous := defaultBlueprintYAML
	defaultBlueprintYAML = string(content)
	t.Cleanup(func() { defaultBlueprintYAML = previous })
	h := &upgradeHost{t: t, docker: t.TempDir(), workdir: t.TempDir()}
	h.cli = filepath.Join(t.TempDir(), "aiv")
	writeFile(t, h.cli, fakeCLI(version), 0o755)
	writeFile(t, filepath.Join(h.docker, "docker"), "#!"+python+" -IS\n"+fakeDocker, 0o755)
	writeFile(t, filepath.Join(h.docker, "volumes"), "", 0o600)
	if err := os.Mkdir(filepath.Join(h.docker, "containers"), 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", strings.Join([]string{filepath.Dir(h.cli), h.docker, os.Getenv("PATH")}, string(os.PathListSeparator)))
	h.bundle = writeBundle(t, "0.8.1", fakeCLI("0.8.1"))

	vars := maps.Clone(fakeRelease(version).vars)
	maps.Copy(vars, map[string]string{
		"OB_TENANT_PASSWORD": upgradeSecret, "AIVISION_NATIVE_TRACE_HISTORY_START": "2026-01-01T00:00:00Z",
	})
	for _, port := range []string{"BE_PORT", "AGENTLENS_PORT", "FE_PORT"} {
		vars[port] = h.serve()
	}
	maps.Copy(vars, settings)
	images := map[string]any{}
	for _, release := range []string{version, "0.8.1"} {
		for key, ref := range fakeRelease(release).vars {
			if key == "OB_IMAGE" || strings.HasSuffix(key, "_IMAGE") {
				images[ref] = localImageFixture(ref)
			}
		}
	}
	if tag := settings["OB_IMAGE"]; tag != "" {
		images[tag] = images[fakeRelease(version).vars["OB_IMAGE"]]
	}
	h.writeImages(images)
	u := &upgrade{ctx: context.Background(), state: state.NewState(h.workdir, "prod")}
	app, err := u.app(vars)
	if err != nil {
		t.Fatal(err)
	}
	if err := app.Cast(false, false); err != nil {
		t.Fatal(err)
	}
	if version == "0.8.1" {
		return h
	}
	// Containers of an old release lack the settings added since.
	for _, name := range []string{"aivision-be", "antcollector-gw"} {
		h.editEnv(name, func(env []string) []string {
			return slices.DeleteFunc(env, func(row string) bool {
				return strings.HasPrefix(row, "AIVISION_TELEMETRY_IMPORT_") || strings.HasPrefix(row, "AIVISION_SPACE_ARCHIVE_") ||
					strings.HasPrefix(row, "AIVISION_BACKEND_ENDPOINT=")
			})
		})
	}
	return h
}

func localImageFixture(ref string) map[string]any {
	return map[string]any{
		"Id": fmt.Sprintf("sha256:%x", sha256.Sum256([]byte(ref))), "RepoDigests": []string{ref},
		"Os": "linux", "Architecture": goruntime.GOARCH,
		"Config": map[string]any{"Env": []string{"PATH=/bin"}, "Entrypoint": []string{"/entrypoint"}, "Cmd": []string{"serve"}},
	}
}

func (h *upgradeHost) writeImages(images map[string]any) {
	h.t.Helper()
	data, _ := json.Marshal(images)
	writeFile(h.t, filepath.Join(h.docker, "images.json"), string(data), 0o600)
}

func (h *upgradeHost) images() map[string]any {
	images := map[string]any{}
	data, _ := os.ReadFile(filepath.Join(h.docker, "images.json"))
	_ = json.Unmarshal(data, &images)
	return images
}

// serve answers readiness and version requests from the running backend's environment.
func (h *upgradeHost) serve() string {
	h.t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/version" {
			return
		}
		var manifest map[string]any
		for _, row := range h.container("aivision-be").Config.Env {
			if encoded, found := strings.CutPrefix(row, releaseManifestVar+"="); found {
				data, _ := base64.StdEncoding.DecodeString(encoded)
				_ = json.Unmarshal(data, &manifest)
			}
		}
		backend := manifest["component_builds"].(map[string]any)["aivision-be"].(map[string]any)
		if h.outdated {
			backend["build_id"] = "another"
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"data": map[string]any{"expected": manifest, "backend": backend}})
	}))
	h.t.Cleanup(server.Close)
	_, port, _ := net.SplitHostPort(server.Listener.Addr().String())
	return port
}

func (h *upgradeHost) container(name string) liveContainer {
	h.t.Helper()
	var live liveContainer
	data, err := os.ReadFile(filepath.Join(h.docker, "containers", name+".json"))
	if err == nil {
		err = json.Unmarshal(data, &live)
	}
	if err != nil {
		h.t.Fatal(err)
	}
	return live
}

// edit changes a container the way an operator could, outside aiv.
func (h *upgradeHost) edit(name string, change func(map[string]any)) {
	h.t.Helper()
	path := filepath.Join(h.docker, "containers", name+".json")
	data, err := os.ReadFile(path)
	if err != nil {
		h.t.Fatal(err)
	}
	var container map[string]any
	if err := json.Unmarshal(data, &container); err != nil {
		h.t.Fatal(err)
	}
	change(container)
	data, _ = json.Marshal(container)
	writeFile(h.t, path, string(data), 0o600)
}

func (h *upgradeHost) editEnv(name string, change func([]string) []string) {
	h.t.Helper()
	h.edit(name, func(container map[string]any) {
		var env []string
		config := container["Config"].(map[string]any)
		for _, row := range config["Env"].([]any) {
			env = append(env, row.(string))
		}
		config["Env"] = change(env)
	})
}

func (h *upgradeHost) failDocker(part string) {
	writeFile(h.t, filepath.Join(h.docker, "fail"), part, 0o600)
}

func (h *upgradeHost) repairDocker() { _ = os.Remove(filepath.Join(h.docker, "fail")) }

// upgrade runs the bundled CLI's part of the command and returns its output.
func (h *upgradeHost) upgrade(options upgradeOptions) (string, error) {
	h.t.Helper()
	if options.fromDir == "" {
		options.fromDir = h.bundle
	}
	options.workdir, options.yes = h.workdir, true
	kit, err := openUpgradeKit(options.fromDir, h.t.TempDir())
	if err != nil {
		return "", err
	}
	read, write, err := os.Pipe()
	if err != nil {
		h.t.Fatal(err)
	}
	stdout, output := os.Stdout, make(chan string)
	os.Stdout = write
	go func() { data, _ := io.ReadAll(read); output <- string(data) }()
	err = options.execute(context.Background(), kit)
	os.Stdout = stdout
	write.Close()
	text := <-output
	if err != nil {
		text += err.Error()
	}
	if strings.Contains(text, upgradeSecret) {
		h.t.Error("the output contains a saved password")
	}
	return text, err
}

// snapshot covers everything an upgrade could change on the host.
func (h *upgradeHost) snapshot() map[string]string {
	h.t.Helper()
	files := map[string]string{}
	for _, root := range []string{h.workdir, filepath.Dir(h.cli), filepath.Join(h.docker, "containers")} {
		if err := filepath.WalkDir(root, func(path string, entry os.DirEntry, err error) error {
			if err != nil || entry.IsDir() {
				return err
			}
			data, err := os.ReadFile(path)
			files[path] = fmt.Sprintf("%x", sha256.Sum256(data))
			return err
		}); err != nil {
			h.t.Fatal(err)
		}
	}
	return files
}

func (h *upgradeHost) startTimes() map[string]string {
	h.t.Helper()
	times := map[string]string{}
	for _, name := range []string{"oceanbase", "signoz-ob", "antcollector-gw", "aivision-be", "agentlens", "aivision-fe"} {
		times[name] = h.container(name).State.StartedAt
	}
	return times
}

func (h *upgradeHost) vars() map[string]string {
	h.t.Helper()
	vars, err := state.NewState(h.workdir, "prod").LoadVars()
	if err != nil {
		h.t.Fatal(err)
	}
	return vars
}

func (h *upgradeHost) installedCLI() string {
	h.t.Helper()
	version, err := exec.Command(h.cli, "--version").Output()
	if err != nil {
		h.t.Fatal(err)
	}
	return strings.TrimSpace(string(version))
}

func (h *upgradeHost) record() *state.UpgradeRecord {
	h.t.Helper()
	record, err := state.NewState(h.workdir, "prod").LoadUpgrade()
	if err != nil {
		h.t.Fatal(err)
	}
	return record
}

func (h *upgradeHost) requireUpgraded(before map[string]string) {
	h.t.Helper()
	target, after := fakeRelease("0.8.1"), h.vars()
	for key, value := range before {
		want := value
		if pin, published := target.vars[key]; published && key != "OB_IMAGE" {
			want = pin
		}
		if after[key] != want {
			h.t.Errorf("saved %s was not kept or updated", key)
		}
	}
	for component, name := range map[string]string{"SIGNOZ_IMAGE": "signoz-ob", "GATEWAY_IMAGE": "antcollector-gw", "BE_IMAGE": "aivision-be", "AGENTLENS_IMAGE": "agentlens", "FE_IMAGE": "aivision-fe"} {
		if got, want := h.container(name).Image, localImageFixture(target.vars[component])["Id"]; got != want {
			h.t.Errorf("%s runs %s, want %s", name, got, want)
		}
	}
	if record := h.record(); record == nil || record.Stage != state.UpgradeCompleted {
		h.t.Errorf("unexpected upgrade record: %+v", record)
	}
	if got := h.installedCLI(); got != "aiv 0.8.1" {
		h.t.Errorf("the permanent CLI is %s", got)
	}
}

func TestUpgradeReplacesServicesAndCLI(t *testing.T) {
	h := newUpgradeHost(t, nil)
	t.Setenv("AIV_VAR_FE_PORT", "1") // an upgrade must not adopt the caller's environment
	vars, before := h.vars(), h.snapshot()
	database := h.container("oceanbase")

	out, err := h.upgrade(upgradeOptions{dryRun: true})
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"prod", "0.7.1 -> 0.8.1", h.cli, vars["OB_IMAGE"], "nothing was changed"} {
		if !strings.Contains(out, want) {
			t.Errorf("the dry run does not mention %q:\n%s", want, out)
		}
	}
	if !maps.Equal(before, h.snapshot()) {
		t.Fatal("the dry run changed the host")
	}

	if out, err = h.upgrade(upgradeOptions{}); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	h.requireUpgraded(vars)
	upgraded := h.container("oceanbase")
	if upgraded.Image != database.Image || !slices.Equal(upgraded.Mounts, database.Mounts) {
		t.Error("the database image or its volumes changed")
	}

	// A second run finds nothing to do, whether or not it is a dry run.
	before = h.snapshot()
	for _, dryRun := range []bool{true, false} {
		out, err := h.upgrade(upgradeOptions{dryRun: dryRun})
		if err != nil || !strings.Contains(out, "already runs 0.8.1") {
			t.Errorf("unexpected second run (dry run %t): %v\n%s", dryRun, err, out)
		}
		if !maps.Equal(before, h.snapshot()) {
			t.Errorf("the second run changed the host (dry run %t)", dryRun)
		}
	}
}

func TestUpgradeRejectsBeforeDowntime(t *testing.T) {
	replaceEnv := func(name, value string) func([]string) []string {
		return func(env []string) []string {
			env = slices.DeleteFunc(env, func(row string) bool { return strings.HasPrefix(row, name+"=") })
			if value != "" {
				env = append(env, name+"="+value)
			}
			return env
		}
	}
	h := newUpgradeHost(t, map[string]string{"AIVISION_TRACE_QUERY_CONCURRENCY": "7"})
	baseline := map[string][]byte{}
	restore := []string{filepath.Join(h.docker, "images.json"), filepath.Join(h.workdir, "prod", "state", "vars.json")}
	names, _ := filepath.Glob(filepath.Join(h.docker, "containers", "*.json"))
	for _, path := range append(restore, names...) {
		baseline[path], _ = os.ReadFile(path)
	}
	for _, test := range []struct {
		name, want string
		change     func()
		options    upgradeOptions
	}{
		{name: "history start changed", want: "AIVISION_NATIVE_TRACE_HISTORY_START", change: func() {
			h.editEnv("aivision-be", replaceEnv("AIVISION_NATIVE_TRACE_HISTORY_START", "2026-06-01T00:00:00Z"))
		}},
		{name: "history start missing", want: "AIVISION_NATIVE_TRACE_HISTORY_START", change: func() {
			h.editEnv("aivision-be", replaceEnv("AIVISION_NATIVE_TRACE_HISTORY_START", ""))
		}},
		{name: "query limit differs from a default", want: "AIVISION_TRACE_REQUEST_MAX_BYTES", change: func() {
			h.editEnv("aivision-be", replaceEnv("AIVISION_TRACE_REQUEST_MAX_BYTES", "1"))
		}},
		{name: "password changed", want: "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN", change: func() {
			h.editEnv("signoz-ob", replaceEnv("SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN", upgradeSecret))
		}},
		{name: "setting added outside aiv", want: "EXTRA_FLAG", change: func() {
			h.editEnv("agentlens", replaceEnv("EXTRA_FLAG", upgradeSecret))
		}},
		{name: "volume replaced", want: "storage at /root/ob ", change: func() {
			h.edit("oceanbase", func(c map[string]any) { c["Mounts"].([]any)[0].(map[string]any)["Name"] = "other" })
		}},
		{name: "port changed", want: "published ports", change: func() {
			h.edit("antcollector-gw", func(c map[string]any) {
				delete(c["HostConfig"].(map[string]any)["PortBindings"].(map[string]any), "4317/tcp")
			})
		}},
		{name: "image replaced", want: "runs another image", change: func() {
			h.edit("aivision-fe", func(c map[string]any) { c["Image"] = "sha256:other" })
		}},
		{name: "service stopped", want: "diagnosis: is exited", change: func() {
			h.edit("agentlens", func(c map[string]any) { c["State"].(map[string]any)["Status"] = "exited" })
		}},
		{name: "target image missing", want: "docker pull " + fakeRelease("0.8.1").vars["FE_IMAGE"], change: func() {
			images := h.images()
			delete(images, fakeRelease("0.8.1").vars["FE_IMAGE"])
			h.writeImages(images)
		}},
		{name: "older target", want: "newer than 0.7.1-rc.1", options: upgradeOptions{fromDir: writeBundle(t, "0.7.1-rc.1", fakeCLI("0.7.1-rc.1"))}},
		{name: "wrong permanent CLI", want: "not a regular file named aiv", options: upgradeOptions{cliPath: "/bin/sh"}},
		{name: "daemon unreachable", want: "Docker daemon", change: func() { h.failDocker("container inspect") }},
	} {
		t.Run(test.name, func(t *testing.T) {
			if test.change != nil {
				test.change()
			}
			before := h.snapshot()
			for _, dryRun := range []bool{true, false} {
				test.options.dryRun = dryRun
				if out, err := h.upgrade(test.options); err == nil || !strings.Contains(err.Error(), test.want) {
					t.Errorf("got %v, want %q\n%s", err, test.want, out)
				}
			}
			after := h.snapshot()
			// The lock files of a real run are the only trace it may leave.
			maps.DeleteFunc(after, func(path, _ string) bool { return before[path] == "" && strings.HasSuffix(path, "lock") })
			if !maps.Equal(before, after) {
				t.Error("a rejected upgrade changed the host")
			}
			h.repairDocker()
			for path, data := range baseline {
				writeFile(t, path, string(data), 0o600)
			}
		})
	}
	if out, err := h.upgrade(upgradeOptions{}); err != nil {
		t.Fatalf("the restored deployment was rejected: %v\n%s", err, out)
	}
}

func TestUpgradeRejectsUnsupportedSource(t *testing.T) {
	h := newUpgradeHostFrom(t, "0.7.0", nil)
	if _, err := h.upgrade(upgradeOptions{}); err == nil || !strings.Contains(err.Error(), "supports deployments from 0.7.1") {
		t.Fatal(err)
	}
}

func TestUpgradeRetriesOnlyTheCLIReplacement(t *testing.T) {
	h := newUpgradeHost(t, nil)
	vars := h.vars()
	// Fail the rename itself; every check before it still passes.
	mv := filepath.Join(filepath.Dir(h.cli), "mv")
	writeFile(t, mv, "#!/bin/sh\necho 'injected rename failure' >&2\nexit 1\n", 0o755)
	out, err := h.upgrade(upgradeOptions{})
	if err == nil || !strings.Contains(err.Error(), "only the permanent CLI was not replaced") {
		t.Fatalf("got %v\n%s", err, out)
	}
	if record := h.record(); record.Stage != state.UpgradeCLIReplace || h.installedCLI() != "aiv 0.7.1" {
		t.Fatalf("unexpected state: stage %s, CLI %s", record.Stage, h.installedCLI())
	}
	kept := filepath.Join(h.workdir, "prod", "state", "upgrade", "kit")
	if !strings.Contains(err.Error(), kept+"/aiv' upgrade --from-dir '"+kept+"'") {
		t.Errorf("the retry command does not use the kept bundle: %v", err)
	}
	started, before := h.startTimes(), h.snapshot()
	if out, err := h.upgrade(upgradeOptions{fromDir: kept, dryRun: true}); err != nil || !strings.Contains(out, "Pending: replace the permanent CLI") || !maps.Equal(before, h.snapshot()) {
		t.Fatalf("unexpected dry run: %v\n%s", err, out)
	}
	if err := os.Remove(mv); err != nil {
		t.Fatal(err)
	}
	if out, err := h.upgrade(upgradeOptions{fromDir: kept}); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	h.requireUpgraded(vars)
	if !maps.Equal(started, h.startTimes()) {
		t.Error("the retry restarted a service")
	}
	if _, err := os.Stat(kept); !os.IsNotExist(err) {
		t.Errorf("the kept bundle was not removed: %v", err)
	}
}

func TestUpgradeResumesAfterAnInterruptedDeployment(t *testing.T) {
	h := newUpgradeHost(t, nil)
	vars := h.vars()
	h.failDocker("run -d --name aivision-be")
	out, err := h.upgrade(upgradeOptions{})
	if err == nil || !strings.Contains(err.Error(), "stopped at stage applying") {
		t.Fatalf("got %v\n%s", err, out)
	}
	h.repairDocker()
	before := h.snapshot()
	other := writeBundle(t, "0.8.2", fakeCLI("0.8.2"))
	if _, err := h.upgrade(upgradeOptions{fromDir: other}); err == nil || !strings.Contains(err.Error(), "from 0.7.1 to 0.8.1 is incomplete") {
		t.Errorf("another target was accepted: %v", err)
	}
	if out, err := h.upgrade(upgradeOptions{dryRun: true}); err != nil || !maps.Equal(before, h.snapshot()) {
		t.Errorf("unexpected dry run: %v\n%s", err, out)
	}

	// Without its volume the database would silently start empty.
	volumes := filepath.Join(h.docker, "volumes")
	data, _ := os.ReadFile(volumes)
	writeFile(t, volumes, "", 0o600)
	if _, err := h.upgrade(upgradeOptions{}); err == nil || !strings.Contains(err.Error(), "database volume") || !maps.Equal(before, h.snapshot()) {
		t.Errorf("a missing database volume was accepted: %v", err)
	}
	writeFile(t, volumes, string(data), 0o600)
	if out, err := h.upgrade(upgradeOptions{}); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	h.requireUpgraded(vars)
}

func TestUpgradeSavesSettingsWithoutRestart(t *testing.T) {
	h := newUpgradeHost(t, nil)
	vars := h.vars()
	path := filepath.Join(h.workdir, "prod", "state", "vars.json")
	if err := os.Chmod(path, 0o400); err != nil {
		t.Fatal(err)
	}
	if os.Geteuid() == 0 {
		t.Skip("root ignores file modes")
	}
	out, err := h.upgrade(upgradeOptions{})
	if err == nil || !strings.Contains(err.Error(), "stopped at stage applying") {
		t.Fatalf("got %v\n%s", err, out)
	}
	started := h.startTimes()
	// A crash can also leave a partly written file.
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	writeFile(t, path, `{"BE_PORT"`, 0o600)
	if out, err := h.upgrade(upgradeOptions{}); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	h.requireUpgraded(vars)
	if !maps.Equal(started, h.startTimes()) {
		t.Error("the retry restarted a service")
	}
}

func TestUpgradeKeepsOldCLIWhenServicesChangedLater(t *testing.T) {
	h := newUpgradeHost(t, nil)
	mv := filepath.Join(filepath.Dir(h.cli), "mv")
	writeFile(t, mv, "#!/bin/sh\nexit 1\n", 0o755)
	if _, err := h.upgrade(upgradeOptions{}); err == nil {
		t.Fatal("expected the CLI replacement to fail")
	}
	_ = os.Remove(mv)
	h.edit("aivision-fe", func(c map[string]any) { c["Image"] = "sha256:other" })
	before := h.startTimes()
	if _, err := h.upgrade(upgradeOptions{}); err == nil || !strings.Contains(err.Error(), "do not pass the same checks now") {
		t.Errorf("got %v", err)
	}
	if h.installedCLI() != "aiv 0.7.1" || !maps.Equal(before, h.startTimes()) {
		t.Error("the CLI or a service was replaced")
	}
}

func TestUpgradeChecksTheRespondingBackend(t *testing.T) {
	h := newUpgradeHostFrom(t, "0.8.1", nil)
	h.outdated = true
	if _, err := h.upgrade(upgradeOptions{}); err == nil || !strings.Contains(err.Error(), "build_id differs") {
		t.Fatal(err)
	}
}

func TestUpgradeUsesOnlyLocalImages(t *testing.T) {
	// A saved tag must not select another database build, and the saved pull
	// preference must neither reach a registry nor be lost.
	h := newUpgradeHost(t, map[string]string{"IMAGE_PULL": "always", "OB_IMAGE": "oceanbase/oceanbase-ce:4.5"})
	calls := filepath.Join(h.docker, "calls")
	_ = os.Remove(calls)
	images := h.images()
	images["oceanbase/oceanbase-ce:4.5"] = localImageFixture("moved tag")
	h.writeImages(images)
	if out, err := h.upgrade(upgradeOptions{}); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	if data, _ := os.ReadFile(calls); strings.Contains(string(data), "pull ") {
		t.Error("the upgrade contacted a registry")
	}
	if vars := h.vars(); vars["IMAGE_PULL"] != "always" || vars["OB_IMAGE"] != fakeRelease("0.7.1").vars["OB_IMAGE"] {
		t.Errorf("unexpected saved settings: IMAGE_PULL=%s OB_IMAGE=%s", vars["IMAGE_PULL"], vars["OB_IMAGE"])
	}
}

func TestUpgradeCanLeaveTheCLI(t *testing.T) {
	h := newUpgradeHost(t, nil)
	if out, err := h.upgrade(upgradeOptions{keepCLI: true}); err != nil || !strings.Contains(out, "left as it was") {
		t.Fatalf("%v\n%s", err, out)
	}
	if h.installedCLI() != "aiv 0.7.1" || h.record().Stage != state.UpgradeCompleted {
		t.Error("the CLI was replaced or the upgrade is incomplete")
	}
	// The same bundle can replace it later.
	started := h.startTimes()
	if out, err := h.upgrade(upgradeOptions{}); err != nil || h.installedCLI() != "aiv 0.8.1" || !maps.Equal(started, h.startTimes()) {
		t.Fatalf("%v\n%s", err, out)
	}
}

func TestUpgradeHoldsTheDeploymentLock(t *testing.T) {
	h := newUpgradeHost(t, nil)
	release, err := state.NewState(h.workdir, "prod").AcquireDeploymentLock()
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	if out, err := h.upgrade(upgradeOptions{}); err == nil || h.record() != nil {
		t.Fatalf("a concurrent upgrade started: %v\n%s", err, out)
	}
}

func TestUpgradeBundleVerification(t *testing.T) {
	archive, err := releaseArchive(goruntime.GOOS, goruntime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	for _, test := range []struct {
		name, want string
		change     func(dir string)
	}{
		{name: "valid"},
		{name: "changed vars", want: "SHA-256 mismatch", change: func(dir string) { writeFile(t, filepath.Join(dir, upgradeVarsFile), "OB_IMAGE: x\n", 0o600) }},
		{name: "changed CLI", want: "SHA-256 mismatch", change: func(dir string) {
			writeFile(t, filepath.Join(dir, archive), fixtureCLIArchive(t, "other"), 0o600)
		}},
		{name: "prepared directory", want: "not a complete release bundle", change: func(dir string) { _ = os.Remove(filepath.Join(dir, "SHA256SUMS")) }},
	} {
		t.Run(test.name, func(t *testing.T) {
			dir := writeBundle(t, "0.8.1", fakeCLI("0.8.1"))
			if test.change != nil {
				test.change(dir)
			}
			_, err := openUpgradeKit(dir, t.TempDir())
			if test.want == "" && err != nil || test.want != "" && (err == nil || !strings.Contains(err.Error(), test.want)) {
				t.Fatalf("got %v, want %q", err, test.want)
			}
		})
	}
	for _, test := range []struct{ name, cli, want string }{
		{name: "supported", cli: fakeCLI("0.8.1")},
		{name: "mixed CLI", cli: fakeCLI("0.8.0"), want: "0.8.1"},
		{name: "no upgrade command", cli: "#!/bin/sh\n[ \"$1\" = --version ] && echo 'aiv 0.8.1'\n", want: "does not support `aiv upgrade`"},
	} {
		t.Run(test.name, func(t *testing.T) {
			kit, err := openUpgradeKit(writeBundle(t, "0.8.1", test.cli), t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			err = kit.verifyCLI(context.Background())
			if test.want == "" && err != nil || test.want != "" && (err == nil || !strings.Contains(err.Error(), test.want)) {
				t.Fatalf("got %v, want %q", err, test.want)
			}
		})
	}
}

func TestUpgradeHandsOffToTheBundledCLI(t *testing.T) {
	out := filepath.Join(t.TempDir(), "args")
	cli := "#!/bin/sh\nprintf '%s\\n' \"$@\" > '" + out + "'\n[ \"$4\" = prod ]\n"
	kit, err := openUpgradeKit(writeBundle(t, "0.8.1", cli), t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if running, err := kit.isRunning(); err != nil || running {
		t.Fatalf("this process is not the bundled CLI: %t, %v", running, err)
	}
	if err := kit.handOff([]string{"--namespace", "prod", "--from-dir", "caller"}); err != nil {
		t.Fatal(err)
	}
	// The verified copy must win over the caller's directory.
	args, _ := os.ReadFile(out)
	if want := "upgrade\n--apply\n--namespace\nprod\n--from-dir\ncaller\n--from-dir\n" + kit.dir + "\n"; string(args) != want {
		t.Errorf("got %q, want %q", args, want)
	}
	if err := kit.handOff([]string{"--namespace", "other"}); err == nil {
		t.Error("the failure of the bundled CLI was lost")
	}
}

func TestReleaseVersionOrder(t *testing.T) {
	ordered := []string{"0.7.1", "0.8.0-daily.20261201", "0.8.0-daily.20261201.2", "0.8.0-rc.0", "0.8.0-rc.2", "0.8.0-rc.10", "0.8.0", "0.8.1", "0.10.0"}
	for i, version := range ordered[1:] {
		lower, err := parseReleaseVersion(ordered[i])
		higher, higherErr := parseReleaseVersion(version)
		if err := errors.Join(err, higherErr); err != nil {
			t.Fatal(err)
		}
		if lower.compare(higher) >= 0 {
			t.Errorf("%s does not precede %s", ordered[i], version)
		}
	}
	for _, version := range []string{"", "0.8", "v0.8.1", "0.8.1-beta.1", "0.8.1+dirty"} {
		if _, err := parseReleaseVersion(version); err == nil {
			t.Errorf("%q was accepted", version)
		}
	}
}
