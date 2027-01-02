//go:build !windows

package cli

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/compose"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/runner"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func selectedInstallation(workdir, namespace string) (*state.State, error) {
	if workdir == "" {
		workdir = "~/.aivision/forge"
	}
	workdir = blueprint.CleanPath(workdir, nil)
	if namespace == "" {
		entries, err := os.ReadDir(workdir)
		if err != nil {
			return nil, err
		}
		for _, entry := range entries {
			if !entry.IsDir() || blueprint.ValidateNamespace(entry.Name()) != nil {
				continue
			}
			owner, err := compose.Ownership(state.NewState(workdir, entry.Name()).StateDir)
			if err != nil {
				return nil, err
			}
			if owner == compose.LegacyOwner {
				if namespace != "" {
					return nil, errors.New("multiple deployments found, specify --namespace and --workdir")
				}
				namespace = entry.Name()
			}
		}
	}
	if namespace == "" || blueprint.ValidateNamespace(namespace) != nil {
		return nil, errors.New("specify a managed Docker --namespace and --workdir")
	}
	s := state.NewState(workdir, namespace)
	for _, path := range []string{s.Root, s.StateDir} {
		info, err := os.Lstat(path)
		if err != nil || !info.IsDir() {
			return nil, errors.New("expected an existing deployment state directory")
		}
	}
	return s, nil
}

// 升级仅读内置蓝图与已保存的生效设置，忽略当前目录蓝图和临时环境覆盖。
func upgradeApp(s *state.State, overrides map[string]string) (*runtime.App, error) {
	bp, err := blueprint.Parse([]byte(defaultBlueprintYAML))
	if err != nil {
		return nil, err
	}
	bp.Metadata.Namespace, bp.Config.Workdir = s.Namespace, s.Workdir
	bp.Config.Vars = components.NormalizeVars(bp.Config.Vars)
	maps.Copy(bp.Config.Vars, overrides)
	components.AddRoleReferences(bp.Config.Vars)
	if err := bp.Validate(); err != nil {
		return nil, errors.New("invalid saved deployment configuration")
	}
	app, err := runtime.NewApp(bp, runner.NewLogger(false), false, false)
	if err != nil || !app.OBManaged() || app.Vars["OB_BACKEND"] != "oceanbase" || len(app.BP.OrderedComponents()) != 6 {
		return nil, errors.New("upgrade requires the embedded managed OceanBase CE Docker deployment")
	}
	app.Vars["BLUEPRINT_PATH"] = "(built-in)"
	app.Overrides = overrides
	return app, nil
}

func currentInstallation(s *state.State) (*runtime.App, upgradeRelease, error) {
	var r upgradeRelease
	owner, err := compose.Ownership(s.StateDir)
	if err != nil || owner != compose.LegacyOwner {
		return nil, r, errors.New("expected a Docker-owned instance")
	}
	if deferred, err := s.LoadDeferred(); err != nil || deferred != nil {
		return nil, r, errors.New("deferred deployments are unsupported")
	}
	for _, name := range []string{"meta.json", "vars.json"} {
		info, err := os.Lstat(filepath.Join(s.StateDir, name))
		if err != nil || !info.Mode().IsRegular() {
			return nil, r, fmt.Errorf("missing regular state file %s", name)
		}
	}
	meta, err := s.LoadMeta()
	if err != nil || meta.Namespace != s.Namespace || meta.Blueprint != "(built-in)" || meta.DatastoreBackend != "oceanbase" || len(meta.Containers) != 6 {
		return nil, r, errors.New("unsupported or inconsistent Docker deployment metadata")
	}
	saved, err := s.LoadVars()
	if err != nil {
		return nil, r, errors.New("invalid deployment variables")
	}
	saved = components.NormalizeVars(saved)
	data, err := base64.StdEncoding.DecodeString(saved[releaseManifestVar])
	if err != nil || json.Unmarshal(data, &r) != nil || !r.valid() {
		return nil, r, errors.New("invalid saved release identity")
	}
	app, err := upgradeApp(s, saved)
	if err != nil {
		return nil, r, err
	}
	for key, component := range components.ServiceImageComponents() {
		if app.Vars[key] != r.Images[component.DockerName] {
			return nil, r, errors.New("saved service pins differ from release")
		}
	}
	for _, c := range app.BP.OrderedComponents() {
		if c.Kind != "container" || meta.Containers[c.Name] != app.ContainerName(c) {
			return nil, r, errors.New("deployment container names changed")
		}
	}
	return app, r, nil
}

type inspectedImage struct {
	ID           string `json:"Id"`
	RepoDigests  []string
	OS           string `json:"Os"`
	Architecture string
}
type inspectedContainer struct {
	ID          string `json:"Id"`
	Name, Image string
	Config      struct {
		Labels map[string]string
		Env    []string
	}
	HostConfig struct {
		NetworkMode  string
		PortBindings map[string][]struct {
			HostIP   string `json:"HostIp"`
			HostPort string
		}
	}
	Mounts []struct {
		Type, Name, Source, Destination string
		RW                              bool
	}
	State struct {
		Running, Restarting, OOMKilled bool
		StartedAt                      string
		Health                         *struct{ Status string }
	}
}

type inspectObject func(kind, name string, out any) error

func dockerInspector(app *runtime.App) inspectObject {
	return func(kind, name string, out any) error {
		ctx, cancel := context.WithTimeout(app.Ctx, 20*time.Second)
		defer cancel()
		data, err := exec.CommandContext(ctx, app.Docker.Bin, kind, "inspect", "--", name).Output()
		var rows []json.RawMessage
		if err != nil || json.Unmarshal(data, &rows) != nil || len(rows) != 1 || json.Unmarshal(rows[0], out) != nil {
			return fmt.Errorf("cannot verify local Docker %s", kind)
		}
		return nil
	}
}

var pinnedImage = regexp.MustCompile(`^[a-z0-9._/-]+@sha256:[0-9a-f]{64}$`)

func checkImages(app *runtime.App, inspect inspectObject) (map[string]string, error) {
	ids := map[string]string{}
	for _, c := range app.BP.OrderedComponents() {
		ref := blueprint.Expand(c.Image, app.ComponentVars(c))
		var image inspectedImage
		if !pinnedImage.MatchString(ref) || inspect("image", ref, &image) != nil || !slices.Contains(image.RepoDigests, ref) ||
			image.OS != "linux" || image.Architecture != "amd64" || image.ID == "" {
			return nil, fmt.Errorf("missing or incompatible local linux/amd64 image for %s", c.Name)
		}
		ids[c.Name] = image.ID
	}
	return ids, nil
}

func matchesSettings(app *runtime.App, c blueprint.Component, live inspectedContainer) bool {
	vars := app.ComponentVars(c)
	if len(live.HostConfig.PortBindings) != len(c.Ports) || live.HostConfig.NetworkMode != app.DockerNetwork() {
		return false
	}
	for _, port := range c.Ports {
		parts := strings.Split(blueprint.Expand(port, vars), ":")
		if len(parts) != 3 {
			return false
		}
		binding := live.HostConfig.PortBindings[parts[2]+"/tcp"]
		if len(binding) != 1 || binding[0].HostIP != parts[0] || binding[0].HostPort != parts[1] {
			return false
		}
	}
	mounts := map[string]string{}
	for _, m := range live.Mounts {
		if !m.RW {
			continue
		}
		if c.Name == "oceanbase" && m.Type == "volume" {
			mounts[m.Destination] = m.Name
		}
		if c.Name == "signoz-ob" && m.Type == "bind" && filepath.IsAbs(m.Source) {
			mounts[m.Destination] = m.Source
		}
	}
	ns := app.State.Namespace
	if c.Name == "oceanbase" && (mounts["/root/ob"] != "aivforge-ob-data-"+ns || mounts["/root/.obd/cluster"] != "aivforge-ob-config-"+ns) {
		return false
	}
	if c.Name == "signoz-ob" && (mounts["/var/lib/signoz"] == "" || mounts["/var/lib/signoz"] != app.Vars["SIGNOZ_METASTORE_DIR"]) {
		return false
	}
	env := app.ResolveEnv(c, vars)
	for _, key := range []string{"DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "SECRET_KEY",
		"AGENTLENS_OB_URL", "SIGNOZ_OB_URL", "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN", "OB_TENANT_PASSWORD",
		"OB_SYS_PASSWORD", "SIGNOZ_INGEST_INTERNAL_KEY", "AIVISION_INGEST_SECRET", "SIGNOZ_USER_ROOT_PASSWORD",
		"AGENTLENS_TOKEN", "SIGNOZ_TRACE_DELETION_KEY", "AIVISION_NATIVE_TRACE_HISTORY_START", releaseManifestVar} {
		if value, ok := env[key]; ok && !slices.Contains(live.Config.Env, key+"="+value) {
			return false
		}
	}
	return true
}

func snapshot(app *runtime.App, inspect inspectObject) (map[string]string, error) {
	ids, err := checkImages(app, inspect)
	if err != nil {
		return nil, err
	}
	running := map[string]string{}
	for _, c := range app.BP.OrderedComponents() {
		name := app.ContainerName(c)
		var live inspectedContainer
		if err := inspect("container", name, &live); err != nil {
			return nil, err
		}
		labels := live.Config.Labels
		if live.Name != "/"+name || live.ID == "" || live.Image != ids[c.Name] || !live.State.Running || live.State.Restarting ||
			live.State.OOMKilled || live.State.StartedAt == "" || live.State.Health != nil && live.State.Health.Status != "healthy" ||
			labels["aivision.forge.namespace"] != app.State.Namespace || labels["aivision.forge.component"] != c.Name ||
			labels["io.aivision.product"] != "aivision" || labels["com.docker.compose.project"] != "" || !matchesSettings(app, c, live) {
			return nil, fmt.Errorf("live health, ownership, image or configuration mismatch for %s", c.Name)
		}
		running[c.Name] = live.ID + "@" + live.State.StartedAt
	}
	return running, nil
}

func verifyRunningRelease(app *runtime.App, r upgradeRelease) error {
	for _, c := range app.BP.OrderedComponents() {
		if c.Name == "oceanbase" {
			continue
		}
		if !app.UpgradeHealthy(c) {
			return fmt.Errorf("%s readiness check failed", c.Name)
		}
	}
	return verifyVersion("http://127.0.0.1:"+app.Vars["BE_PORT"], r)
}

func verifyVersion(origin string, r upgradeRelease) error {
	client := http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{Proxy: nil},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	response, err := client.Get(origin + "/api/v1/version")
	if err != nil {
		return errors.New("release version endpoint unavailable")
	}
	defer response.Body.Close()
	var report struct {
		Code *int
		Data struct {
			Expected struct {
				upgradeRelease
				Builds map[string]upgradeBuild `json:"components"`
			}
			Backend upgradeBuild
		}
	}
	if response.StatusCode != 200 || json.NewDecoder(io.LimitReader(response.Body, 2<<20)).Decode(&report) != nil || report.Code == nil || *report.Code != 0 {
		return errors.New("invalid release version response")
	}
	expected := report.Data.Expected
	actual := report.Data.Backend
	build := r.Components["aivision-be"]
	if expected.Version != r.Version || expected.Source != r.Source || expected.Build != r.Build || expected.Channel != r.Channel ||
		!reflect.DeepEqual(actual, build) || !reflect.DeepEqual(expected.Builds["aivision-be"], build) ||
		!reflect.DeepEqual(expected.Builds["aivision-fe"], r.Components["aivision-fe"]) {
		return errors.New("running release identity differs from saved settings")
	}
	return nil
}
