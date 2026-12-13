package runtime

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

const deferredIDLabel = "io.aivision.deferred-id"
const bootstrapLabel = "io.aivision.deferred-bootstrap"
const bootstrapWaitCommand = "touch /tmp/aiv-init-complete; trap 'exit 0' TERM INT; while :; do sleep 1 & wait $$!; done"

func (a *App) PrepareDeferredDatabase() error {
	if err := a.ValidateDeferredDeployment(); err != nil {
		return err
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
			if err := a.prepareDeferredImage(image); err != nil {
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

func (a *App) prepareDeferredImage(image string) error {
	if image == "" {
		return fmt.Errorf("deferred database setup requires a released image for each service")
	}
	if a.Vars["IMAGE_PULL"] == "always" || !a.Docker.ImageExists(a.Ctx, image) {
		if _, err := a.Docker.Run(a.Ctx, true, "pull", image); err != nil {
			return fmt.Errorf("could not pull deployment image %s", image)
		}
	}
	return nil
}

func (a *App) ConfigureDeferredDatabase(target *state.DatabaseTarget) error {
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
		if !previouslyPinned && errors.As(err, &rejected) {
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
	return a.StartDeferredServices()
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
	if err := a.Deploy(); err != nil {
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

type databasePrewriteError struct{}

func (*databasePrewriteError) Error() string {
	return "OceanBase connection failed before database writes; check the endpoint and credentials"
}

// These complete, sanitized terminal messages are emitted only by the shared
// database-init connection loop, before a cursor or DDL can run. Error numbers
// elsewhere (including DDL authentication failures) do not prove no writes.
var databaseConnectionFailure = regexp.MustCompile(`^database initialization failed: RuntimeError: (?:database did not become ready|database rejected configured credentials) \(SQL (?:[0-9]+|unknown)\)$`)

func (a *App) deferredPreflight() (result error) {
	if err := a.cleanupDeferredProbe(); err != nil {
		return err
	}
	defer func() { result = errors.Join(result, a.cleanupDeferredProbe()) }()

	if err := a.Docker.EnsureNetwork(a.Ctx, a.DockerNetwork()); err != nil {
		return fmt.Errorf("could not prepare the Docker network for database initialization")
	}
	if err := a.prepareDeferredImage(a.Vars[obPreflightImageVar]); err != nil {
		return err
	}
	env := map[string]string{}
	for _, key := range []string{"OB_HOST", "OB_HOST_PORT", "OB_TENANT", "OB_USER", "OB_TENANT_PASSWORD"} {
		env[key] = a.Vars[key]
	}
	probeVars := a.ComponentVars(Component{})
	probeVars["NAMESPACE"] = a.State.Namespace
	probeVars["DEFERRED_PROBE_NAME"] = a.deferredProbeName()
	probeVars["DEFERRED_INSTALLATION_ID"] = a.Deferred.ID
	out, err := a.Log.CaptureShell(a.Ctx, obPreflightCommand(probeVars, 5, false), RunOpts{Env: env, Quiet: true})
	if err == nil {
		return nil
	}
	var exit *exec.ExitError
	if a.Ctx.Err() == nil && errors.As(err, &exit) && exit.ExitCode() == 1 && databaseConnectionFailure.MatchString(out) {
		return &databasePrewriteError{}
	}
	return fmt.Errorf("OceanBase database probe or creation failed; check reachability and the account's database creation permissions")
}

// DestroyDeferred preserves the external datastore and removes only bootstrap
// containers owned by this installation before the ordinary teardown.
func (a *App) DestroyDeferred(opts DestroyOpts) error {
	if err := a.cleanupDeferredProbe(); err != nil {
		return err
	}
	if err := a.checkDeferredContainers(); err != nil {
		return err
	}
	if err := a.removeBootstrapContainers(); err != nil {
		return err
	}
	return a.Destroy(opts)
}
