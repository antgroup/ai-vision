//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

type upgradeStage string

const (
	upgradeStageApplying   upgradeStage = "applying"
	upgradeStageCLIReplace upgradeStage = "cli_replace"
	upgradeStageCompleted  upgradeStage = "completed"
)

const (
	upgradeStateFileName = "upgrade-state.json"
	originalVarsFileName = "original-vars.json"
)

type containerSnapshot struct {
	ID        string            `json:"id"`
	Image     string            `json:"image"`
	ImageID   string            `json:"imageId"`
	Running   bool              `json:"running"`
	Health    string            `json:"health,omitempty"`
	StartedAt string            `json:"startedAt"`
	Ports     []string          `json:"ports"`
	Volumes   []string          `json:"volumes"`
	Labels    map[string]string `json:"labels,omitempty"`
}

type upgradeBundle struct {
	Dir             string
	Tag             string
	Version         string
	ManifestRaw     []byte
	ManifestBase64  string
	ServicePins     map[string]string // legacy var key -> pinned image ref
	ComponentPins   map[string]string // component ID -> pinned image ref
	CLIPath         string
	CLISHA256       string
	UpgradeVarsPath string
}

type upgradeStateRecord struct {
	Namespace        string              `json:"namespace"`
	Workdir          string              `json:"workdir"`
	BundleDir        string              `json:"bundleDir"`
	TargetTag        string              `json:"targetTag"`
	TargetVersion    string              `json:"targetVersion"`
	PreviousVersion  string              `json:"previousVersion"`
	Stage            upgradeStage        `json:"stage"`
	DatabaseImageID  string              `json:"databaseImageId"`
	DatabaseVolumes  []string            `json:"databaseVolumes"`
	ServicePins      map[string]string   `json:"servicePins"`
	ServiceImageIDs  map[string]string   `json:"serviceImageIds"`
	ServiceStartedAt map[string]string   `json:"serviceStartedAt"`
	ServicePorts     map[string][]string `json:"servicePorts"`
	UpdatedAt        string              `json:"updatedAt"`
}

type upgradeOptions struct {
	FromDir      string
	Namespace    string
	Workdir      string
	Version      string
	CLITarget    string
	Endpoint     string
	DryRun       bool
	NoCLIReplace bool
	JSONOutput   bool
}

type upgradeDeps struct {
	now              func() time.Time
	inspectContainer func(ctx context.Context, name string) (containerSnapshot, error)
	imageExists      func(ctx context.Context, ref string) (string, error)
	applyServices    func(ctx context.Context, opts upgradeOptions, bundle *upgradeBundle, st *state.State) error
	readVersion      func(ctx context.Context, endpoint string) (string, error)
	verifyCLI        func(ctx context.Context, binary, version string) error
	installCLI       func(ctx context.Context, bundle *upgradeBundle, targetPath string) error
	defaultCLITarget func() (string, error)
	stdout           io.Writer
}

type upgradeReport struct {
	Instance        string            `json:"instance"`
	Namespace       string            `json:"namespace"`
	Workdir         string            `json:"workdir"`
	DryRun          bool              `json:"dryRun"`
	Changed         bool              `json:"changed"`
	ResumedStage    upgradeStage      `json:"resumedStage,omitempty"`
	CurrentVersion  string            `json:"currentVersion"`
	TargetVersion   string            `json:"targetVersion"`
	DatabaseImageID string            `json:"databaseImageId"`
	DatabaseVolumes []string          `json:"databaseVolumes"`
	Services        map[string]string `json:"services"`
	ServiceStarts   map[string]string `json:"serviceStartedAt,omitempty"`
	ServiceOutcome  string            `json:"serviceOutcome"`
	VerifyOutcome   string            `json:"verifyOutcome"`
	CLIOutcome      string            `json:"cliOutcome"`
	NextAction      string            `json:"nextAction,omitempty"`
}

func cmdUpgrade(args []string) error {
	fs := flag.NewFlagSet("upgrade", flag.ContinueOnError)
	var opts upgradeOptions
	fs.StringVar(&opts.FromDir, "from-dir", "", "local verified release bundle directory (from aiv release prepare)")
	fs.StringVar(&opts.Namespace, "namespace", "default", "deployment namespace")
	fs.StringVar(&opts.Workdir, "workdir", "", "deployment workdir (default: ~/.aivision)")
	fs.StringVar(&opts.Version, "version", "", "optional expected target version tag (e.g. v0.8.1)")
	fs.StringVar(&opts.CLITarget, "cli-target", "", "permanent host aiv binary path to replace (default: resolved PATH location)")
	fs.StringVar(&opts.Endpoint, "endpoint", "", "deployment HTTP origin for /api/v1/version verification")
	fs.BoolVar(&opts.DryRun, "dry-run", false, "verify bundle, images and instance state without stopping or modifying anything")
	fs.BoolVar(&opts.NoCLIReplace, "no-cli-replace", false, "upgrade services without replacing the permanent host CLI")
	fs.BoolVar(&opts.JSONOutput, "json", false, "emit structured JSON report")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() != 0 {
		return errors.New("unexpected positional arguments; use --from-dir DIR")
	}
	if opts.FromDir == "" {
		return errors.New("--from-dir is required (run aiv release prepare first)")
	}
	if opts.Workdir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return fmt.Errorf("resolve home directory: %w", err)
		}
		opts.Workdir = filepath.Join(home, ".aivision")
	}
	report, err := runUpgrade(context.Background(), opts, defaultUpgradeDeps())
	if report != nil {
		printUpgradeReport(os.Stdout, report, opts.JSONOutput)
	}
	return err
}

func defaultUpgradeDeps() upgradeDeps {
	return upgradeDeps{
		now:              time.Now,
		inspectContainer: dockerInspectContainer,
		imageExists:      dockerInspectImageID,
		applyServices:    applyUpgradeWithCast,
		readVersion:      fetchDeploymentVersion,
		verifyCLI: func(ctx context.Context, binary, version string) error {
			return verifyStagedCLIVersion(ctx, binary, version, 30*time.Second)
		},
		installCLI:       installPreparedCLIBinary,
		defaultCLITarget: func() (string, error) { return exec.LookPath("aiv") },
		stdout:           os.Stdout,
	}
}

func runUpgrade(ctx context.Context, opts upgradeOptions, deps upgradeDeps) (*upgradeReport, error) {
	if deps.now == nil {
		deps.now = time.Now
	}
	bundle, err := loadAndVerifyUpgradeBundle(ctx, opts.FromDir, opts.Version, deps.verifyCLI)
	if err != nil {
		return nil, err
	}
	st := state.NewState(opts.Workdir, opts.Namespace)
	meta, err := st.LoadMeta()
	if err != nil {
		return nil, fmt.Errorf("load deployment metadata for %s/%s: %w", opts.Workdir, opts.Namespace, err)
	}
	vars, err := st.LoadVars()
	if err != nil {
		return nil, fmt.Errorf("load deployment vars for %s/%s: %w", opts.Workdir, opts.Namespace, err)
	}
	// Resolve role aliases just as cast does, without rewriting the saved overrides.
	effectiveVars := components.NormalizeVars(vars)
	if err := validateUpgradeDeploymentScope(meta, effectiveVars); err != nil {
		return nil, err
	}
	endpoint := opts.Endpoint
	if endpoint == "" {
		endpoint = defaultUpgradeEndpoint(effectiveVars)
	}
	currentVersion, err := deps.readVersion(ctx, endpoint)
	if err != nil {
		return nil, fmt.Errorf("read current deployment version from %s: %w", endpoint, err)
	}
	dbContainer := meta.Containers["oceanbase"]
	if dbContainer == "" {
		dbContainer = meta.Containers["database"]
	}
	if dbContainer == "" {
		return nil, errors.New("missing managed oceanbase container name in state/meta.json")
	}
	dbSnap, err := deps.inspectContainer(ctx, dbContainer)
	if err != nil {
		return nil, fmt.Errorf("inspect database container %s: %w", dbContainer, err)
	}
	if !dbSnap.Running || !isHealthyOrNoCheck(dbSnap) {
		return nil, fmt.Errorf("database container %s is not healthy (running=%t health=%s)", dbContainer, dbSnap.Running, dbSnap.Health)
	}

	serviceNames := serviceContainerNames(meta)
	if len(serviceNames) != 5 {
		return nil, fmt.Errorf("expected all 5 managed service containers in state/meta.json, found %d", len(serviceNames))
	}
	beforeServices := make(map[string]containerSnapshot, len(serviceNames))
	for compID, cName := range serviceNames {
		snap, err := deps.inspectContainer(ctx, cName)
		if err != nil {
			return nil, fmt.Errorf("inspect service %s (%s): %w", compID, cName, err)
		}
		if !snap.Running {
			return nil, fmt.Errorf("service %s (%s) is not running before upgrade", compID, cName)
		}
		beforeServices[compID] = snap
	}

	// Report a conflicting recovery target before looking for images for the new release.
	existingState, err := loadUpgradeState(st)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("load upgrade recovery state: %w", err)
	}
	if existingState != nil && existingState.Stage != upgradeStageCompleted && existingState.TargetVersion != bundle.Version {
		return nil, fmt.Errorf(
			"incomplete upgrade to %s (stage=%s) exists; retry %s or restore from backup before targeting %s",
			existingState.TargetVersion, existingState.Stage, existingState.TargetVersion, bundle.Version,
		)
	}
	if existingState == nil || existingState.Stage == upgradeStageCompleted {
		if cmp, ok := compareReleaseVersions(bundle.Version, currentVersion); ok && cmp < 0 {
			return nil, fmt.Errorf("refusing downgrade from %s to %s; restore from pre-upgrade backup instead", currentVersion, bundle.Version)
		}
	}

	targetImageIDs := make(map[string]string, len(bundle.ComponentPins))
	for compID, pin := range bundle.ComponentPins {
		imgID, err := deps.imageExists(ctx, pin)
		if err != nil || imgID == "" {
			return nil, fmt.Errorf("target image missing locally for %s (%s): %w", compID, pin, err)
		}
		targetImageIDs[compID] = imgID
	}

	report := &upgradeReport{
		Instance:        opts.Workdir + "/" + opts.Namespace,
		Namespace:       opts.Namespace,
		Workdir:         opts.Workdir,
		DryRun:          opts.DryRun,
		CurrentVersion:  currentVersion,
		TargetVersion:   bundle.Version,
		DatabaseImageID: dbSnap.ImageID,
		DatabaseVolumes: dbSnap.Volumes,
		Services:        bundle.ComponentPins,
		ServiceStarts:   snapshotStartTimes(beforeServices),
		ServiceOutcome:  "pending",
		VerifyOutcome:   "pending",
		CLIOutcome:      "pending",
	}

	// Resume path when services and persisted state already succeeded and only CLI replacement failed.
	if existingState != nil && existingState.Stage == upgradeStageCLIReplace {
		report.ResumedStage = upgradeStageCLIReplace
		if err := verifyResumedTargetState(existingState, dbSnap, beforeServices, targetImageIDs, vars, currentVersion, bundle); err != nil {
			return nil, fmt.Errorf("live state drifted since stage cli_replace: %w", err)
		}
		report.ServiceOutcome = "already-verified (skipped restart)"
		report.VerifyOutcome = "already-verified"
		if opts.DryRun {
			report.CLIOutcome = "pending-retry"
			report.NextAction = fmt.Sprintf("aiv upgrade --from-dir %s --namespace %s --workdir %s", bundle.Dir, opts.Namespace, opts.Workdir)
			return report, nil
		}
		return finishCLIReplacement(ctx, opts, bundle, st, existingState, report, deps)
	}

	if opts.DryRun {
		report.ServiceOutcome = "ready (dry-run; no containers stopped)"
		report.VerifyOutcome = "preflight-passed (bundle, images, DB and 5 services verified)"
		if opts.NoCLIReplace {
			report.CLIOutcome = "skipped (--no-cli-replace)"
		} else {
			report.CLIOutcome = "ready (dry-run; host CLI untouched)"
		}
		return report, nil
	}

	// Save immutable pre-upgrade vars snapshot once before mutating anything.
	origVarsPath := filepath.Join(st.StateDir, originalVarsFileName)
	if _, err := os.Stat(origVarsPath); errors.Is(err, os.ErrNotExist) {
		rawVars, err := json.MarshalIndent(vars, "", "  ")
		if err != nil {
			return nil, err
		}
		if err := os.WriteFile(origVarsPath, rawVars, 0o600); err != nil {
			return nil, fmt.Errorf("save %s: %w", originalVarsFileName, err)
		}
	}
	origVars, err := loadOriginalVars(origVarsPath)
	if err != nil {
		return nil, fmt.Errorf("read preserved %s: %w", originalVarsFileName, err)
	}
	baselinePorts := snapshotPorts(beforeServices)

	rec := &upgradeStateRecord{
		Namespace:        opts.Namespace,
		Workdir:          opts.Workdir,
		BundleDir:        bundle.Dir,
		TargetTag:        bundle.Tag,
		TargetVersion:    bundle.Version,
		PreviousVersion:  currentVersion,
		Stage:            upgradeStageApplying,
		DatabaseImageID:  dbSnap.ImageID,
		DatabaseVolumes:  append([]string(nil), dbSnap.Volumes...),
		ServicePins:      bundle.ServicePins,
		ServiceImageIDs:  targetImageIDs,
		ServiceStartedAt: map[string]string{},
		ServicePorts:     baselinePorts,
		UpdatedAt:        deps.now().UTC().Format(time.RFC3339),
	}
	if err := saveUpgradeState(st, rec); err != nil {
		return nil, fmt.Errorf("save upgrade state: %w", err)
	}
	report.Changed = true

	if err := deps.applyServices(ctx, opts, bundle, st); err != nil {
		report.ServiceOutcome = "failed"
		report.NextAction = fmt.Sprintf("Retry with the same target or restore using %s and pre-upgrade backup.", origVarsPath)
		return report, fmt.Errorf("apply target services: %w", err)
	}

	// Verify DB unchanged, all 5 services healthy on target image IDs, ports unchanged.
	afterDB, err := deps.inspectContainer(ctx, dbContainer)
	if err != nil {
		return report, fmt.Errorf("inspect database after apply: %w", err)
	}
	if afterDB.ImageID != dbSnap.ImageID || !equalStrings(afterDB.Volumes, dbSnap.Volumes) {
		report.VerifyOutcome = "failed (database image or volumes changed)"
		return report, errors.New("database image ID or volumes changed across upgrade")
	}
	afterServices := make(map[string]containerSnapshot, len(serviceNames))
	for compID, cName := range serviceNames {
		snap, err := deps.inspectContainer(ctx, cName)
		if err != nil {
			return report, fmt.Errorf("inspect upgraded service %s (%s): %w", compID, cName, err)
		}
		if !snap.Running || !isHealthyOrNoCheck(snap) {
			return report, fmt.Errorf("upgraded service %s is not healthy (running=%t health=%s)", compID, snap.Running, snap.Health)
		}
		if snap.ImageID != targetImageIDs[compID] {
			return report, fmt.Errorf("upgraded service %s image mismatch: got %s, want %s", compID, snap.ImageID, targetImageIDs[compID])
		}
		if !equalStrings(snap.Ports, baselinePorts[compID]) {
			return report, fmt.Errorf("upgraded service %s ports changed: got %v, want %v", compID, snap.Ports, baselinePorts[compID])
		}
		afterServices[compID] = snap
	}

	// Persist release pins + manifest into state/vars.json while keeping private config unchanged.
	updatedVars := make(map[string]string, len(origVars)+len(bundle.ServicePins)+1)
	for k, v := range origVars {
		updatedVars[k] = v
	}
	for k, v := range bundle.ServicePins {
		updatedVars[k] = v
	}
	updatedVars[releaseManifestVar] = bundle.ManifestBase64
	if err := st.SaveVars(updatedVars); err != nil {
		return report, fmt.Errorf("persist upgraded state/vars.json: %w", err)
	}
	readback, err := st.LoadVars()
	if err != nil {
		return report, fmt.Errorf("read back state/vars.json: %w", err)
	}
	if err := verifyPrivateVarsPreserved(origVars, readback, bundle); err != nil {
		return report, err
	}

	afterVersion, err := deps.readVersion(ctx, endpoint)
	if err != nil {
		return report, fmt.Errorf("verify /api/v1/version after upgrade: %w", err)
	}
	if afterVersion != bundle.Version {
		return report, fmt.Errorf("upgraded deployment reports version %s, want %s", afterVersion, bundle.Version)
	}

	rec.Stage = upgradeStageCLIReplace
	rec.ServiceStartedAt = snapshotStartTimes(afterServices)
	rec.UpdatedAt = deps.now().UTC().Format(time.RFC3339)
	if err := saveUpgradeState(st, rec); err != nil {
		return report, fmt.Errorf("save cli_replace stage: %w", err)
	}
	report.CurrentVersion = afterVersion
	report.ServiceStarts = rec.ServiceStartedAt
	report.ServiceOutcome = "upgraded (all 5 services healthy on target images; DB and ports unchanged)"
	report.VerifyOutcome = "verified (state/vars.json readback and /api/v1/version match target)"

	return finishCLIReplacement(ctx, opts, bundle, st, rec, report, deps)
}

func finishCLIReplacement(
	ctx context.Context,
	opts upgradeOptions,
	bundle *upgradeBundle,
	st *state.State,
	rec *upgradeStateRecord,
	report *upgradeReport,
	deps upgradeDeps,
) (*upgradeReport, error) {
	if opts.NoCLIReplace {
		report.CLIOutcome = "skipped (--no-cli-replace)"
		rec.Stage = upgradeStageCompleted
		rec.UpdatedAt = deps.now().UTC().Format(time.RFC3339)
		if err := saveUpgradeState(st, rec); err != nil {
			return report, err
		}
		return report, nil
	}
	targetPath := opts.CLITarget
	if targetPath == "" {
		resolved, err := deps.defaultCLITarget()
		if err != nil {
			report.CLIOutcome = fmt.Sprintf("not updated (%v)", err)
			report.NextAction = fmt.Sprintf("Fix PATH or pass --cli-target /absolute/path/to/aiv and re-run: aiv upgrade --from-dir %s --namespace %s --workdir %s", bundle.Dir, opts.Namespace, opts.Workdir)
			return report, fmt.Errorf("resolve permanent host aiv path: %w", err)
		}
		targetPath = resolved
	}
	if err := deps.installCLI(ctx, bundle, targetPath); err != nil {
		report.CLIOutcome = fmt.Sprintf("not updated (%v)", err)
		report.NextAction = fmt.Sprintf("Services and persisted state remain upgraded cleanly. Retry CLI replacement only without restarting services: %s --from-dir %s --namespace %s --workdir %s --cli-target %s", bundle.CLIPath, bundle.Dir, opts.Namespace, opts.Workdir, targetPath)
		return report, fmt.Errorf("replace permanent host CLI at %s (services were NOT restarted): %w", targetPath, err)
	}
	rec.Stage = upgradeStageCompleted
	rec.UpdatedAt = deps.now().UTC().Format(time.RFC3339)
	if err := saveUpgradeState(st, rec); err != nil {
		return report, err
	}
	report.CLIOutcome = fmt.Sprintf("updated (%s)", targetPath)
	report.Changed = true
	return report, nil
}

func loadAndVerifyUpgradeBundle(
	ctx context.Context,
	dir, expectedVersion string,
	verifyCLI func(ctx context.Context, binary, version string) error,
) (*upgradeBundle, error) {
	absDir, err := filepath.Abs(dir)
	if err != nil {
		return nil, err
	}
	manifestPath := filepath.Join(absDir, "release-manifest.json")
	manifestRaw, err := os.ReadFile(manifestPath)
	if err != nil {
		return nil, fmt.Errorf("read release-manifest.json: %w", err)
	}
	var manifest struct {
		Repository string            `json:"source_repository"`
		Tag        string            `json:"release_tag"`
		Version    string            `json:"product_version"`
		Images     map[string]string `json:"images"`
	}
	if err := json.Unmarshal(manifestRaw, &manifest); err != nil {
		return nil, fmt.Errorf("parse release-manifest.json: %w", err)
	}
	if manifest.Repository != officialReleaseRepository || manifest.Tag == "" || manifest.Version == "" || manifest.Tag != "v"+manifest.Version {
		return nil, fmt.Errorf("incompatible release-manifest.json in %s", absDir)
	}
	if expectedVersion != "" {
		want := strings.TrimPrefix(expectedVersion, "v")
		if manifest.Version != want {
			return nil, fmt.Errorf("bundle version %s does not match requested %s", manifest.Version, expectedVersion)
		}
	}

	varsPath := filepath.Join(absDir, "upgrade.vars.yaml")
	varsRaw, err := os.ReadFile(varsPath)
	if err != nil {
		return nil, fmt.Errorf("read upgrade.vars.yaml: %w", err)
	}
	overlay, err := readUpgradeVars(varsPath, varsRaw)
	if err != nil {
		return nil, err
	}
	decoded, err := base64.StdEncoding.DecodeString(overlay[releaseManifestVar])
	var trusted, supplied map[string]any
	if err != nil || json.Unmarshal(manifestRaw, &trusted) != nil || json.Unmarshal(decoded, &supplied) != nil || !reflect.DeepEqual(trusted, supplied) {
		return nil, fmt.Errorf("%s in upgrade.vars.yaml does not match release-manifest.json", releaseManifestVar)
	}

	servicePins := make(map[string]string, 5)
	componentPins := make(map[string]string, 5)
	for legacyKey, comp := range components.ServiceImageComponents() {
		pin := overlay[legacyKey]
		prefix := components.ProductImageRegistry + "/" + comp.ID + "@sha256:"
		digest, ok := strings.CutPrefix(pin, prefix)
		if !ok || len(digest) != 64 || strings.ToLower(digest) != digest || manifest.Images[comp.DockerName] != pin {
			return nil, fmt.Errorf("incompatible or unpinned image for %s in bundle", comp.ID)
		}
		if _, err := hex.DecodeString(digest); err != nil {
			return nil, fmt.Errorf("invalid SHA-256 digest for %s", comp.ID)
		}
		servicePins[legacyKey] = pin
		componentPins[comp.ID] = pin
	}

	cliPath := filepath.Join(absDir, "aiv")
	info, err := os.Lstat(cliPath)
	if err != nil || !info.Mode().IsRegular() {
		return nil, fmt.Errorf("bundle must contain a regular aiv executable at %s", cliPath)
	}
	cliHash, err := fileSHA256(cliPath)
	if err != nil {
		return nil, err
	}
	if checksumsRaw, err := os.ReadFile(filepath.Join(absDir, "SHA256SUMS")); err == nil {
		for _, name := range []string{"release-manifest.json", "upgrade.vars.yaml", "aiv"} {
			want, err := releaseChecksum(checksumsRaw, name)
			if err != nil {
				return nil, fmt.Errorf("bundle SHA256SUMS: %w", err)
			}
			got, err := fileSHA256(filepath.Join(absDir, name))
			if err != nil {
				return nil, err
			}
			if got != want {
				return nil, fmt.Errorf("SHA-256 mismatch for %s in bundle", name)
			}
		}
	}
	if err := verifyCLI(ctx, cliPath, manifest.Version); err != nil {
		return nil, fmt.Errorf("bundle CLI verification failed: %w", err)
	}
	return &upgradeBundle{
		Dir:             absDir,
		Tag:             manifest.Tag,
		Version:         manifest.Version,
		ManifestRaw:     manifestRaw,
		ManifestBase64:  overlay[releaseManifestVar],
		ServicePins:     servicePins,
		ComponentPins:   componentPins,
		CLIPath:         cliPath,
		CLISHA256:       cliHash,
		UpgradeVarsPath: varsPath,
	}, nil
}

func validateUpgradeDeploymentScope(meta *state.DeployMeta, vars map[string]string) error {
	backend := strings.ToLower(strings.TrimSpace(meta.DatastoreBackend))
	if backend == "" {
		backend = strings.ToLower(strings.TrimSpace(vars["OB_BACKEND"]))
	}
	if backend == "" {
		backend = "oceanbase"
	}
	if backend != "oceanbase" {
		return fmt.Errorf("aiv upgrade Phase 1 supports OceanBase CE deployments only (got backend %q)", backend)
	}
	if strings.EqualFold(strings.TrimSpace(vars["OB_MANAGED"]), "false") {
		return errors.New("aiv upgrade Phase 1 does not support external unmanaged databases")
	}
	return nil
}

func serviceContainerNames(meta *state.DeployMeta) map[string]string {
	out := make(map[string]string, 5)
	for _, comp := range components.All() {
		if comp.ID == "database" {
			continue
		}
		for _, candidate := range []string{comp.LegacyName, comp.ID, comp.DockerName} {
			if name := meta.Containers[candidate]; name != "" {
				out[comp.ID] = name
				break
			}
		}
	}
	return out
}

func verifyResumedTargetState(
	rec *upgradeStateRecord,
	dbSnap containerSnapshot,
	services map[string]containerSnapshot,
	targetImageIDs map[string]string,
	vars map[string]string,
	currentVersion string,
	bundle *upgradeBundle,
) error {
	if dbSnap.ImageID != rec.DatabaseImageID || !equalStrings(dbSnap.Volumes, rec.DatabaseVolumes) {
		return errors.New("database image or volumes changed")
	}
	if currentVersion != bundle.Version {
		return fmt.Errorf("deployment version is %s, expected %s", currentVersion, bundle.Version)
	}
	for compID, snap := range services {
		if !snap.Running || !isHealthyOrNoCheck(snap) {
			return fmt.Errorf("service %s is not healthy", compID)
		}
		if snap.ImageID != targetImageIDs[compID] {
			return fmt.Errorf("service %s image changed (%s != %s)", compID, snap.ImageID, targetImageIDs[compID])
		}
		if prevPorts, ok := rec.ServicePorts[compID]; ok && !equalStrings(snap.Ports, prevPorts) {
			return fmt.Errorf("service %s ports changed", compID)
		}
	}
	for k, want := range bundle.ServicePins {
		if vars[k] != want {
			return fmt.Errorf("persisted %s drifted", k)
		}
	}
	if vars[releaseManifestVar] != bundle.ManifestBase64 {
		return fmt.Errorf("persisted %s drifted", releaseManifestVar)
	}
	return nil
}

func verifyPrivateVarsPreserved(origVars, readback map[string]string, bundle *upgradeBundle) error {
	for k, want := range origVars {
		if _, isPin := bundle.ServicePins[k]; isPin || k == releaseManifestVar {
			continue
		}
		if readback[k] != want {
			return fmt.Errorf("private config key %s changed unexpectedly during upgrade", k)
		}
	}
	for k, want := range bundle.ServicePins {
		if readback[k] != want {
			return fmt.Errorf("persisted %s readback mismatch", k)
		}
	}
	if readback[releaseManifestVar] != bundle.ManifestBase64 {
		return fmt.Errorf("persisted %s readback mismatch", releaseManifestVar)
	}
	return nil
}

func defaultUpgradeEndpoint(vars map[string]string) string {
	host := vars["PUBLIC_HOST"]
	if host == "" {
		host = "127.0.0.1"
	}
	port := vars["FE_PORT"]
	if port == "" {
		// cast persists only overrides. Use the Docker blueprint's default.
		port = "5174"
	}
	return "http://" + host + ":" + port
}

func isHealthyOrNoCheck(snap containerSnapshot) bool {
	return snap.Health == "" || strings.EqualFold(snap.Health, "healthy")
}

func snapshotStartTimes(services map[string]containerSnapshot) map[string]string {
	out := make(map[string]string, len(services))
	for k, v := range services {
		out[k] = v.StartedAt
	}
	return out
}

func snapshotPorts(services map[string]containerSnapshot) map[string][]string {
	out := make(map[string][]string, len(services))
	for k, v := range services {
		cp := append([]string(nil), v.Ports...)
		sort.Strings(cp)
		out[k] = cp
	}
	return out
}

func equalStrings(a, b []string) bool {
	ac := append([]string(nil), a...)
	bc := append([]string(nil), b...)
	sort.Strings(ac)
	sort.Strings(bc)
	return reflect.DeepEqual(ac, bc)
}

func fileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func compareReleaseVersions(a, b string) (int, bool) {
	pa := parseNumericVersion(a)
	pb := parseNumericVersion(b)
	if pa == nil || pb == nil {
		return 0, false
	}
	for i := 0; i < 3; i++ {
		if pa[i] < pb[i] {
			return -1, true
		}
		if pa[i] > pb[i] {
			return 1, true
		}
	}
	return 0, true
}

func parseNumericVersion(v string) []int {
	v = strings.TrimPrefix(strings.TrimSpace(v), "v")
	v, _, _ = strings.Cut(v, "-")
	parts := strings.Split(v, ".")
	if len(parts) != 3 {
		return nil
	}
	out := make([]int, 3)
	for i, part := range parts {
		n, err := strconv.Atoi(part)
		if err != nil || n < 0 {
			return nil
		}
		out[i] = n
	}
	return out
}

func loadUpgradeState(st *state.State) (*upgradeStateRecord, error) {
	data, err := os.ReadFile(filepath.Join(st.StateDir, upgradeStateFileName))
	if err != nil {
		return nil, err
	}
	var rec upgradeStateRecord
	if err := json.Unmarshal(data, &rec); err != nil {
		return nil, err
	}
	return &rec, nil
}

func saveUpgradeState(st *state.State, rec *upgradeStateRecord) error {
	if err := st.EnsureDirs(); err != nil {
		return err
	}
	data, err := json.MarshalIndent(rec, "", "  ")
	if err != nil {
		return err
	}
	target := filepath.Join(st.StateDir, upgradeStateFileName)
	tmp := target + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, target)
}

func loadOriginalVars(path string) (map[string]string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var vars map[string]string
	if err := json.Unmarshal(data, &vars); err != nil {
		return nil, err
	}
	return vars, nil
}

func dockerInspectContainer(ctx context.Context, name string) (containerSnapshot, error) {
	cmd := exec.CommandContext(ctx, "docker", "inspect", name)
	out, err := cmd.Output()
	if err != nil {
		return containerSnapshot{}, err
	}
	var raw []struct {
		ID     string `json:"Id"`
		Image  string `json:"Image"`
		Config struct {
			Image  string            `json:"Image"`
			Labels map[string]string `json:"Labels"`
		} `json:"Config"`
		State struct {
			Running   bool   `json:"Running"`
			StartedAt string `json:"StartedAt"`
			Health    *struct {
				Status string `json:"Status"`
			} `json:"Health"`
		} `json:"State"`
		Mounts []struct {
			Name        string `json:"Name"`
			Source      string `json:"Source"`
			Destination string `json:"Destination"`
		} `json:"Mounts"`
		NetworkSettings struct {
			Ports map[string][]struct {
				HostIP   string `json:"HostIp"`
				HostPort string `json:"HostPort"`
			} `json:"Ports"`
		} `json:"NetworkSettings"`
	}
	if err := json.Unmarshal(out, &raw); err != nil || len(raw) != 1 {
		return containerSnapshot{}, fmt.Errorf("unexpected docker inspect output for %s", name)
	}
	item := raw[0]
	var ports []string
	for containerPort, bindings := range item.NetworkSettings.Ports {
		for _, b := range bindings {
			ports = append(ports, fmt.Sprintf("%s:%s->%s", b.HostIP, b.HostPort, containerPort))
		}
	}
	sort.Strings(ports)
	var volumes []string
	for _, m := range item.Mounts {
		id := m.Name
		if id == "" {
			id = m.Source
		}
		volumes = append(volumes, fmt.Sprintf("%s:%s", id, m.Destination))
	}
	sort.Strings(volumes)
	health := ""
	if item.State.Health != nil {
		health = item.State.Health.Status
	}
	return containerSnapshot{
		ID:        item.ID,
		Image:     item.Config.Image,
		ImageID:   item.Image,
		Running:   item.State.Running,
		Health:    health,
		StartedAt: item.State.StartedAt,
		Ports:     ports,
		Volumes:   volumes,
		Labels:    item.Config.Labels,
	}, nil
}

func dockerInspectImageID(ctx context.Context, ref string) (string, error) {
	out, err := exec.CommandContext(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", ref).Output()
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(out)), nil
}

func applyUpgradeWithCast(ctx context.Context, opts upgradeOptions, bundle *upgradeBundle, _ *state.State) error {
	args := []string{
		"cast",
		"--target", "docker",
		"--namespace", opts.Namespace,
		"--workdir", opts.Workdir,
		"--vars-file", bundle.UpgradeVarsPath,
		"--var", "IMAGE_PULL=never",
	}
	cmd := exec.CommandContext(ctx, bundle.CLIPath, args...)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}

func fetchDeploymentVersion(ctx context.Context, endpoint string) (string, error) {
	url := strings.TrimRight(endpoint, "/") + "/api/v1/version"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return "", err
	}
	client := &http.Client{Timeout: 10 * time.Second}
	res, err := client.Do(req)
	if err != nil {
		return "", err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return "", fmt.Errorf("HTTP %d from %s", res.StatusCode, url)
	}
	return decodeDeploymentVersion(res.Body)
}

func decodeDeploymentVersion(body io.Reader) (string, error) {
	// A release can reuse an older backend image. Only the installed manifest
	// identifies the product version for downgrade and post-upgrade checks.
	var payload struct {
		Code *int `json:"code"`
		Data struct {
			Expected struct {
				ProductVersion string `json:"product_version"`
			} `json:"expected"`
		} `json:"data"`
	}
	if err := json.NewDecoder(body).Decode(&payload); err != nil {
		return "", err
	}
	if payload.Code == nil || *payload.Code != 0 {
		return "", errors.New("version API did not report success")
	}
	version := payload.Data.Expected.ProductVersion
	if strings.HasPrefix(version, "v") || !versionedReleaseTag.MatchString(version) {
		return "", errors.New("version API omitted a valid data.expected.product_version; check the installed release manifest")
	}
	return version, nil
}

func installPreparedCLIBinary(ctx context.Context, bundle *upgradeBundle, targetPath string) error {
	info, err := os.Lstat(targetPath)
	if err == nil {
		if info.Mode()&os.ModeSymlink != 0 {
			return fmt.Errorf("refusing to replace symlink at %s; use its package manager", targetPath)
		}
		if !info.Mode().IsRegular() {
			return fmt.Errorf("expected a regular file at %s", targetPath)
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	installerPath := filepath.Join(bundle.Dir, "install-prepared-cli.sh")
	if _, err := os.Stat(installerPath); err == nil {
		cmd := exec.CommandContext(ctx, "sh", installerPath, targetPath)
		out, err := cmd.CombinedOutput()
		if err != nil {
			return fmt.Errorf("%w: %s", err, strings.TrimSpace(string(out)))
		}
		return nil
	}
	return fmt.Errorf("missing install-prepared-cli.sh in %s", bundle.Dir)
}

func printUpgradeReport(w io.Writer, r *upgradeReport, asJSON bool) {
	if asJSON {
		enc := json.NewEncoder(w)
		enc.SetIndent("", "  ")
		_ = enc.Encode(r)
		return
	}
	fmt.Fprintf(w, "Instance: %s\n", r.Instance)
	fmt.Fprintf(w, "Versions: %s -> %s (dry-run=%t, changed=%t)\n", r.CurrentVersion, r.TargetVersion, r.DryRun, r.Changed)
	if r.ResumedStage != "" {
		fmt.Fprintf(w, "Resumed stage: %s\n", r.ResumedStage)
	}
	fmt.Fprintf(w, "Database: %s (volumes: %s)\n", r.DatabaseImageID, strings.Join(r.DatabaseVolumes, ", "))
	fmt.Fprintf(w, "Service upgrade: %s\n", r.ServiceOutcome)
	fmt.Fprintf(w, "Verification & persisted state: %s\n", r.VerifyOutcome)
	fmt.Fprintf(w, "Permanent host CLI: %s\n", r.CLIOutcome)
	if r.NextAction != "" {
		fmt.Fprintf(w, "Next action: %s\n", r.NextAction)
	}
}
