//go:build !windows

package upgrade

import (
	"errors"
	"fmt"
	"maps"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
)

type portBindings map[string][]struct{ HostIP, HostPort string }

type container struct {
	ID, Name, Image string
	Config          config
	State           struct {
		Running, Restarting, Dead, OOMKilled bool
		ExitCode                             int
		Status                               string
		Health                               *struct{ Status string }
	}
	HostConfig struct {
		NetworkMode  string
		PortBindings portBindings
	}
	NetworkSettings struct {
		Networks map[string]any
		Ports    portBindings
	}
	Mounts []struct {
		Type, Source, Destination, Name string
		RW                              bool
	}
}

func (c *container) checkPorts(specs []string) bool {
	want := map[string]string{}
	for _, spec := range specs {
		parts := strings.LastIndexByte(spec, ':')
		if parts < 0 {
			return false
		}
		ip, port, err := net.SplitHostPort(spec[:parts])
		n, parseErr := strconv.ParseUint(port, 10, 16)
		if err != nil || parseErr != nil || n == 0 {
			return false
		}
		if ip != "" {
			addr := net.ParseIP(ip)
			if addr == nil {
				return false
			}
			ip = addr.String()
		}
		want[spec[parts+1:]+"/tcp"] = net.JoinHostPort(ip, port)
	}
	match := func(bindings portBindings, published bool) bool {
		got := map[string]string{}
		for key, endpoints := range bindings {
			for _, binding := range endpoints {
				ip := binding.HostIP
				if ip != "" {
					addr := net.ParseIP(ip)
					if addr == nil {
						return false
					}
					ip = addr.String()
					// Docker may publish both wildcard families when the
					// operator left the bind IP unspecified. Explicit binds
					// must still match on both sides of the mapping.
					if published && addr.IsUnspecified() && want[key] == ":"+binding.HostPort {
						ip = ""
					}
				}
				got[key] = net.JoinHostPort(ip, binding.HostPort)
				if got[key] != want[key] {
					return false
				}
			}
		}
		return maps.Equal(got, want)
	}
	return match(c.HostConfig.PortBindings, false) && (!c.State.Running || match(c.NetworkSettings.Ports, true))
}

func (c *container) mounted(kind, source, dest string) bool {
	found := false
	for _, m := range c.Mounts {
		if m.Destination != dest {
			continue
		}
		if found || !m.RW || m.Type != kind {
			return false
		}
		if kind == "volume" {
			found = m.Name == source
		} else {
			found = filepath.Clean(m.Source) == filepath.Clean(source)
		}
		if !found {
			return false
		}
	}
	return found
}

func (o *operation) checkResources(c blueprint.Component, live *container) error {
	a := o.app
	role := components.Canonical(c.Name)
	labels := live.Config.Labels
	if live.ID == "" || live.Name != "/"+a.ContainerName(c) ||
		labels["io.aivision.product"] != "aivision" || labels["io.aivision.component"] != role ||
		labels["aivision.forge.namespace"] != a.State.Namespace || labels["aivision.forge.component"] != c.Name {
		return errors.New("wrong container name, role or namespace")
	}
	network := a.DockerNetwork()
	_, attached := live.NetworkSettings.Networks[network]
	if network == "" || live.HostConfig.NetworkMode != network || !attached || len(live.NetworkSettings.Networks) != 1 {
		return errors.New("network differs from the saved deployment")
	}
	if !live.checkPorts(blueprint.ExpandSlice(c.Ports, a.ComponentVars(c))) {
		return errors.New("published ports differ from the saved deployment")
	}
	switch role {
	case "database":
		if !live.mounted("volume", "aivforge-ob-data-"+a.State.Namespace, "/root/ob") ||
			!live.mounted("volume", "aivforge-ob-config-"+a.State.Namespace, "/root/.obd/cluster") {
			return errors.New("expected both original writable OceanBase volumes")
		}
	case "data-backend":
		if !live.mounted("bind", a.Vars["SIGNOZ_METASTORE_DIR"], "/var/lib/signoz") {
			return errors.New("expected the original writable metastore bind at /var/lib/signoz")
		}
	}
	return nil
}

var privateSettings = map[string][]string{
	"oceanbase":       {"OB_TENANT_NAME", "OB_TENANT_PASSWORD", "OB_SYS_PASSWORD"},
	"signoz-ob":       {"SIGNOZ_TELEMETRYSTORE_PROVIDER", "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN", "SIGNOZ_INGEST_INTERNAL_KEY"},
	"antcollector-gw": {"SIGNOZ_INGEST_INTERNAL_KEY", "AIVISION_INGEST_SECRET"},
	"be": {
		"DB_ENGINE", "DB_NAME", "DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD",
		"SECRET_KEY", "AIVISION_INGEST_SECRET", "AGENTLENS_TOKEN", "SIGNOZ_USER_ROOT_PASSWORD",
		// v0.7.1 already supplies all three effective values to the backend.
		"AIVISION_NATIVE_TRACE_HISTORY_START", "AIVISION_NATIVE_TRACE_MAX_WINDOWS", "AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS",
	},
	"agentlens": {"AGENTLENS_OB_URL", "SIGNOZ_OB_URL", "SIGNOZ_ORG_ID", "AGENTLENS_TOKEN"},
}

func checkStartup(name string, cfg config) bool {
	switch name {
	case "be":
		return len(cfg.Cmd) == 0 && len(cfg.Entrypoint) == 1 && slices.Contains([]string{"/usr/local/bin/docker-entrypoint.sh", "/app/docker-entrypoint.sh"}, cfg.Entrypoint[0])
	case "agentlens":
		return len(cfg.Cmd) == 0 && len(cfg.Entrypoint) == 1 && slices.Contains([]string{"/usr/local/bin/agentlens-entrypoint", "/app/agentlens-entrypoint"}, cfg.Entrypoint[0])
	case "signoz-ob":
		return slices.Equal(cfg.Entrypoint, []string{"/app/signoz"}) && slices.Equal(cfg.Cmd, []string{"server"})
	}
	return true
}

// Docker overlays by exact name. Diagnosis and SigNoz additionally fold case.
// Reject ambiguous connections and startup defaults that could redirect data.
func (o *operation) checkConfig(c blueprint.Component, cfg config, defaults bool) error {
	if !checkStartup(c.Name, cfg) {
		return errors.New("unexpected database consumer startup command")
	}
	want := o.app.ResolveEnv(c, o.app.ComponentVars(c))
	got := map[string]string{}
	for _, row := range cfg.Env {
		key, val, ok := strings.Cut(row, "=")
		if !ok {
			continue
		}
		if c.Name == "agentlens" || strings.HasPrefix(key, "SIGNOZ_") {
			folded := strings.ToUpper(key)
			if key != folded && (slices.Contains(privateSettings[c.Name], folded) || folded == "SIGNOZ_SPANS_TABLE" || folded == "SIGNOZ_TELEMETRYSTORE_OCEANBASE_TABLE__PREFIX") {
				return errors.New("ambiguous database setting")
			}
		}
		if _, duplicate := got[key]; duplicate {
			return errors.New("duplicate container environment key")
		}
		got[key] = val
	}
	if defaults {
		maps.Copy(got, want)
	}
	for _, key := range privateSettings[c.Name] {
		if val, ok := got[key]; !ok || val != want[key] {
			return fmt.Errorf("private setting %s differs from the deployment", key)
		}
	}
	checkDefault := func(key, expected string) bool {
		val, ok := got[key]
		return !ok || val == expected
	}
	if c.Name == "be" && !checkDefault("DJANGO_SETTINGS_MODULE", "aivision_backend.settings") ||
		c.Name == "agentlens" && !checkDefault("SIGNOZ_SPANS_TABLE", "signoz_traces") ||
		c.Name == "signoz-ob" && (!checkDefault("SIGNOZ_TELEMETRYSTORE_OCEANBASE_TABLE__PREFIX", "signoz") ||
			got["STORAGE"] != "" && got["STORAGE"] != "oceanbase") {
		return errors.New("unexpected database connection defaults")
	}
	return nil
}

func (o *operation) checkRunningImage(c blueprint.Component, live *container, partial, target bool) (bool, error) {
	r := o.record
	ref := live.Config.Image
	if c.Name == "oceanbase" {
		if live.Image != r.DatabaseID || ref != r.Database && (target || ref != o.originalDB) {
			return false, errors.New("database image changed")
		}
		return ref == r.Database, nil
	}
	role, _ := components.Lookup(c.Name)
	isSource, isTarget := ref == r.Source.Images[role.DockerName], ref == r.Target.Images[role.DockerName]
	if c.Name == "be" {
		isSource = isSource && slices.Contains(live.Config.Env, releasekit.ManifestVar+"="+o.original[releasekit.ManifestVar])
		isTarget = isTarget && slices.Contains(live.Config.Env, releasekit.ManifestVar+"="+o.kit.Overrides[releasekit.ManifestVar])
	}
	allowed := isSource
	if target {
		allowed = isTarget
	} else if partial {
		allowed = isSource || isTarget
	}
	if !allowed {
		return false, errors.New("running image or release identity differs from the manifest")
	}
	img, err := o.localImage(ref)
	if err != nil || img.ID != live.Image {
		return false, errors.New("running image ID differs from the local digest")
	}
	if isSource && !img.matchesBuild(r.Source, role) || isTarget && !img.matchesBuild(r.Target, role) {
		return false, errors.New("running image build differs from the manifest")
	}
	return isTarget, nil
}

// A stopped or missing container is admissible only during a recorded cast.
// Never grant that exception for a CLI-only retry or a fresh admission.
func (o *operation) inventory(target bool) (bool, error) {
	a := o.app
	r := o.record
	partial := !target && (r.Stage == stopping || r.Stage == applying || r.Stage == verifying)
	for _, volume := range []string{"aivforge-ob-data-", "aivforge-ob-config-"} {
		name := volume + a.State.Namespace
		v, err := inspect[struct{ Name string }](a, "volume", name)
		if err != nil || v.Name != name {
			return false, errors.New("the original OceanBase volumes must be present")
		}
	}
	dir := a.Vars["SIGNOZ_METASTORE_DIR"]
	if info, err := os.Stat(dir); err != nil || !info.IsDir() || !filepath.IsAbs(dir) {
		return false, errors.New("restore the original SigNoz metastore directory")
	}
	if r.Stage == "" {
		r.SourceIDs = make(map[string]string)
	}
	allTarget := true
	for _, c := range a.BP.OrderedComponents() {
		role := components.Canonical(c.Name)
		live, err := inspect[container](a, "container", a.ContainerName(c))
		if errors.Is(err, absent) && partial {
			// Before applying, the CLI has not removed anything. Only an
			// explicitly removed, previously verified failed consumer may be gone.
			if r.Stage == stopping {
				if err := a.VerifyRemovedConsumer(c, r.SourceIDs[c.Name]); err != nil {
					return false, err
				}
			}
			allTarget = false
			continue
		}
		if err != nil {
			return false, fmt.Errorf("cannot verify %s container: %w", role, err)
		}
		if err := o.checkResources(c, live); err != nil {
			return false, fmt.Errorf("%s: %w", role, err)
		}
		if r.Stage == stopping && r.SourceIDs != nil && r.SourceIDs[c.Name] != live.ID {
			return false, fmt.Errorf("%s container identity changed during shutdown", role)
		}
		if err := o.checkConfig(c, live.Config, false); err != nil {
			return false, fmt.Errorf("%s: %w", role, err)
		}
		onTarget, err := o.checkRunningImage(c, live, partial && r.Stage != stopping, target || r.Stage == verifying)
		if err != nil {
			return false, fmt.Errorf("%s: %w", role, err)
		}
		st := live.State
		if r.Stage == stopping && role != "database" && !st.Running &&
			(st.Status != "exited" || st.ExitCode != 0 || st.OOMKilled || st.Restarting || st.Dead) {
			return false, fmt.Errorf("%s failed shutdown; inspect it, then stop it cleanly or explicitly remove the failed container", role)
		}
		healthy := st.Running && st.Status == "running" && !st.Restarting && !st.Dead && !st.OOMKilled &&
			(st.Health == nil || st.Health.Status == "healthy") && a.CheckHealth(c)
		if !healthy && (!partial || r.Stage == stopping && role == "database") {
			return false, fmt.Errorf("%s failed its running or readiness check", role)
		}
		if r.Stage == "" {
			r.SourceIDs[c.Name] = live.ID
		}
		allTarget = allTarget && onTarget && healthy
		if target {
			component, _ := components.Lookup(c.Name)
			if build, ok := o.record.Target.Builds[component.DockerName]; ok {
				fmt.Printf("Verified %s healthy version=%s build=%s %s\n", role, build.Version, build.ID, live.Config.Image)
			} else {
				fmt.Printf("Verified %s healthy %s\n", role, live.Config.Image)
			}
		}
	}
	return allTarget, nil
}
