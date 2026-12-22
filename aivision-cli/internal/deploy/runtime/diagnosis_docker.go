package runtime

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/diagnosis"
)

const (
	migrationLabel = "aivision.forge.diagnosis-migration"
	dataBackend    = "signoz-ob"
	databaseName   = "oceanbase"
)

var dockerID = regexp.MustCompile("^[0-9a-f]{64}$")

type migrationContainer struct {
	ID, Name, Image string
	Config          struct {
		Labels map[string]string
		Env    []string
	}
	State           containerLifecycleState
	Mounts          []struct{ Name, Destination, Source, Type string }
	NetworkSettings struct{ Networks map[string]json.RawMessage }
	HostConfig      struct{ RestartPolicy struct{ Name string } }
}

func (c migrationContainer) matchesDatabase(dsn string) bool {
	return dsn != "" && slices.Contains(c.Config.Env, "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN="+dsn)
}

// Old window-check signatures and deletion fencing must survive cutover.
// Compare the actual installed values rather than just the saved CLI flags.
func (c migrationContainer) validateContinuity(role string, target map[string]string) error {
	previous := make(map[string]string)
	for _, item := range c.Config.Env {
		key, value, _ := strings.Cut(item, "=")
		previous[key] = value
	}
	if role == "be" || role == "agentlens" {
		if previous["AGENTLENS_TOKEN"] == "" || previous["AGENTLENS_TOKEN"] != target["AGENTLENS_TOKEN"] {
			return fmt.Errorf("reuse the installed AGENTLENS_TOKEN for %s", role)
		}
	}
	if previous["AIVISION_TRACE_DELETION_EPOCH"] != target["AIVISION_TRACE_DELETION_EPOCH"] {
		return fmt.Errorf("preserve the installed AIVISION_TRACE_DELETION_EPOCH for %s", role)
	}
	return nil
}

func (a *App) inspectMigrationContainer(name string) (migrationContainer, error) {
	// Keep credentials in inspect output off both diagnostics streams.
	data, err := exec.CommandContext(a.Ctx, a.Docker.Bin, "container", "inspect", name).Output()
	var list []migrationContainer
	if err != nil || json.Unmarshal(data, &list) != nil || len(list) != 1 || !dockerID.MatchString(list[0].ID) {
		return migrationContainer{}, fmt.Errorf("could not inspect managed container %q", name)
	}
	return list[0], nil
}

func (a *App) runStorageTool(image, action, id, plan string) (diagnosis.Report, error) {
	for attempt := 0; ; attempt++ {
		report, err := a.runStorageToolWithReport(image, action, id, plan, "")
		if err == nil || report.State != "inconsistent" || (action != "apply" && action != "resume" && action != "rollback") {
			return report, err
		}
		// Only act on known refusals before the provider mutates anything.
		// Never relay raw provider or database diagnostics to the operator.
		switch report.Code {
		case "lock_unavailable":
			return report, errors.New("could not acquire the database migration lock; check for another migration and verify advisory locking before recovery")
		case "lock_unowned":
			if attempt != 0 || a.Vars["OB_BACKEND"] != "seekdb" {
				return report, errors.New("the database did not grant the migration lock despite reporting no owner; keep writers paused and check database locking before recovery")
			}
		default:
			return report, err
		}
		// After a cold restart seekdb can retain a released lock name.
		// Polling GET_LOCK renews its 60s allocation. Wait quietly, then
		// retry once with the same image, run ID and approved plan.
		a.Log.Warn("seekdb reports an unowned migration lock. Waiting 75 seconds before one retry. Keep writers paused.")
		select {
		case <-a.Ctx.Done():
			return diagnosis.Report{}, a.Ctx.Err()
		case <-time.After(75 * time.Second):
		}
	}
}

// A dry run can explicitly export a private, scoped manifest. Never mount the
// user's entire directory, overwrite a prior report or redirect Docker stderr
// into the report. A remote daemon must support this host path or fail closed.
func (a *App) scanStorage(image, report string) (diagnosis.Report, error) {
	if report == "" {
		return a.runStorageTool(image, "scan", "", "")
	}
	path, err := filepath.Abs(report)
	if err != nil || strings.ContainsAny(path, ",\r\n") {
		return diagnosis.Report{}, errors.New("invalid local report path")
	}
	if _, err = os.Lstat(path); !os.IsNotExist(err) {
		return diagnosis.Report{}, errors.New("choose a new private report file")
	}
	dir, err := os.MkdirTemp(filepath.Dir(path), ".diagnosis-report-*")
	if err != nil {
		return diagnosis.Report{}, err
	}
	defer os.RemoveAll(dir)
	scan, err := a.runStorageToolWithReport(image, "scan", "", "", dir)
	if err != nil || (scan.State != "legacy" && scan.State != "ready") {
		return scan, err
	}
	src := filepath.Join(dir, "manifest.jsonl")
	info, err := os.Lstat(src)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0600 {
		return scan, errors.New("provider did not produce a private diagnosis manifest")
	}
	if err = os.Link(src, path); err != nil {
		return scan, err
	}
	a.Log.Info("saved private migration manifest to %s", path)
	return scan, nil
}

func (a *App) runStorageToolWithReport(image, action, id, plan, reportDir string) (diagnosis.Report, error) {
	args := []string{"run", "--rm", "--pull=never", "--network", a.DockerNetwork(), "-e", "OCEANBASE_DSN"}
	if reportDir != "" {
		args = append(args, "--user", fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()), "--mount", "type=bind,source="+reportDir+",target=/report")
	}
	args = append(args, "--entrypoint", "/app/signoz", image, "migrate", "diagnosis-storage", "--action", action)
	if reportDir != "" {
		args = append(args, "--report", "/report/manifest.jsonl")
	}
	if action == "scan" || action == "apply" || action == "resume" || action == "rollback" {
		args = append(args, "--managed")
	}
	if id != "" {
		args = append(args, "--run-id", id)
	}
	if plan != "" {
		args = append(args, "--plan", plan)
	}
	cmd := exec.CommandContext(a.Ctx, a.Docker.Bin, args...)
	cmd.Env = append(os.Environ(), "OCEANBASE_DSN="+a.Vars["OCEANBASE_DSN"])
	out, err := cmd.Output()
	parse := diagnosis.Parse
	if action == "scan" || (action == "rollback" && err != nil) {
		parse = diagnosis.ParseScan
	}
	report, parseErr := parse(out)
	if err != nil || parseErr != nil {
		return report, fmt.Errorf("offline data-backend %s failed; verify staged image, database connectivity and migration state", action)
	}
	return report, nil
}

func (a *App) validateRun(r *migrationRun, opts DiagnosisMigrationOptions) error {
	if a.Vars["OB_HOST"] != a.Vars["OB_CONTAINER"] || a.Vars["OB_HOST_PORT"] != "2881" ||
		a.Vars["OCEANBASE_DSN"] != a.Vars["OB_USER"]+":"+a.Vars["OB_TENANT_PASSWORD"]+"@tcp("+a.Vars["OB_CONTAINER"]+":2881)/signoz?charset=utf8mb4" {
		return errors.New("migration requires the original managed database and default signoz schema")
	}
	if len(a.BP.OrderedComponents()) != len(appNames)+1 {
		return errors.New("custom deployment topology requires offline migration")
	}
	var liveStaged bool
	for _, role := range append([]string{databaseName}, appNames...) {
		c := a.BP.Component(role)
		if c == nil || c.Kind != "container" || a.ContainerName(*c) != r.Previous.Containers[role] {
			return fmt.Errorf("reuse the original managed %s container", role)
		}
		name := a.ContainerName(*c)
		selector := name
		if r.ID != "" {
			selector = r.Containers[role]
		}
		original, err := a.inspectMigrationContainer(selector)
		if err != nil {
			return err
		}
		if err := original.validateContinuity(role, a.ResolveEnv(*c, a.ComponentVars(*c))); err != nil {
			return err
		}
		labels := original.Config.Labels
		if labels["aivision.forge.namespace"] != a.State.Namespace || labels["aivision.forge.component"] != role ||
			labels["com.docker.compose.project"] != "" || (original.HostConfig.RestartPolicy.Name != "" && original.HostConfig.RestartPolicy.Name != "no") ||
			(r.ID != "" && original.ID != selector) {
			return fmt.Errorf("container %s ownership, restart policy or identity changed", name)
		}
		if original.Name != "/"+name && (role == databaseName || r.ID == "" || original.Name != "/"+r.parked(role)) {
			return fmt.Errorf("unexpected deployment container for %s", role)
		}
		if r.ID != "" && original.Name == "/"+r.parked(role) {
			if !databaseStoppedCleanly(original.State) {
				return fmt.Errorf("retained %s is not safely stopped", role)
			}
			staged, err := a.stagedContainer(r, role)
			if err != nil {
				return err
			}
			liveStaged = liveStaged || staged.State.Running
		}
		if r.ID == "" && (!original.State.Running || original.State.Restarting || original.State.Dead || original.NetworkSettings.Networks[a.DockerNetwork()] == nil) {
			return fmt.Errorf("restore original healthy deployment before migrating %s", name)
		}
		if role == dataBackend {
			if !original.matchesDatabase(a.Vars["OCEANBASE_DSN"]) {
				return errors.New("installed database differs from target")
			}
			found := false
			for _, m := range original.Mounts {
				if m.Type == "bind" && m.Destination == "/var/lib/signoz" && m.Source == a.Vars["SIGNOZ_METASTORE_DIR"] {
					found = true
				}
			}
			if !found {
				return errors.New("data-backend metastore mount changed")
			}
		}
		if role == databaseName {
			if a.Vars["OB_BACKEND"] == "oceanbase" && labels[oceanbaseLifecycleLabel] != "ce-v1" {
				return errors.New("upgrade the database lifecycle helper before diagnosis migration")
			}
			for _, v := range c.Volumes {
				vol, target, _ := strings.Cut(expand(v, a.ComponentVars(*c)), ":")
				found := false
				for _, m := range original.Mounts {
					if m.Type == "volume" && m.Name == vol && m.Destination == target {
						found = true
					}
				}
				if !found {
					return errors.New("database volume changed")
				}
			}
		}
		ref := expand(c.Image, a.ComponentVars(*c))
		// Only the initial interactive upgrade may fetch application images.
		// Recovery and the maintenance window use the exact pinned image IDs.
		if opts.guided && role != databaseName {
			if err := a.prepareDeploymentImage(ref); err != nil {
				return fmt.Errorf("could not stage %s; verify the selected release and registry access", role)
			}
		}
		image, err := a.Docker.Run(a.Ctx, true, "image", "inspect", "--format", "{{.Id}}", ref)
		if err != nil || !dockerID.MatchString(strings.TrimPrefix(image, "sha256:")) {
			return fmt.Errorf("stage the selected %s image locally before migration", role)
		}
		// The old gateway and workers ignore split discovery and maintenance
		// mode. Generic HTTP readiness cannot distinguish such an image.
		if role == "agentlens" || role == "be" || role == "antcollector-gw" {
			cap, err := a.Docker.Run(a.Ctx, true, "image", "inspect", "--format", `{{index .Config.Labels "io.aivision.diagnosis-storage"}}`, image)
			if err != nil || cap != "split-v1" {
				return fmt.Errorf("stage a matching %s image with split storage and maintenance support", role)
			}
		}
		if r.ID == "" {
			r.Containers[role] = original.ID
			r.Images[role] = image
		}
		if image != r.Images[role] || (role == databaseName && image != original.Image) {
			return fmt.Errorf("image identity changed for %s; keep the current database image and restore staged service images", role)
		}
	}
	// Opening can already serve traffic, and Reverting is recorded before
	// the first stop. Once the staged services are gone, recovery must also
	// work with a fenced provider or partially restored original containers.
	if opts.Rollback && (liveStaged || (r.Phase == complete && !r.Reverting)) {
		scan, err := a.runStorageTool(r.Images[dataBackend], "scan", "", "")
		if err != nil || !r.matchesReady(scan) {
			return errors.New("rollback preflight failed; verify the matching installation")
		}
		return rollbackBlockers("rollback preflight", scan)
	}
	return nil
}

func (r *migrationRun) parked(role string) string { return "aiv-retained-" + r.ID + "-" + role }

func (a *App) parkConsumers(r *migrationRun) error {
	if err := a.validateRun(r, DiagnosisMigrationOptions{}); err != nil {
		return err
	}
	for _, role := range slices.Backward(appNames) {
		id := r.Containers[role]
		old, err := a.inspectMigrationContainer(id)
		if err != nil {
			return err
		}
		if old.Name == "/"+r.parked(role) {
			continue
		}
		if err = a.stopProductContainer(*a.BP.Component(role), true); err != nil {
			return err
		}
		if _, err = a.Docker.Run(a.Ctx, true, "rename", id, r.parked(role)); err != nil {
			return fmt.Errorf("cannot retain the old %s container", role)
		}
	}
	return a.verifyParked(r)
}

func (a *App) verifyParked(r *migrationRun) error {
	for _, role := range appNames {
		old, err := a.inspectMigrationContainer(r.Containers[role])
		if err != nil || old.Name != "/"+r.parked(role) || !databaseStoppedCleanly(old.State) {
			return fmt.Errorf("retained %s is not safely stopped", role)
		}
	}
	return nil
}

func (a *App) startDatabase(r *migrationRun) error {
	id := r.Containers[databaseName]
	st, err := a.inspectLifecycleState(a.Ctx, a.Vars["OB_CONTAINER"])
	if err != nil || st.ID != id {
		return errors.New("managed database identity changed")
	}
	if !st.Running {
		if !databaseStoppedCleanly(st) {
			return errors.New("unclean database shutdown; verify recovery before retrying")
		}
		if _, err := a.Docker.Run(a.Ctx, true, "start", id); err != nil {
			return errors.New("could not restart database")
		}
	}
	c := *a.BP.Component(databaseName)
	return a.Log.WaitHealthy(a.Ctx, databaseName, a.componentHealth(c, a.ComponentVars(c)))
}

// Only replace this migration's own containers. Check the complete set
// before confirming recovery, then check again immediately before stopping
// each one. Older containers parked under their original names can occur
// when resuming a partially completed rollback.
func (a *App) stagedContainer(r *migrationRun, role string) (migrationContainer, error) {
	name := a.ContainerName(*a.BP.Component(role))
	exists, err := a.checkPhysicalOwner("container", name)
	if err != nil || !exists {
		return migrationContainer{}, err
	}
	c, err := a.inspectMigrationContainer(name)
	if err != nil || c.ID == r.Containers[role] {
		return migrationContainer{}, err
	}
	if !c.stagedBy(a.State.Namespace, role, r.ID, r.Images[role]) {
		return migrationContainer{}, fmt.Errorf("%s was replaced outside this migration; refusing to stop it", role)
	}
	return c, nil
}

func (c migrationContainer) stagedBy(namespace, role, id, image string) bool {
	return c.Config.Labels[migrationLabel] == id && c.Image == image &&
		c.Config.Labels["aivision.forge.namespace"] == namespace && c.Config.Labels["aivision.forge.component"] == role
}

func (a *App) removeStaged(r *migrationRun) error {
	for _, role := range slices.Backward(appNames) {
		staged, err := a.stagedContainer(r, role)
		if err != nil {
			return err
		}
		if staged.ID == "" {
			continue
		}
		if err = a.stopProductContainer(*a.BP.Component(role), false); err != nil {
			return err
		}
		if _, err = a.Docker.Run(a.Ctx, true, "rm", staged.ID); err != nil {
			return fmt.Errorf("cannot remove staged %s", role)
		}
	}
	return nil
}

func (a *App) activateMigration(r *migrationRun) error {
	staged := *a
	staged.migrationID = r.ID
	staged.Vars = maps.Clone(a.Vars)
	staged.Vars["IMAGE_PULL"] = "missing"
	staged.Vars["OB_IMAGE"] = r.Images[databaseName]
	meta := r.Previous
	meta.Discovered = maps.Clone(meta.Discovered)
	if meta.Discovered == nil {
		meta.Discovered = map[string]string{}
	}
	meta.DiagnosisInstallation = r.Installation
	meta.Blueprint = a.Vars["BLUEPRINT_PATH"]
	for k, v := range meta.Discovered {
		staged.Vars[k] = v
	}
	launch := func(role string, smoke bool) error {
		c := *a.BP.Component(role)
		c.Image = r.Images[role]
		// All images were staged before admission. No downloads or database
		// replacement are permitted during recovery.
		c.PreStart = nil
		if smoke {
			c.Ports = nil
			c.PostStart = nil
			c.Discover = nil
		}
		if smoke && (role == "agentlens" || role == "be") {
			c.Env = maps.Clone(c.Env)
			c.Env["AIVISION_DIAGNOSIS_MAINTENANCE"] = "true"
		}
		old, err := a.inspectMigrationContainer(r.Containers[role])
		if err != nil {
			return err
		}
		if err = old.validateContinuity(role, staged.ResolveEnv(c, staged.ComponentVars(c))); err != nil {
			return err
		}
		if err := staged.deployComponent(c, meta.Discovered); err != nil {
			return fmt.Errorf("%s readiness failed; inspect private logs", role)
		}
		if role == dataBackend {
			if _, err := staged.checkStartedProvider(c, r.Installation); err != nil {
				return err
			}
		}
		return nil
	}
	for _, role := range appNames[:len(appNames)-1] {
		if err := launch(role, true); err != nil {
			return err
		}
	}
	verified, err := a.runStorageTool(r.Images[dataBackend], "verify", r.ID, "")
	if err != nil || !r.matchesReady(verified) {
		return errors.New("staged storage verification failed")
	}
	if err = a.checkpoint(r, opening); err != nil {
		return err
	}
	if err := a.removeStaged(r); err != nil {
		return err
	}
	for _, role := range appNames {
		if err = launch(role, false); err != nil {
			return errors.Join(err, a.removeStaged(r))
		}
	}
	meta.DeployedAt = time.Now().Format(time.RFC3339)
	if err = a.State.SaveVars(a.Overrides); err == nil {
		err = a.State.SaveMeta(meta)
	}
	if err == nil {
		err = a.checkpoint(r, complete)
	}
	if err != nil {
		return errors.Join(err, a.removeStaged(r))
	}
	return nil
}

func (a *App) revertMigration(r *migrationRun) error {
	if err := a.removeStaged(r); err != nil {
		return err
	}
	if err := a.startDatabase(r); err != nil {
		return err
	}
	if slices.Contains([]string{accepted, frozen, backedUp}, r.Phase) {
		// Maintenance may have seen a legitimate late arrival before apply.
		// Match the source identity and layout, not the stale row count.
		state, err := a.runStorageTool(r.Images[dataBackend], "probe", "", "")
		if err != nil || state.State != "legacy" || state.InstallationID != r.Installation || (state.Stage != "" && state.Stage != "reverted") {
			return errors.New("cannot restore writers against a different or partially upgraded database")
		}
	} else {
		if !r.Reconciled {
			if err := a.verifyParked(r); err != nil {
				return err
			}
			if err := a.verifySnapshot(r); err != nil {
				return err
			}
		}
		image := r.Images[dataBackend]
		current, err := a.runStorageTool(image, "probe", "", "")
		if err != nil {
			return err
		}
		if current.State == "legacy" && current.RunID != r.ID && r.Phase == applying {
			// Failure between checkpointing intent and reserving the database.
			frozen, err := a.runStorageTool(image, "scan", "", "")
			if err != nil || !r.matchesInventory(frozen) {
				return errors.New("legacy database no longer matches the approved inventory")
			}
		} else {
			if current.RunID != r.ID || current.Plan != r.Plan || current.InstallationID == "" ||
				(r.Installation != "" && current.InstallationID != r.Installation) {
				return errors.New("rollback target differs from the recorded migration")
			}
			if current.State != "legacy" && !r.Reconciled {
				current, err = a.runStorageTool(image, "rollback", r.ID, "")
				// Writers may have changed the evidence since the live scan.
				// Only relay counts from this installation's locked check.
				if err != nil && current.Blocked > 0 && r.matchesReady(current) {
					return rollbackBlockers("locked rollback check", current)
				}
			}
			if err != nil {
				return err
			}
			if !r.matchesReverted(current) {
				return errors.New("could not reconcile the rollback; keep services paused and repair the data backend")
			}
		}
	}
	if !r.Reconciled {
		r.Reconciled = true
		if err := a.checkpoint(r, r.Phase); err != nil {
			return err
		}
	}
	// Restart exactly the retained containers, preserving deployment-specific
	// mounts, old images and settings. The migration never rolls back using a
	// cold snapshot after new writes.
	for _, role := range appNames {
		id := r.Containers[role]
		old, err := a.inspectMigrationContainer(id)
		if err != nil {
			return err
		}
		c := *a.BP.Component(role)
		if old.Name != "/"+a.ContainerName(c) {
			if _, err = a.Docker.Run(a.Ctx, true, "rename", id, a.ContainerName(c)); err != nil {
				return fmt.Errorf("restore %s name", role)
			}
		}
		if !old.State.Running {
			if _, err = a.Docker.Run(a.Ctx, true, "start", id); err != nil {
				return fmt.Errorf("restore %s", role)
			}
		}
		if err = a.Log.WaitHealthy(a.Ctx, role, a.componentHealth(c, a.ComponentVars(c))); err != nil {
			return fmt.Errorf("restored %s is not ready", role)
		}
	}
	if err := a.State.SaveMeta(r.Previous); err != nil {
		return err
	}
	if err := a.State.SaveVars(r.PreviousVars); err != nil {
		return err
	}
	return a.checkpoint(r, restored)
}

// Explicitly purging a migrated deployment also retires its cold application
// containers. Never touch a matching name from an unrelated deployment.
func (a *App) retainedToPurge() ([]string, error) {
	r, err := a.readMigration()
	if err != nil || r == nil || r.Phase != complete || r.pending() {
		return nil, err
	}
	var ids []string
	for _, role := range appNames {
		name := r.parked(role)
		exists, err := a.checkPhysicalOwner("container", name)
		if err != nil {
			return nil, err
		}
		if !exists {
			continue
		}
		c, err := a.inspectMigrationContainer(name)
		if err != nil || c.ID != r.Containers[role] || c.Name != "/"+name ||
			c.Config.Labels["aivision.forge.namespace"] != a.State.Namespace ||
			c.Config.Labels["aivision.forge.component"] != role || !databaseStoppedCleanly(c.State) {
			return nil, fmt.Errorf("cannot verify retained %s for purge", role)
		}
		ids = append(ids, c.ID)
	}
	return ids, nil
}
