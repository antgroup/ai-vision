package runtime

import (
	"context"
	"time"
)

// DeployUpgrade replaces the services using images already verified on this
// host. The caller holds the deployment and driver ownership locks, which are
// not reentrant. Unlike Cast, a failure to save the new state is an error.
func (a *App) DeployUpgrade() error {
	a.requireState = true
	// Applies to this run only: Overrides, and so the saved setting, keep the
	// operator's IMAGE_PULL. Once services stop, no step may need a registry.
	a.Vars["IMAGE_PULL"] = "missing"
	return a.deployLocked()
}

// SaveDeployment records services that already run this configuration. It
// completes a deployment that was interrupted before its state was written.
func (a *App) SaveDeployment(discovered map[string]string) error {
	a.requireState = true
	meta := a.deployMeta()
	for key, value := range discovered {
		meta.Discovered[key] = value
	}
	for _, c := range a.BP.OrderedComponents() {
		a.recordComponent(&meta, c)
	}
	return a.saveDeployment(meta)
}

// Healthy runs a component's readiness probe once.
func (a *App) Healthy(ctx context.Context, c Component) bool {
	if c.Health == nil {
		return true
	}
	h := a.componentHealth(c, a.ComponentVars(c))
	ok, _ := a.Log.Probe(ctx, h, parseDur(h.Timeout, 3*time.Second))
	return ok
}
