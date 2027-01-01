//go:build !windows

package cli

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"path/filepath"
	"reflect"
	"regexp"
	goruntime "runtime"
	"slices"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

type liveContainer struct {
	ID     string `json:"Id"`
	Image  string
	Config struct {
		Env, Entrypoint, Cmd []string
		Labels               map[string]string
	}
	HostConfig struct {
		NetworkMode  string
		PortBindings map[string][]struct{ HostIP, HostPort string }
	}
	NetworkSettings struct{ Networks map[string]json.RawMessage }
	Mounts          []struct {
		Type, Name, Source, Destination string
		RW                              bool
	}
	State struct {
		Status    string
		StartedAt string
		Health    *struct{ Status string }
	}
}

type localImage struct {
	ID           string `json:"Id"`
	RepoDigests  []string
	OS           string `json:"Os"`
	Architecture string
	Config       struct{ Env, Entrypoint, Cmd []string }
}

// dockerInspect returns false when Docker confirms that the object is absent.
// Errors never include Docker's output, which can hold credentials.
func dockerInspect(ctx context.Context, app *runtime.App, kind, name string, out any) (bool, error) {
	data, err := exec.CommandContext(ctx, app.Docker.Bin, kind, "inspect", name).Output()
	if err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) && strings.Contains(strings.ToLower(string(exit.Stderr)), "no such") {
			return false, nil
		}
		return false, fmt.Errorf("cannot inspect Docker %s %s; check that the Docker daemon is reachable", kind, name)
	}
	var rows []json.RawMessage
	if json.Unmarshal(data, &rows) != nil || len(rows) != 1 || json.Unmarshal(rows[0], out) != nil {
		return false, fmt.Errorf("Docker returned an unexpected description of %s %s", kind, name)
	}
	return true, nil
}

var digestPin = regexp.MustCompile(`@sha256:[0-9a-f]{64}$`)

// requireLocalImages verifies that every image is usable without a registry.
func requireLocalImages(ctx context.Context, app *runtime.App) error {
	var missing []string
	for _, c := range app.BP.OrderedComponents() {
		ref := blueprint.Expand(c.Image, app.ComponentVars(c))
		if !digestPin.MatchString(ref) {
			return fmt.Errorf("%s is not selected by digest", components.Canonical(c.Name))
		}
		var image localImage
		found, err := dockerInspect(ctx, app, "image", ref, &image)
		if err != nil {
			return err
		}
		if !found || image.ID == "" {
			missing = append(missing, "docker pull "+ref)
		} else if image.OS != "linux" || image.Architecture != goruntime.GOARCH {
			return fmt.Errorf("the local %s image is for %s/%s, not linux/%s", components.Canonical(c.Name), image.OS, image.Architecture, goruntime.GOARCH)
		}
	}
	if len(missing) > 0 {
		return fmt.Errorf("images are missing on this host. Load them, or run:\n  %s", strings.Join(missing, "\n  "))
	}
	return nil
}

// runningDatabaseImage returns a digest reference for the exact image the
// database runs, so that a saved tag cannot select another engine build.
func runningDatabaseImage(ctx context.Context, app *runtime.App) (string, error) {
	c := app.BP.Component("oceanbase")
	var live liveContainer
	found, err := dockerInspect(ctx, app, "container", app.ContainerName(*c), &live)
	if err != nil {
		return "", err
	}
	if !found {
		return "", fmt.Errorf("the database container %s does not exist", app.ContainerName(*c))
	}
	saved := app.Vars["OB_IMAGE"]
	if digestPin.MatchString(saved) {
		return saved, nil // compared with the running image like every other pin
	}
	var image localImage
	found, err = dockerInspect(ctx, app, "image", live.Image, &image)
	if err != nil {
		return "", err
	}
	if !found || len(image.RepoDigests) == 0 {
		return "", errors.New("the running database image has no registry digest, so it cannot be kept safely")
	}
	repository, _, _ := strings.Cut(saved, ":")
	for _, digest := range image.RepoDigests {
		if strings.HasPrefix(digest, repository+"@") {
			return digest, nil
		}
	}
	return image.RepoDigests[0], nil
}

// serviceReport compares running containers with one configuration. Messages
// name settings but never contain their values.
type serviceReport struct {
	services map[string]state.UpgradeService
	drift    []string // needs an operator decision
	notReady []string // correct, but not healthy at this moment
}

func (r *serviceReport) differs(c blueprint.Component, format string, args ...any) {
	r.drift = append(r.drift, components.Canonical(c.Name)+": "+fmt.Sprintf(format, args...))
}

func (r *serviceReport) err() error {
	if problems := append(slices.Clone(r.drift), r.notReady...); len(problems) > 0 {
		return fmt.Errorf("the running services do not match the saved deployment:\n  - %s", strings.Join(problems, "\n  - "))
	}
	return nil
}

// inspectServices compares all six containers with app. With allowNew set, a
// setting that this CLI's blueprint introduces may be absent from containers
// created by an older release.
func inspectServices(ctx context.Context, app *runtime.App, allowNew bool) (*serviceReport, error) {
	report := &serviceReport{services: map[string]state.UpgradeService{}}
	for _, c := range app.BP.OrderedComponents() {
		var live liveContainer
		found, err := dockerInspect(ctx, app, "container", app.ContainerName(c), &live)
		if err != nil {
			return nil, err
		}
		if !found {
			report.differs(c, "container %s does not exist", app.ContainerName(c))
			continue
		}
		ref := blueprint.Expand(c.Image, app.ComponentVars(c))
		var image localImage
		found, err = dockerInspect(ctx, app, "image", ref, &image)
		if err != nil {
			return nil, err
		}
		if !found || image.ID == "" || live.Image != image.ID {
			report.differs(c, "runs another image than %s", ref)
			continue
		}
		labels := live.Config.Labels
		if labels["io.aivision.product"] != "aivision" || labels["aivision.forge.namespace"] != app.BP.Metadata.Namespace || labels["aivision.forge.component"] != c.Name {
			report.differs(c, "container %s does not belong to namespace %s", app.ContainerName(c), app.BP.Metadata.Namespace)
			continue
		}
		compareContainer(report, app, c, live, image, allowNew)
		if live.State.Status != "running" {
			report.differs(c, "is %s", live.State.Status)
		} else if (live.State.Health != nil && live.State.Health.Status != "healthy") || !app.Healthy(ctx, c) {
			report.notReady = append(report.notReady, components.Canonical(c.Name)+": is not healthy")
		}
		report.services[components.Canonical(c.Name)] = state.UpgradeService{Image: ref, ContainerID: live.ID, StartedAt: live.State.StartedAt}
	}
	return report, ctx.Err()
}

// Docker itself adds these from the client's proxy configuration.
var proxyVariable = regexp.MustCompile(`(?i)^(http|https|ftp|no|all)_proxy$`)

var singleVariable = regexp.MustCompile(`^\$\{([A-Z0-9_]+)\}$`)

func compareContainer(report *serviceReport, app *runtime.App, c blueprint.Component, live liveContainer, image localImage, allowNew bool) {
	vars := app.ComponentVars(c)
	environment := func(rows []string) map[string]string {
		values := map[string]string{}
		for _, row := range rows {
			key, value, _ := strings.Cut(row, "=")
			values[key] = value
		}
		return values
	}
	actual, inherited, expected := environment(live.Config.Env), environment(image.Config.Env), app.ResolveEnv(c, vars)
	var names []string
	for name, value := range expected {
		got, present := actual[name]
		switch {
		case present && got == value:
			continue
		case !present && allowNew:
			// Only a value the operator saved explicitly can be lost here.
			variable := singleVariable.FindStringSubmatch(c.Env[name])
			if variable == nil || app.Overrides[variable[1]] == "" {
				continue
			}
		}
		names = append(names, name)
	}
	// A setting added outside aiv would disappear with the container. If a
	// release retires a blueprint setting, exempt its name here.
	for name, value := range actual {
		_, managed := expected[name]
		if original, fromImage := inherited[name]; !managed && (!fromImage || original != value) && !proxyVariable.MatchString(name) {
			names = append(names, name)
		}
	}
	slices.Sort(names)
	for _, name := range names {
		report.differs(c, "running %s differs from the saved setting", name)
	}
	if len(c.Entrypoint) == 0 && len(c.Command) == 0 && c.Name != "oceanbase" &&
		(!slices.Equal(live.Config.Entrypoint, image.Config.Entrypoint) || !slices.Equal(live.Config.Cmd, image.Config.Cmd)) {
		report.differs(c, "uses a custom startup command")
	}
	network := app.DockerNetwork()
	if _, attached := live.NetworkSettings.Networks[network]; live.HostConfig.NetworkMode != network || !attached || len(live.NetworkSettings.Networks) != 1 {
		report.differs(c, "is not attached only to network %s", network)
	}

	published := func(ip, host, container string) string {
		return strings.Trim(ip, "[]") + " " + host + " " + strings.TrimSuffix(container, "/tcp")
	}
	var wantPorts, gotPorts []string
	for _, port := range blueprint.ExpandSlice(c.Ports, vars) {
		address, container, _ := cutLast(port, ":")
		ip, host, _ := cutLast(address, ":")
		wantPorts = append(wantPorts, published(ip, host, container))
	}
	for container, bindings := range live.HostConfig.PortBindings {
		for _, binding := range bindings {
			gotPorts = append(gotPorts, published(binding.HostIP, binding.HostPort, container))
		}
	}
	slices.Sort(wantPorts)
	slices.Sort(gotPorts)
	if !slices.Equal(wantPorts, gotPorts) {
		report.differs(c, "published ports differ from the saved setting")
	}

	storage := map[string]string{} // target -> volume name or bind source
	for _, volume := range blueprint.ExpandSlice(c.Volumes, vars) {
		name, target, _ := cutLast(volume, ":")
		storage[target] = name
	}
	for _, mount := range blueprint.ExpandSlice(c.Mounts, vars) {
		fields := map[string]string{}
		for _, field := range strings.Split(mount, ",") {
			key, value, _ := strings.Cut(field, "=")
			fields[key] = value
		}
		storage[fields["target"]] = filepath.Clean(fields["source"])
	}
	for _, mount := range live.Mounts {
		source := mount.Name
		if mount.Type == "bind" {
			source = filepath.Clean(mount.Source)
		}
		if want, declared := storage[mount.Destination]; declared && mount.RW && want == source {
			delete(storage, mount.Destination)
		} else if declared || mount.RW {
			report.differs(c, "storage at %s differs from the saved setting", mount.Destination)
			delete(storage, mount.Destination)
		}
	}
	for target := range storage {
		report.differs(c, "storage at %s is not mounted", target)
	}
}

func cutLast(s, separator string) (before, after string, found bool) {
	i := strings.LastIndex(s, separator)
	if i < 0 {
		return "", s, false
	}
	return s[:i], s[i+len(separator):], true
}

// verifyVersionEndpoint compares the release and backend build reported by the
// running backend with the bundle's manifest.
func verifyVersionEndpoint(ctx context.Context, base string, m upgradeManifest) error {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/api/v1/version", nil)
	if err != nil {
		return err
	}
	client := &http.Client{
		Transport:     &http.Transport{DisableKeepAlives: true}, // no proxy for a loopback address
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("query the version endpoint: %w", err)
	}
	defer response.Body.Close()
	var report struct {
		Data struct {
			Expected struct {
				Version   string `json:"product_version"`
				Channel   string `json:"channel"`
				SourceSHA string `json:"source_sha"`
				BuildID   string `json:"build_id"`
			} `json:"expected"`
			Backend map[string]any `json:"backend"`
		} `json:"data"`
	}
	if response.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(response.Body, 1<<20)).Decode(&report) != nil {
		return fmt.Errorf("the version endpoint returned HTTP %d without a version record", response.StatusCode)
	}
	expected := report.Data.Expected
	if expected.Version != m.Version || expected.Channel != m.Channel || expected.SourceSHA != m.SourceSHA || expected.BuildID != m.BuildID {
		return errors.New("the version endpoint reports another release than the bundle")
	}
	for _, field := range []string{"component", "product_version", "source_sha", "build_id"} {
		if want := m.Components["aivision-be"][field]; want == nil || !reflect.DeepEqual(report.Data.Backend[field], want) {
			return fmt.Errorf("the responding backend's %s differs from the bundle", field)
		}
	}
	return nil
}
