//go:build !windows

// Package upgrade upgrades the built-in Docker product on managed OceanBase CE.
package upgrade

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/compose"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/runner"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

var selectInstance = errors.New("cannot identify one managed Docker instance; specify the original --namespace and --workdir")

// Discover never creates missing state or treats the current directory's
// blueprint as the installed one. Repeat ownership checks under lock at apply.
func Discover(ctx context.Context, embedded, workdir, namespace string) (*state.State, error) {
	if workdir == "" {
		bp, err := blueprint.Parse([]byte(embedded))
		if err != nil {
			return nil, err
		}
		workdir = bp.Config.Workdir
	}
	workdir = blueprint.CleanPath(workdir, nil)
	if namespace == "" {
		entries, err := os.ReadDir(workdir)
		if err != nil {
			return nil, selectInstance
		}
		for _, entry := range entries {
			if !entry.IsDir() || blueprint.ValidateNamespace(entry.Name()) != nil {
				continue
			}
			owner, err := compose.Ownership(filepath.Join(workdir, entry.Name(), "state"))
			if err != nil {
				return nil, err
			}
			if owner != compose.Unowned {
				if namespace != "" {
					return nil, selectInstance
				}
				namespace = entry.Name()
			}
		}
		if namespace == "" {
			return nil, selectInstance
		}
		docker := runner.NewDocker(runner.SilentLogger())
		out, err := exec.CommandContext(ctx, docker.Bin, "container", "ls", "--all", "--filter",
			"label=io.aivision.product=aivision", "--format", `{{.Label "aivision.forge.namespace"}}`).Output()
		if err != nil || len(out) == 0 {
			return nil, selectInstance
		}
		for _, label := range strings.Split(strings.TrimSuffix(string(out), "\n"), "\n") {
			if label != namespace {
				return nil, selectInstance
			}
		}
	}
	if err := blueprint.ValidateNamespace(namespace); err != nil {
		return nil, err
	}
	s := state.NewState(workdir, namespace)
	if _, err := deploymentMeta(s); err != nil {
		return nil, err
	}
	return s, nil
}

func deploymentMeta(s *state.State) (*state.DeployMeta, error) {
	for _, dir := range []string{s.Root, s.StateDir} {
		if info, err := os.Lstat(dir); err != nil || !info.IsDir() {
			return nil, selectInstance
		}
	}
	owner, err := compose.Ownership(s.StateDir)
	if err != nil {
		return nil, err
	}
	if owner != compose.LegacyOwner {
		return nil, errors.New("upgrade requires Docker deployment state, excluding Compose and Kubernetes")
	}
	if _, err := os.Lstat(filepath.Join(s.StateDir, state.DeferredStateFile)); !errors.Is(err, os.ErrNotExist) {
		return nil, errors.New("deferred or external databases require manual maintenance")
	}
	for _, name := range []string{"vars.json", "meta.json"} {
		if info, err := os.Lstat(filepath.Join(s.StateDir, name)); err != nil || !info.Mode().IsRegular() {
			return nil, fmt.Errorf("restore the original regular state/%s", name)
		}
	}
	m, err := s.LoadMeta()
	if err != nil || m.Namespace != s.Namespace || m.Blueprint != "(built-in)" || m.DatastoreBackend != "oceanbase" ||
		m.Containers["oceanbase"] == "" || m.Discovered["ORG_ID"] == "" || len(m.Containers) != len(components.All()) {
		return nil, errors.New("expected the built-in managed Docker OceanBase CE deployment and its original metadata")
	}
	return m, nil
}

func targetApp(ctx context.Context, s *state.State, embedded string, meta *state.DeployMeta, vars map[string]string) (*runtime.App, error) {
	bp, err := blueprint.Parse([]byte(embedded))
	if err != nil {
		return nil, err
	}
	bp.Metadata.Namespace, bp.Config.Workdir = s.Namespace, s.Workdir
	if meta.SourceRoot != "" {
		bp.Config.SourceRoot = meta.SourceRoot
	}
	// These commands are executed by the built-in lifecycle, including the
	// SQL readiness check. Never run arbitrary saved shell overrides in a plan.
	for _, key := range []string{"MYSQL_CMD", "MYSQL_HEALTH_CMD"} {
		if value, ok := vars[key]; ok && value != bp.Config.Vars[key] {
			return nil, errors.New("custom SQL hooks require the original maintenance procedure")
		}
	}
	maps.Copy(bp.Config.Vars, components.NormalizeVars(vars))
	components.AddRoleReferences(bp.Config.Vars)
	if err := bp.Validate(); err != nil {
		return nil, errors.New("invalid product deployment configuration")
	}
	app, err := runtime.NewApp(bp, runner.SilentLogger(), false, false)
	if err != nil || !app.OBManaged() || app.Vars["OB_BACKEND"] != "oceanbase" || app.Vars["OB_HOST"] != app.Vars["OB_CONTAINER"] ||
		app.Vars["OB_HOST_PORT"] != "2881" || app.State.StateDir != s.StateDir || app.Vars["STATE_DIR"] != s.StateDir || app.Vars["NAMESPACE"] != s.Namespace ||
		app.Vars["LOG_DIR"] != s.LogDir || len(bp.OrderedComponents()) != len(components.All()) {
		return nil, errors.New("saved settings must resolve to the original managed Docker OceanBase CE database")
	}
	app.Ctx, app.Overrides = ctx, vars
	app.Vars["BLUEPRINT_PATH"] = "(built-in)"
	app.Vars["ORG_ID"] = meta.Discovered["ORG_ID"]
	// Use the container's existing password as in the CE readiness probe
	// in Compose. Neither the host shell nor Docker argv needs its value.
	sql := func(prefix string) string {
		probe := `export MYSQL_PWD="$OB_TENANT_PASSWORD"; exec ` + prefix + `obclient -h127.0.0.1 -P2881 "$@"`
		return "docker exec " + shellQuote(app.Vars["OB_CONTAINER"]) + " /bin/sh -ec " + shellQuote(probe) + " sh " + shellQuote("-u"+app.Vars["OB_USER"])
	}
	app.Vars["MYSQL_CMD"] = sql("")
	app.Vars["MYSQL_HEALTH_CMD"] = sql("timeout --signal=TERM --kill-after=1s 3s ")
	if err := app.ValidateDatabaseConnections(); err != nil {
		return nil, errors.New("database consumers disagree with the saved OceanBase configuration")
	}
	for _, c := range bp.OrderedComponents() {
		name := app.ContainerName(c)
		if meta.Components[c.Name] != "container" || meta.Containers[c.Name] != name || blueprint.ValidateNamespace(name) != nil {
			return nil, fmt.Errorf("%s container name differs from the installed instance", components.Canonical(c.Name))
		}
	}
	return app, nil
}
