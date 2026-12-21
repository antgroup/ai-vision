package runtime

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

const deferredIDLabel = "io.aivision.deferred-id"
const bootstrapLabel = "io.aivision.deferred-bootstrap"
const bootstrapWaitCommand = "touch /tmp/aiv-init-complete; trap 'exit 0' TERM INT; while :; do sleep 1 & wait $$!; done"

func (a *App) PrepareDeferredDatabase() error {
	unlock, err := state.AcquireDriverOwnershipLock(a.State.StateDir)
	if err != nil {
		return err
	}
	defer unlock()
	if err := a.checkDeploymentDriverMarkers(); err != nil {
		return err
	}

	if err := a.ValidateDeferredDeployment(); err != nil {
		return err
	}
	if err := a.ValidateDiagnosisStorage(); err != nil {
		return err
	}
	if a.Deferred == nil {
		current, err := a.State.LoadDeferred()
		if err != nil {
			return err
		}
		if current != nil {
			return fmt.Errorf("another operation prepared this deployment, retry with the original namespace and workdir")
		}
	}
	if a.Deferred != nil {
		if a.Deferred.Phase == state.DBConfigRequired {
			a.Log.OK("Database configuration required (%s)", a.Deferred.Phase)
			return nil
		}
		return fmt.Errorf("this deployment already has a database configuration attempt")
	}
	if a.BP.Metadata.Product != "aivision" || a.Vars["OB_BACKEND"] != "oceanbase" || !a.OBManaged() {
		return fmt.Errorf("deferred database setup requires the Docker product image blueprint and OceanBase CE")
	}
	for _, file := range []string{"meta.json", "vars.json", "datastore-backend"} {
		if _, err := os.Lstat(filepath.Join(a.State.StateDir, file)); err == nil || !os.IsNotExist(err) {
			return fmt.Errorf("deferred database setup requires a new deployment namespace")
		}
	}
	for _, key := range []string{"OB_HOST", "OB_HOST_PORT", "OB_USER", "OB_TENANT", "OB_TENANT_PASSWORD", "OB_MANAGED", "OCEANBASE_DSN", "AGENTLENS_OB_URL", "SIGNOZ_OB_URL"} {
		if _, exists := a.Overrides[key]; exists {
			return fmt.Errorf("supply database connection settings with --configure-db after installation")
		}
	}
	for _, name := range []string{"signoz-ob", "be", "agentlens", "antcollector-gw", "fe"} {
		if c := a.BP.Component(name); c == nil || !c.IsEnabled() || c.Health == nil {
			return fmt.Errorf("deferred database setup requires the standard product components and health checks")
		}
	}
	if volumes, err := a.checkedDeploymentVolumes(); err != nil {
		return err
	} else if len(volumes) != 0 {
		return fmt.Errorf("deferred database setup requires a namespace without existing database volumes")
	}
	for _, c := range a.BP.OrderedComponents() {
		if c.Kind != "container" || c.Image == "" || c.Repo != nil || len(c.Build) != 0 {
			return fmt.Errorf("deferred database setup requires released product images")
		}
		name := a.ContainerName(c)
		if exists, err := a.checkPhysicalOwner("container", name); err != nil {
			return err
		} else if exists {
			return fmt.Errorf("container %s already exists; choose a fresh deployment namespace", name)
		}
		if components.Canonical(c.Name) != "database" {
			image := expand(c.Image, a.ComponentVars(c))
			if err := a.prepareDeploymentImage(image); err != nil {
				return err
			}
		}
	}
	if err := a.State.EnsureDirs(); err != nil {
		return err
	}
	public, secrets := map[string]string{}, map[string]string{}
	for key, value := range a.Overrides {
		if isSecretKey(key) {
			secrets[key] = value
		} else {
			public[key] = value
		}
	}
	if err := a.State.SaveDeferredSecrets(secrets, false); err != nil {
		return err
	}
	a.Deferred = &state.DeferredDeployment{
		BlueprintSourceRoot: a.BP.Config.SourceRoot, BlueprintHash: a.deferredBlueprintHash(), Version: 1, ID: rand.Text(), Phase: state.DBConfigRequired, Overrides: public,
	}
	if err := a.State.SaveDeferred(a.Deferred); err != nil {
		return err
	}
	a.Log.OK("Database configuration required (%s)", a.Deferred.Phase)
	return nil
}

func (a *App) prepareDeploymentImage(image string) error {
	if image == "" {
		return fmt.Errorf("a released image is required for each service")
	}
	if a.Vars["IMAGE_PULL"] == "always" || !a.Docker.ImageExists(a.Ctx, image) {
		if _, err := a.Docker.Run(a.Ctx, true, "pull", image); err != nil {
			return fmt.Errorf("could not pull deployment image %s", image)
		}
	}
	return nil
}

func (a *App) ConfigureDeferredDatabase(target *state.DatabaseTarget) error {
	unlock, err := state.AcquireDriverOwnershipLock(a.State.StateDir)
	if err != nil {
		return err
	}
	defer unlock()
	if err := a.checkDeploymentDriverMarkers(); err != nil {
		return err
	}

	d := a.Deferred
	if target == nil || a.OBManaged() {
		return fmt.Errorf("supply external OceanBase settings to configure this deployment")
	}
	if d.Target != nil && *d.Target != *target {
		return fmt.Errorf("database initialization is tied to the recorded host, port and tenant")
	}
	if err := a.ValidateDeferredDeployment(); err != nil {
		return err
	}
	if err := a.checkDeferredContainers(); err != nil {
		return err
	}
	if err := a.EnsureDiagnosisStorageKey(); err != nil {
		return err
	}
	previouslyPinned := d.Target != nil
	d.Target, d.Phase = target, state.DBInitializing
	d.Failure = nil
	if err := a.State.SaveDeferred(d); err != nil {
		return err
	}
	a.Log.Step("%s", d.Phase)
	fail := func(err error) error {
		d.Phase = state.DBInitFailed
		return errors.Join(err, a.State.SaveDeferred(d))
	}
	if err := a.removeBootstrapContainers(); err != nil {
		return fail(err)
	}
	if err := a.OBPreflight(); err != nil {
		var rejected *databasePrewriteError
		if !previouslyPinned && a.Ctx.Err() == nil && errors.As(err, &rejected) {
			d.Target = nil
		}
		return fail(err)
	}
	if err := a.bootstrapDeferredDatabase(); err != nil {
		if diagnosticErr := a.persistBootstrapFailure(); diagnosticErr != nil {
			return fail(errors.Join(err, diagnosticErr))
		}
		return fail(errors.Join(err, a.removeBootstrapContainers()))
	}
	if err := a.removeBootstrapContainers(); err != nil {
		return fail(err)
	}
	d.User, d.OrgID = a.Vars["OB_USER"], a.Vars["ORG_ID"]
	if err := a.State.SaveDeferredSecrets(map[string]string{"OB_TENANT_PASSWORD": a.Vars["OB_TENANT_PASSWORD"]}, true); err != nil {
		return fail(err)
	}
	d.Phase = state.DBInitialized
	if err := a.State.SaveDeferred(d); err != nil {
		return err
	}
	return a.startDeferredServicesLocked()
}

func (a *App) bootstrapDeferredDatabase() error {
	a.deferredBootstrap = true
	defer func() { a.deferredBootstrap = false }()
	for _, role := range []string{"signoz-ob", "be", "agentlens"} {
		c := *a.BP.Component(role)
		c.Ports = nil
		c.PreStart = nil // images were prepared before installation and preflight already ran
		if role != "signoz-ob" {
			// The image entrypoints run migrations before executing our command.
			// Keep the backend available to its existing docker-exec hooks, with
			// no business listener in this container.
			c.Command = []string{"/bin/sh", "-ec", bootstrapWaitCommand}
			health := *c.Health
			health.HTTP, health.TCP, health.Exec = "", "", ""
			health.ExecArgv = []string{"test", "-f", "/tmp/aiv-init-complete"}
			c.Health = &health
		}
		if err := a.deployComponent(c, map[string]string{}); err != nil {
			a.bootstrapFailureRole = role
			return fmt.Errorf("database initialization failed at %s; existing data was retained. Inspect the persisted initialization diagnostic before retrying", components.Canonical(role))
		}
	}
	if a.Vars["ORG_ID"] == "" {
		return fmt.Errorf("database initialization did not return an organization identity")
	}
	return nil
}

// The initialization entrypoint may exit before creating its completion
// marker. Detect that case without waiting out the regular serving deadline.
func (a *App) waitBootstrapHealth(c Component, h *Health) error {
	retries := h.Retries
	if retries <= 0 {
		retries = 40
	}
	for i := 0; i < retries; i++ {
		if ok, _ := a.Log.Probe(a.Ctx, h, parseDur(h.Timeout, 5*time.Second)); ok {
			return nil
		}
		status, err := a.Docker.ContainerState(a.Ctx, a.ContainerName(c))
		if err != nil || status != "running" {
			return fmt.Errorf("initialization container stopped or is unavailable")
		}
		select {
		case <-time.After(parseDur(h.Interval, 3*time.Second)):
		case <-a.Ctx.Done():
			return a.Ctx.Err()
		}
	}
	return fmt.Errorf("initialization container did not become ready")
}

func (a *App) StartDeferredServices() error {
	unlock, err := state.AcquireDriverOwnershipLock(a.State.StateDir)
	if err != nil {
		return err
	}
	defer unlock()
	if err := a.checkDeploymentDriverMarkers(); err != nil {
		return err
	}

	return a.startDeferredServicesLocked()
}

func (a *App) startDeferredServicesLocked() error {
	if a.Deferred == nil || !a.Deferred.DatabaseInitialized() {
		return fmt.Errorf("database initialization must complete before starting services")
	}
	if err := a.ValidateDeferredDeployment(); err != nil {
		return err
	}
	if err := a.checkDeferredContainers(); err != nil {
		return err
	}
	a.Vars["ORG_ID"] = a.Deferred.OrgID
	a.Deferred.Phase = state.ServicesStarting
	if err := a.State.SaveDeferred(a.Deferred); err != nil {
		return err
	}
	a.Log.Step("%s", a.Deferred.Phase)
	if err := a.deployLocked(); err != nil {
		return fmt.Errorf("database initialization is complete. Service startup failed. Check the last reported component and run aiv cast again in this namespace to resume")
	}
	if err := a.ValidateDeferredDeployment(); err != nil {
		return err
	}
	if err := a.checkDeferredReadiness(); err != nil {
		return fmt.Errorf("database initialization is complete; services are not ready: %w. Run aiv cast again in this namespace to resume", err)
	}
	a.Deferred.Phase = state.DeploymentReady
	if err := a.State.SaveDeferred(a.Deferred); err != nil {
		return err
	}
	a.Log.OK("%s", a.Deferred.Phase)
	a.Log.OK("deploy complete — AI Vision stack is up")
	return nil
}

func (a *App) checkDeferredContainers() error {
	for _, c := range a.BP.OrderedComponents() {
		if _, _, err := a.deferredContainer(c); err != nil {
			return err
		}
	}
	return nil
}

func (a *App) deferredContainer(c Component) (string, bool, error) {
	name := a.ContainerName(c)
	exists, err := a.checkPhysicalOwner("container", name)
	if err != nil || !exists {
		return "", false, err
	}
	out, err := a.Docker.Run(a.Ctx, true, "inspect", "--format",
		`{"id":{{json .Id}},"labels":{{json .Config.Labels}}}`, name)
	if err != nil {
		return "", false, fmt.Errorf("inspect deferred deployment container %s", name)
	}
	var resource struct {
		ID     string
		Labels map[string]string
	}
	if json.Unmarshal([]byte(out), &resource) != nil || resource.ID == "" ||
		resource.Labels[deferredIDLabel] != a.Deferred.ID ||
		resource.Labels["aivision.forge.namespace"] != a.State.Namespace {
		return "", false, fmt.Errorf("container %s does not belong to this deferred deployment", name)
	}
	return resource.ID, resource.Labels[bootstrapLabel] == "true", nil
}

func (a *App) removeBootstrapContainers() error {
	for _, role := range []string{"agentlens", "be", "signoz-ob"} {
		c := *a.BP.Component(role)
		id, bootstrap, err := a.deferredContainer(c)
		if err != nil {
			return err
		}
		if !bootstrap {
			continue
		}
		// No service listener was published. Send TERM so image entrypoints
		// can stop any in-progress migrations before the container is removed.
		if _, err := a.Docker.Run(a.Ctx, true, "stop", "--time", "60", id); err != nil {
			return fmt.Errorf("could not stop the previous %s initialization container", role)
		}
		if _, err := a.Docker.Run(a.Ctx, true, "rm", id); err != nil {
			return fmt.Errorf("could not remove the previous %s initialization container", role)
		}
	}
	return nil
}

type databasePrewriteError struct{ cause error }

func (e *databasePrewriteError) Error() string {
	return e.cause.Error()
}

func (e *databasePrewriteError) Unwrap() error {
	return e.cause
}

// The shared initializer reports this protocol only on a controlled exit
// before its first DDL call. Missing or interrupted results keep the target.
const databasePrewriteReceipt = "AIVISION_DATABASE_PROBE_PREWRITE_V1"

func (a *App) deferredPreflight() (result error) {
	if err := a.cleanupDeferredProbe(); err != nil {
		return err
	}
	defer func() {
		if cleanupErr := a.cleanupDeferredProbe(); cleanupErr != nil {
			// Without confirmed cleanup, do not allow a different target.
			result = fmt.Errorf("could not confirm database probe cleanup: %w", cleanupErr)
		}
	}()

	if err := a.Docker.EnsureNetwork(a.Ctx, a.DockerNetwork()); err != nil {
		return &databasePrewriteError{fmt.Errorf("could not prepare the Docker network for database initialization")}
	}
	if err := a.prepareDeploymentImage(a.Vars[obPreflightImageVar]); err != nil {
		return &databasePrewriteError{err}
	}
	env := map[string]string{}
	for _, key := range []string{"OB_HOST", "OB_HOST_PORT", "OB_TENANT", "OB_USER", "OB_TENANT_PASSWORD"} {
		env[key] = a.Vars[key]
	}
	probeVars := a.ComponentVars(Component{})
	probeVars["NAMESPACE"] = a.State.Namespace
	probeVars["DEFERRED_PROBE_NAME"] = a.deferredProbeName()
	probeVars["DEFERRED_INSTALLATION_ID"] = a.Deferred.ID
	command := obPreflightCommand(probeVars, 5, false)
	if command == "" {
		return &databasePrewriteError{fmt.Errorf("database probe requires an image and host")}
	}
	out, err := a.Log.CaptureShell(a.Ctx, command, RunOpts{Env: env, Quiet: true})
	if err == nil {
		return nil
	}
	var exit *exec.ExitError
	if a.Ctx.Err() == nil && errors.As(err, &exit) {
		// The final line is the initializer's phase receipt. Pair it with
		// its defined exit status so an interrupted probe is never released.
		receipt := out[strings.LastIndexByte(out, '\n')+1:]
		switch {
		case exit.ExitCode() == 42 && receipt == databasePrewriteReceipt:
			return &databasePrewriteError{fmt.Errorf("OceanBase connection or compatibility check failed before database writes; check the endpoint, credentials and tenant mode")}
		case exit.ExitCode() == 1 && receipt == "AIVISION_DATABASE_PROBE_WRITE_POSSIBLE_V1":
			return fmt.Errorf("OceanBase database creation failed after writes may have started; check database creation permissions and retry the same target")
		}
	}
	return fmt.Errorf("OceanBase database preflight outcome is unknown; check Docker and retry the same target")
}

// DestroyDeferred preserves the external datastore and removes only bootstrap
// containers owned by this installation before the ordinary teardown.
func (a *App) DestroyDeferred(opts DestroyOpts) error {
	unlock, err := state.AcquireDriverOwnershipLock(a.State.StateDir)
	if err != nil {
		return err
	}
	defer unlock()
	if err := a.checkDeploymentDriverMarkers(); err != nil {
		return err
	}

	if opts.Purge {
		if err := a.VerifyStatePurge(); err != nil {
			return err
		}
	}
	if err := a.cleanupDeferredProbe(); err != nil {
		return err
	}
	if err := a.checkDeferredContainers(); err != nil {
		return err
	}
	if err := a.removeBootstrapContainers(); err != nil {
		return err
	}
	return a.destroyLocked(opts)
}
