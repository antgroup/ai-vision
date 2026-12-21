package runtime

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/url"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
)

var deferredRequiredComponents = []string{"signoz-ob", "be", "agentlens", "antcollector-gw", "fe"}

func (a *App) deferredBlueprintHash() string {
	vars := map[string]string{}
	for key, value := range a.BP.Config.Vars {
		switch key {
		case "OB_MANAGED", "OB_HOST", "OB_HOST_LOCAL", "OB_HOST_PORT", "OB_PORT_LOCAL", "OB_TENANT", "OB_USER", "OB_TENANT_PASSWORD":
			continue
		}
		vars[key] = value
	}
	config := a.BP.Config
	config.Vars = vars
	config.Workdir = a.State.Workdir
	// Hash resolved settings as well as the literal blueprint. Environment
	// fallback in templates must not silently select another network or image.
	effective := map[string]string{"DOCKER_NETWORK": a.DockerNetwork(), "SOURCE_ROOT": a.SourceRoot()}
	for key := range a.BP.Config.Vars {
		switch components.VarKey(key) {
		case "OB_MANAGED", "OB_HOST", "OB_HOST_LOCAL", "OB_HOST_PORT", "OB_PORT_LOCAL", "OB_TENANT", "OB_USER", "OB_TENANT_PASSWORD", "OB_USER_URL", "OCEANBASE_DSN", "AGENTLENS_OB_URL", "SIGNOZ_OB_URL", "OB_PREFLIGHT_CMD", "MYSQL_CMD", "MYSQL_HEALTH_CMD", "ORG_ID":
			continue
		}
		if key == storageKeyEnv && a.BP.Config.Vars[key] == "" {
			// The CLI generates this key at first startup, after the initial hash.
			continue
		}
		effective[key] = a.Vars[key]
	}
	for _, role := range deferredRequiredComponents {
		if c := a.BP.Component(role); c != nil {
			cv := a.ComponentVars(*c)
			effective["component/"+role+"/image"] = expand(c.Image, cv)
			effective["component/"+role+"/network"] = expand(c.Network, cv)
			effective["component/"+role+"/name"] = a.ContainerName(*c)
		}
	}
	data, _ := json.Marshal(struct {
		Version    string
		Metadata   Metadata
		Components []Component
		Config     Config
		Effective  map[string]string
	}{a.BP.APIVersion, a.BP.Metadata, a.BP.Components, config, effective})
	return fmt.Sprintf("%x", sha256.Sum256(data))
}

// ValidateDeferredDeployment runs before mutations and again before READY.
func (a *App) ValidateDeferredDeployment() error {
	if a.BP.Metadata.Product != "aivision" {
		return fmt.Errorf("deferred setup requires the product image blueprint")
	}
	for _, name := range deferredRequiredComponents {
		c := a.BP.Component(name)
		if c == nil || !c.IsEnabled() || c.Kind != "container" || c.Image == "" || c.Health == nil || c.Repo != nil || len(c.Build) != 0 {
			return fmt.Errorf("deferred setup requires enabled product component %s with its health check", name)
		}
	}
	if a.Deferred != nil && (a.Deferred.BlueprintHash == "" || a.Deferred.BlueprintHash != a.deferredBlueprintHash()) {
		return fmt.Errorf("deployment blueprint differs from the recorded deferred installation")
	}
	return a.validateDeferredConnections()
}

func (a *App) validateDeferredConnections() error {
	expectedDSN := fmt.Sprintf("%s:%s@tcp(%s:%s)/signoz?charset=utf8mb4", a.Vars["OB_USER"], a.Vars["OB_TENANT_PASSWORD"], a.Vars["OB_HOST"], a.Vars["OB_HOST_PORT"])
	if a.Vars["OCEANBASE_DSN"] != expectedDSN {
		return fmt.Errorf("OCEANBASE_DSN must be derived from the configured OceanBase target")
	}
	expected := map[string]map[string]string{
		"signoz-ob": {"SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN": expectedDSN},
		"be":        {"DB_HOST": a.Vars["OB_HOST"], "DB_PORT": a.Vars["OB_HOST_PORT"], "DB_NAME": "aivision", "DB_USER": a.Vars["OB_USER"], "DB_PASSWORD": a.Vars["OB_TENANT_PASSWORD"]},
		"agentlens": {},
	}
	user := url.User(a.Vars["OB_USER"]).String()
	for key, database := range map[string]string{"AGENTLENS_OB_URL": "agentlens", "SIGNOZ_OB_URL": "signoz"} {
		expected["agentlens"][key] = fmt.Sprintf("mysql+pymysql://%s:%s@%s:%s/%s?charset=utf8mb4", user, a.Vars["OB_TENANT_PASSWORD"], a.Vars["OB_HOST"], a.Vars["OB_HOST_PORT"], database)
	}
	for name, fields := range expected {
		c := a.BP.Component(name)
		if c == nil {
			return fmt.Errorf("missing database consumer %s", name)
		}
		env := a.ResolveEnv(*c, a.ComponentVars(*c))
		for key, value := range fields {
			if env[key] != value {
				return fmt.Errorf("database consumer %s has an inconsistent %s setting", name, key)
			}
		}
	}
	return nil
}

// deferredServiceHealth is shared by final startup validation and read-only
// status. A responsive endpoint alone cannot establish container ownership.
func (a *App) deferredServiceHealth(ctx context.Context, c Component) (string, string, error) {
	reader := *a
	reader.Ctx = ctx
	id, bootstrap, err := reader.deferredContainer(c)
	if err != nil {
		return "unverified", "down", err
	}
	if id == "" {
		return "absent", "down", fmt.Errorf("required service %s is absent", c.Name)
	}
	if bootstrap {
		return "initializing", "down", fmt.Errorf("service %s is still a bootstrap container", c.Name)
	}
	status, err := a.Docker.ContainerState(ctx, id)
	if err != nil {
		return "unverified", "down", err
	}
	if status != "running" {
		return status, "down", fmt.Errorf("required service %s is not running", c.Name)
	}
	if c.Health == nil {
		return status, "down", fmt.Errorf("required service %s has no health check", c.Name)
	}
	h := a.componentHealth(c, a.ComponentVars(c))
	if len(h.ExecArgv) > 2 {
		h.ExecArgv[2] = id
	}
	if ok, _ := a.Log.Probe(ctx, h, parseDur(h.Timeout, 3*time.Second)); !ok {
		return status, "down", fmt.Errorf("required service %s is unhealthy", c.Name)
	}
	// Detect an exit or replacement during the endpoint probe. Never count a
	// healthy foreign installation that reused the physical name.
	current, currentBootstrap, err := reader.deferredContainer(c)
	if err != nil {
		return "unverified", "down", err
	}
	if current != id || currentBootstrap {
		return "unverified", "down", fmt.Errorf("service %s changed ownership during its health check", c.Name)
	}
	status, err = a.Docker.ContainerState(ctx, id)
	if err != nil {
		return "unverified", "down", err
	}
	if status != "running" {
		return status, "down", fmt.Errorf("required service %s exited during its health check", c.Name)
	}
	return status, "ok", nil
}

func (a *App) checkDeferredReadiness() error {
	for _, role := range deferredRequiredComponents {
		c := a.BP.Component(role)
		if c == nil {
			return fmt.Errorf("required service %s is missing", role)
		}
		if _, _, err := a.deferredServiceHealth(a.Ctx, *c); err != nil {
			return err
		}
	}
	return nil
}
