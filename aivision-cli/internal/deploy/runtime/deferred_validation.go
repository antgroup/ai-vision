package runtime

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/url"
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
	data, _ := json.Marshal(struct {
		Version    string
		Metadata   Metadata
		Components []Component
		Config     Config
	}{a.BP.APIVersion, a.BP.Metadata, a.BP.Components, config})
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
