//go:build !windows

package cli

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	goruntime "runtime"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/compose"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/runner"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

// The oldest release whose deployments `aiv upgrade` accepts.
const minimumUpgradeSource = "0.7.1"

const manualUpgradeGuide = "docs/version-info.md#upgrade-an-existing-installation"

const upgradeUsage = `Usage: aiv upgrade --from-dir DIR [flags]

Upgrade one Docker deployment created by aiv with managed OceanBase CE, from
v0.7.1 or later, on Linux amd64. DIR holds the original files of one release:
SHA256SUMS, release-manifest.json, release-images.vars.yaml and the CLI archive.
Its CLI must support aiv upgrade. Load the five service images before upgrading.
Retry an interrupted upgrade by running the same command again.

  --from-dir DIR    complete release bundle (required)
  --namespace NAME  deployment to upgrade (default: the only one in the workdir)
  --workdir DIR     its state and logs root (default ~/.aivision/forge)
  --dry-run         check everything and print the plan without changing anything
  --yes             confirm the backup and exclusive maintenance access
  --cli-path PATH   permanent aiv to replace (default: aiv on PATH)
  --no-cli-replace  leave the permanent aiv as it is
`

type upgradeOptions struct {
	fromDir, namespace, workdir, cliPath string
	dryRun, yes, keepCLI                 bool
}

func cmdUpgrade(args []string) error {
	fs := flag.NewFlagSet("upgrade", flag.ContinueOnError)
	fs.Usage = func() { fmt.Fprint(fs.Output(), upgradeUsage) }
	var o upgradeOptions
	fs.StringVar(&o.fromDir, "from-dir", "", "")
	fs.StringVar(&o.namespace, "namespace", "", "")
	fs.StringVar(&o.workdir, "workdir", "", "")
	fs.StringVar(&o.cliPath, "cli-path", "", "")
	fs.BoolVar(&o.dryRun, "dry-run", false, "")
	fs.BoolVar(&o.yes, "yes", false, "")
	fs.BoolVar(&o.keepCLI, "no-cli-replace", false, "")
	capabilities := fs.Bool("capabilities", false, "") // read by another aiv before a handoff
	apply := fs.Bool("apply", false, "")               // set by another aiv after a handoff
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() != 0 {
		return errUnexpectedDeployArgs
	}
	if *capabilities {
		return json.NewEncoder(os.Stdout).Encode(upgradeCapabilities{Protocol: upgradeProtocol})
	}
	if o.fromDir == "" {
		return errors.New("pass the release bundle with --from-dir; see aiv upgrade --help")
	}
	if o.keepCLI && o.cliPath != "" {
		return errors.New("use either --cli-path or --no-cli-replace")
	}
	if goruntime.GOOS != "linux" || goruntime.GOARCH != "amd64" {
		return fmt.Errorf("aiv upgrade supports Linux amd64 hosts, not %s/%s; see %s", goruntime.GOOS, goruntime.GOARCH, manualUpgradeGuide)
	}
	stage, err := os.MkdirTemp("", "aiv-upgrade-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	kit, err := openUpgradeKit(o.fromDir, stage)
	if err != nil {
		return err
	}
	running, err := kit.isRunning()
	if err != nil {
		return err
	}
	if !running {
		if *apply {
			return errors.New("--apply is reserved for the CLI of the release bundle")
		}
		if err := kit.verifyCLI(context.Background()); err != nil {
			return err
		}
		return kit.handOff(args)
	}
	if Version != kit.manifest.Version {
		return fmt.Errorf("the bundled CLI reports %s, but its manifest is for %s", Version, kit.manifest.Version)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return o.execute(ctx, kit)
}

// execute upgrades one deployment to the verified bundle.
func (o upgradeOptions) execute(ctx context.Context, kit *upgradeKit) error {
	deployment, err := findUpgradeDeployment(o.workdir, o.namespace)
	if err != nil {
		return err
	}
	if !o.dryRun { // lock files are writes, so a dry run is advisory
		releaseDeployment, err := deployment.AcquireDeploymentLock()
		if err != nil {
			return err
		}
		defer releaseDeployment()
		releaseDriver, err := state.AcquireDriverOwnershipLock(deployment.StateDir)
		if err != nil {
			return err
		}
		defer releaseDriver()
	}
	return (&upgrade{upgradeOptions: o, ctx: ctx, state: deployment, kit: kit}).run()
}

// findUpgradeDeployment never guesses between several deployments.
func findUpgradeDeployment(workdir, namespace string) (*state.State, error) {
	if workdir == "" {
		bp, err := blueprint.Parse([]byte(defaultBlueprintYAML))
		if err != nil {
			return nil, err
		}
		workdir = bp.Config.Workdir
	}
	if namespace == "" {
		entries, err := os.ReadDir(blueprint.CleanPath(workdir, nil))
		if err != nil {
			return nil, fmt.Errorf("find the deployment: %w; pass its --workdir and --namespace", err)
		}
		var found []string
		for _, entry := range entries {
			if !entry.IsDir() || blueprint.ValidateNamespace(entry.Name()) != nil {
				continue
			}
			if owner, err := compose.Ownership(state.NewState(workdir, entry.Name()).StateDir); err != nil || owner != "" {
				found = append(found, entry.Name())
			}
		}
		if len(found) != 1 {
			return nil, fmt.Errorf("found %d deployments in %s; pass --namespace and --workdir", len(found), blueprint.CleanPath(workdir, nil))
		}
		namespace = found[0]
	}
	if err := blueprint.ValidateNamespace(namespace); err != nil {
		return nil, err
	}
	s := state.NewState(workdir, namespace)
	owner, err := compose.Ownership(s.StateDir)
	if err != nil {
		return nil, err
	}
	deferred, err := s.LoadDeferred()
	if err != nil {
		return nil, err
	}
	if owner != compose.LegacyOwner || deferred != nil {
		return nil, fmt.Errorf("%s is not a deployment that aiv upgrade supports: it needs the default Docker target with managed OceanBase CE. For Compose, Kubernetes and external databases see %s", s.Root, manualUpgradeGuide)
	}
	return s, nil
}

type upgrade struct {
	upgradeOptions
	ctx   context.Context
	state *state.State
	kit   *upgradeKit

	// Set while planning.
	from       string            // installed version
	saved      map[string]string // settings on disk, nil if a write was cut short
	discovered map[string]string // values such as ORG_ID that casts keep
}

func (u *upgrade) keptBundle() string { return filepath.Join(u.state.UpgradeDir(), "kit") }

// app builds the built-in stack from saved settings only. A blueprint in the
// current directory and AIV_VAR_* must not steer an existing deployment.
func (u *upgrade) app(overrides map[string]string) (*runtime.App, error) {
	bp, err := blueprint.Parse([]byte(defaultBlueprintYAML))
	if err != nil {
		return nil, err
	}
	bp.Metadata.Namespace, bp.Config.Workdir = u.state.Namespace, u.state.Workdir
	bp.Config.Vars = components.NormalizeVars(bp.Config.Vars)
	maps.Copy(bp.Config.Vars, overrides)
	components.AddRoleReferences(bp.Config.Vars)
	if err := bp.Validate(); err != nil {
		return nil, err
	}
	app, err := runtime.NewApp(bp, runner.NewLogger(false), false, false)
	if err != nil {
		return nil, err
	}
	if app.Vars["OB_BACKEND"] != "oceanbase" || !app.OBManaged() {
		return nil, fmt.Errorf("aiv upgrade supports only managed OceanBase CE; for other databases see %s", manualUpgradeGuide)
	}
	app.Ctx, app.Overrides = u.ctx, overrides
	app.Vars["BLUEPRINT_PATH"] = "(built-in)"
	app.Vars["ORG_ID"] = ""
	maps.Copy(app.Vars, u.discovered)
	return app, nil
}

func (u *upgrade) target(settings map[string]string, databaseImage string) (*runtime.App, error) {
	desired := maps.Clone(settings)
	maps.Copy(desired, u.kit.overlay)
	desired["OB_IMAGE"] = databaseImage
	return u.app(desired)
}

func (u *upgrade) run() error {
	for _, variable := range os.Environ() {
		if strings.HasPrefix(variable, envVarPrefix) {
			fmt.Printf("Ignoring %s* environment variables; an upgrade uses the saved settings.\n", envVarPrefix)
			break
		}
	}
	meta, err := u.state.LoadMeta()
	if err == nil {
		if meta.Namespace != u.state.Namespace || meta.Blueprint != "(built-in)" {
			return fmt.Errorf("the deployment does not use the built-in blueprint; follow %s", manualUpgradeGuide)
		}
		u.discovered = meta.Discovered
	}
	record, recordErr := u.state.LoadUpgrade()
	if recordErr != nil {
		return recordErr
	}
	saved, varsErr := u.state.LoadVars()
	if varsErr == nil {
		u.saved = components.NormalizeVars(saved)
	}
	if record.Incomplete() {
		return u.resume(record)
	}
	if err := errors.Join(err, varsErr); err != nil {
		return fmt.Errorf("read the saved deployment: %w", err)
	}
	return u.start()
}

// installedRelease identifies the deployment from its saved release record and
// requires the saved image pins to be that release's images.
func (u *upgrade) installedRelease() (upgradeManifest, error) {
	data, err := base64.StdEncoding.DecodeString(u.saved[releaseManifestVar])
	if err != nil || len(data) == 0 {
		return upgradeManifest{}, fmt.Errorf("the deployment has no release record, so its version is unknown; follow %s", manualUpgradeGuide)
	}
	installed, err := parseUpgradeManifest(data)
	if err != nil {
		return installed, fmt.Errorf("read the installed release: %w", err)
	}
	for key, component := range components.ServiceImageComponents() {
		if u.saved[key] == "" || u.saved[key] != installed.Images[component.DockerName] {
			return installed, fmt.Errorf("the saved %s image is not part of installed release %s; follow %s", component.ID, installed.Version, manualUpgradeGuide)
		}
	}
	return installed, nil
}

func (u *upgrade) start() error {
	installed, err := u.installedRelease()
	if err != nil {
		return err
	}
	u.from = installed.Version
	source, err := parseReleaseVersion(installed.Version)
	if err != nil {
		return err
	}
	oldest, _ := parseReleaseVersion(minimumUpgradeSource)
	if source.compare(oldest) < 0 {
		return fmt.Errorf("aiv upgrade supports deployments from %s; this one is %s. Follow %s", minimumUpgradeSource, installed.Version, manualUpgradeGuide)
	}
	target, err := parseReleaseVersion(u.kit.manifest.Version)
	if err != nil {
		return err
	}
	if target.compare(source) < 0 {
		return fmt.Errorf("the deployment runs %s, which is newer than %s. Database migrations cannot be undone in place; restore a backup to return to an older release", installed.Version, u.kit.manifest.Version)
	}

	current, err := u.app(u.saved)
	if err != nil {
		return err
	}
	databaseImage, err := runningDatabaseImage(u.ctx, current)
	if err != nil {
		return err
	}
	pinned := maps.Clone(u.saved)
	pinned["OB_IMAGE"] = databaseImage
	if current, err = u.app(pinned); err != nil {
		return err
	}
	before, err := inspectServices(u.ctx, current, target != source)
	if err != nil {
		return err
	}
	if err := before.err(); err != nil {
		return fmt.Errorf("%w\nRestore the running deployment or its saved settings first. Nothing was changed", err)
	}

	if target == source {
		if u.saved[releaseManifestVar] != u.kit.overlay[releaseManifestVar] {
			return fmt.Errorf("the deployment runs another build of %s", installed.Version)
		}
		if err := verifyVersionEndpoint(u.ctx, u.versionBase(current), u.kit.manifest); err != nil {
			return err
		}
		return u.finish(nil)
	}

	next, err := u.target(u.saved, databaseImage)
	if err != nil {
		return err
	}
	if err := requireLocalImages(u.ctx, next); err != nil {
		return fmt.Errorf("%w\nNothing was changed", err)
	}
	if err := u.checkCLI(); err != nil {
		return err
	}
	u.printPlan(next, before.services)
	if proceed, err := u.confirm(); err != nil || !proceed {
		return err
	}
	original, err := u.state.SaveUpgradeOriginal(u.saved)
	if err != nil {
		return err
	}
	if err := u.kit.preserve(u.keptBundle()); err != nil {
		return fmt.Errorf("keep the release bundle for a retry: %w", err)
	}
	record := &state.UpgradeRecord{
		Schema: 1, Stage: state.UpgradeApplying, Namespace: u.state.Namespace,
		SourceVersion: installed.Version, TargetVersion: u.kit.manifest.Version,
		ManifestSHA256: u.kit.manifestSHA256, CLISHA256: u.kit.cliSHA256, OriginalVarsSHA256: original,
		DatabaseImage: databaseImage, Before: before.services,
		StartedAt: time.Now().UTC().Format(time.RFC3339),
	}
	if err := u.state.SaveUpgrade(record); err != nil {
		return err
	}
	return u.apply(next, record)
}

// resume continues the recorded upgrade. It replaces services only when they
// do not already run the target.
func (u *upgrade) resume(record *state.UpgradeRecord) error {
	if record.ManifestSHA256 != u.kit.manifestSHA256 || record.CLISHA256 != u.kit.cliSHA256 {
		return fmt.Errorf("an upgrade from %s to %s is incomplete. Finish it with the bundle kept in %s, or restore a backup, before choosing another release",
			record.SourceVersion, record.TargetVersion, u.keptBundle())
	}
	u.from = record.SourceVersion
	original, err := u.state.LoadUpgradeOriginal(record)
	if err != nil {
		return err
	}
	next, err := u.target(original, record.DatabaseImage)
	if err != nil {
		return err
	}
	persisted := maps.Equal(u.saved, next.Overrides)
	if u.saved != nil && !persisted && !maps.Equal(u.saved, original) {
		return errors.New("the saved settings changed after the upgrade was interrupted; restore them before retrying")
	}
	if err := requireLocalImages(u.ctx, next); err != nil {
		return err
	}
	report, liveErr := u.verifyServices(next)
	if u.ctx.Err() != nil {
		return u.ctx.Err()
	}
	if liveErr == nil {
		if u.dryRun {
			fmt.Printf("Instance %s runs verified %s services.\n", u.state.Namespace, u.kit.manifest.Version)
			if !persisted {
				fmt.Println("Pending: save the deployment settings.")
			}
			return u.finish(record)
		}
		if !persisted || record.Stage != state.UpgradeCLIReplace {
			if err := next.SaveDeployment(u.discovered); err != nil {
				return u.interrupted(record, err)
			}
			if err := u.commitServices(next, record, report); err != nil {
				return u.interrupted(record, err)
			}
		}
		fmt.Println("Services already run the target release; they are not restarted.")
		return u.finish(record)
	}
	if record.Stage == state.UpgradeCLIReplace {
		return fmt.Errorf("the services were verified on %s but do not pass the same checks now, so the CLI was not replaced.\n%w", record.TargetVersion, liveErr)
	}
	if err := u.retainedStorage(next); err != nil {
		return err
	}
	if err := u.checkCLI(); err != nil {
		return err
	}
	fmt.Printf("Resuming the upgrade interrupted at stage %s.\n", record.Stage)
	u.printPlan(next, record.Before)
	if proceed, err := u.confirm(); err != nil || !proceed {
		return err
	}
	return u.apply(next, record)
}

func (u *upgrade) apply(next *runtime.App, record *state.UpgradeRecord) error {
	record.Stage = state.UpgradeApplying
	if err := u.state.SaveUpgrade(record); err != nil {
		return u.interrupted(record, err)
	}
	if err := next.DeployUpgrade(); err != nil {
		return u.interrupted(record, err)
	}
	record.Stage = state.UpgradeVerifying
	if err := u.state.SaveUpgrade(record); err != nil {
		return u.interrupted(record, err)
	}
	report, err := u.verifyServices(next)
	if err == nil {
		err = u.commitServices(next, record, report)
	}
	if err != nil {
		return u.interrupted(record, err)
	}
	return u.finish(record)
}

// verifyServices checks the running target. Services may need a moment after a
// restart, so only readiness is retried.
func (u *upgrade) verifyServices(next *runtime.App) (*serviceReport, error) {
	deadline := time.Now().Add(2 * time.Minute)
	for {
		report, err := inspectServices(u.ctx, next, false)
		if err != nil {
			return nil, err
		}
		if len(report.drift) == 0 {
			if err = report.err(); err == nil {
				err = verifyVersionEndpoint(u.ctx, u.versionBase(next), u.kit.manifest)
			}
		}
		if len(report.drift) > 0 || err == nil || time.Now().After(deadline) {
			return report, errors.Join(err, driftOnly(report))
		}
		select {
		case <-u.ctx.Done():
			return nil, u.ctx.Err()
		case <-time.After(3 * time.Second):
		}
	}
}

func driftOnly(r *serviceReport) error {
	if len(r.drift) == 0 {
		return nil
	}
	return r.err()
}

// commitServices advances to the CLI only after reading the saved settings back.
func (u *upgrade) commitServices(next *runtime.App, record *state.UpgradeRecord, report *serviceReport) error {
	saved, err := u.state.LoadVars()
	if err != nil {
		return fmt.Errorf("read back the saved settings: %w", err)
	}
	if !maps.Equal(saved, next.Overrides) {
		return errors.New("the saved settings do not match the upgraded services")
	}
	if _, err := u.state.LoadMeta(); err != nil {
		return fmt.Errorf("read back the deployment metadata: %w", err)
	}
	record.Stage, record.After = state.UpgradeCLIReplace, report.services
	return u.state.SaveUpgrade(record)
}

// finish replaces the permanent CLI. record is nil when no upgrade is pending.
func (u *upgrade) finish(record *state.UpgradeRecord) error {
	version := u.kit.manifest.Version
	installed := u.keepCLI
	if !u.keepCLI {
		if err := u.checkCLI(); err != nil {
			return u.cliPending(record, err)
		}
		digest, err := fileSHA256(u.cliPath)
		if err != nil {
			return u.cliPending(record, err)
		}
		installed = digest == u.kit.cliSHA256
	}
	switch {
	case u.dryRun && !installed:
		fmt.Printf("Pending: replace the permanent CLI %s with aiv %s. No service restart is needed.\n", u.cliPath, version)
		fmt.Println("Dry run: nothing was changed.")
		return nil
	case record == nil && installed:
		fmt.Printf("Instance %s already runs %s. Nothing was changed.\n", u.state.Namespace, version)
		return nil
	case u.dryRun:
		fmt.Println("Dry run: nothing was changed.")
		return nil
	}
	if !installed {
		if err := u.kit.install(u.ctx, u.cliPath); err != nil {
			return u.cliPending(record, err)
		}
	}
	if record != nil {
		record.Stage = state.UpgradeCompleted
		if err := u.state.SaveUpgrade(record); err != nil {
			return err
		}
		// original-vars.json stays for restoring a backup of the old release.
		if err := os.RemoveAll(u.keptBundle()); err != nil {
			fmt.Printf("Could not remove %s: %v\n", u.keptBundle(), err)
		}
	}
	cli := "installed at " + u.cliPath
	if u.keepCLI {
		cli = "left as it was (--no-cli-replace)"
	}
	u.printOutcome(cli)
	fmt.Println("Sign in with an existing account, then read an old trace and a new one.")
	return nil
}

func (u *upgrade) printOutcome(cli string) {
	fmt.Printf("Services:      five services run %s and are healthy; the database image is unchanged\n", u.kit.manifest.Version)
	fmt.Println("Verification:  saved settings, running images and /api/v1/version match the release")
	fmt.Printf("Permanent CLI: %s\n", cli)
}

func (u *upgrade) cliPending(record *state.UpgradeRecord, cause error) error {
	u.printOutcome("not replaced")
	retry := "the same aiv upgrade command again"
	if record != nil {
		retry = "this command:\n  " + u.retryCommand()
	}
	return fmt.Errorf("only the permanent CLI was not replaced: %w\nServices keep running. Fix the cause, then run %s", cause, retry)
}

func (u *upgrade) interrupted(record *state.UpgradeRecord, cause error) error {
	return fmt.Errorf(`the upgrade stopped at stage %s: %w
Services may be stopped. Fix the cause, then resume with:
  %s
Database migrations may already have run. To return to %s instead, restore your backup and use the settings in
  %s`, record.Stage, cause, u.retryCommand(), record.SourceVersion, u.state.UpgradeOriginalVars())
}

// retryCommand uses the kept bundle, because the caller's copy may be gone.
func (u *upgrade) retryCommand() string {
	quote := func(s string) string { return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'" }
	command := []string{quote(filepath.Join(u.keptBundle(), "aiv")), "upgrade", "--from-dir", quote(u.keptBundle()),
		"--namespace", u.state.Namespace, "--workdir", quote(u.state.Workdir)}
	if u.keepCLI {
		command = append(command, "--no-cli-replace")
	} else if u.cliPath != "" {
		command = append(command, "--cli-path", quote(u.cliPath))
	}
	return strings.Join(command, " ")
}

func (u *upgrade) versionBase(app *runtime.App) string {
	return "http://127.0.0.1:" + app.Vars["BE_PORT"]
}

// retainedStorage prevents a resumed deployment from silently creating empty
// volumes when the original data is gone.
func (u *upgrade) retainedStorage(next *runtime.App) error {
	for _, volume := range blueprint.ExpandSlice(next.BP.Component("oceanbase").Volumes, next.Vars) {
		name, _, _ := cutLast(volume, ":")
		found, err := dockerInspect(u.ctx, next, "volume", name, new(struct{ Name string }))
		if err != nil {
			return err
		}
		if !found {
			return fmt.Errorf("database volume %s is missing; restore it before retrying", name)
		}
	}
	if info, err := os.Stat(next.Vars["SIGNOZ_METASTORE_DIR"]); err != nil || !info.IsDir() {
		return fmt.Errorf("the metastore directory %s is missing; restore it before retrying", next.Vars["SIGNOZ_METASTORE_DIR"])
	}
	return nil
}

// checkCLI rejects a permanent CLI that this process cannot replace, or that a
// package manager owns, while the services are still running.
func (u *upgrade) checkCLI() error {
	if u.keepCLI {
		return nil
	}
	const alternative = "pass --cli-path, or --no-cli-replace to upgrade only the services"
	if u.cliPath == "" {
		path, err := exec.LookPath("aiv")
		if err != nil {
			return fmt.Errorf("aiv is not on PATH; %s", alternative)
		}
		u.cliPath = path
	}
	path, err := filepath.Abs(u.cliPath)
	if err != nil {
		return err
	}
	u.cliPath = path
	info, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("check the permanent CLI: %w; %s", err, alternative)
	}
	if !info.Mode().IsRegular() || filepath.Base(path) != "aiv" {
		return fmt.Errorf("%s is not a regular file named aiv, so its package manager must update it; %s", path, alternative)
	}
	if err := syscall.Access(filepath.Dir(path), 2); err != nil {
		return fmt.Errorf("%s is not writable; %s", filepath.Dir(path), alternative)
	}
	first, err := exec.LookPath("aiv")
	if err != nil {
		return fmt.Errorf("%s is not on PATH; %s", filepath.Dir(path), alternative)
	}
	wanted, err := os.Stat(filepath.Dir(path))
	if err != nil {
		return err
	}
	if selected, err := os.Stat(filepath.Dir(first)); err != nil || !os.SameFile(selected, wanted) {
		return fmt.Errorf("PATH selects %s instead of %s; %s", first, path, alternative)
	}
	return nil
}

func (u *upgrade) printPlan(next *runtime.App, before map[string]state.UpgradeService) {
	fmt.Printf("Instance:  %s in %s\n", u.state.Namespace, u.state.Workdir)
	fmt.Printf("Version:   %s -> %s\n", u.from, u.kit.manifest.Version)
	fmt.Println("Services:")
	for _, c := range next.BP.OrderedComponents() {
		name, ref := components.Canonical(c.Name), blueprint.Expand(c.Image, next.ComponentVars(c))
		if c.Name == "oceanbase" {
			fmt.Printf("  %-15s keeps %s\n", name, ref)
			continue
		}
		fmt.Printf("  %-15s %s\n  %-15s -> %s\n", name, before[name].Image, "", ref)
	}
	fmt.Println("Kept:      database volumes, metastore, private settings and ports")
	if tested := u.kit.manifest.Databases["oceanbase"]; tested != next.Vars["OB_IMAGE"] {
		fmt.Printf("Note:      the release was tested with database image %s\n", tested)
	}
	if u.keepCLI {
		fmt.Println("CLI:       left as it is")
	} else {
		fmt.Printf("CLI:       replace %s with aiv %s\n", u.cliPath, u.kit.manifest.Version)
	}
}

// confirm returns false when nothing may be changed.
func (u *upgrade) confirm() (bool, error) {
	if u.dryRun {
		fmt.Println("Dry run: every check passed and nothing was changed.")
		return false, nil
	}
	const terms = `Before the services stop:
  - A recoverable backup must exist. Database migrations cannot be undone in place.
  - Nothing else may change this deployment. CLIs before v0.8.0 and scripts ignore its lock.`
	fmt.Println(terms)
	if u.yes {
		fmt.Println("Confirmed with --yes.")
		return true, nil
	}
	fmt.Print("Continue? [y/N] ")
	var answer string
	_, _ = fmt.Scanln(&answer)
	if !slices.Contains([]string{"y", "yes"}, strings.ToLower(answer)) {
		return false, errors.New("cancelled; nothing was changed")
	}
	return true, nil
}
