package runtime

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/diagnosis"
)

// DiagnosisUpgradeCheck permits a read-only scan with the selected release.
// The running provider alone cannot establish that a migration is safe.
type DiagnosisUpgradeCheck struct{ error }

var (
	errLegacyStorage  = errors.New("diagnosis storage migration required")
	errNoStorageProbe = errors.New("cannot verify separate diagnosis storage")
)

func (a *App) diagnosisProbe(name string) (string, error) {
	ctx, cancel := context.WithTimeout(a.Ctx, 30*time.Second)
	defer cancel()
	args := append([]string{"exec", name}, diagnosis.Probe()...)
	data, err := exec.CommandContext(ctx, a.Docker.Bin, args...).Output()
	if err == nil {
		if r, parseErr := diagnosis.Parse(data); parseErr == nil {
			switch r.State {
			case "ready":
				return r.InstallationID, nil
			case "legacy":
				return "", fmt.Errorf("%w for %s", errLegacyStorage, name)
			default:
				return "", fmt.Errorf("unexpected diagnosis storage state for %s: %s", name, r.State)
			}
		}
	}
	// An old binary may lack the probe. Do not expose untrusted output or
	// interpret an unavailable provider as an empty installation.
	return "", fmt.Errorf("%w for %s", errNoStorageProbe, name)
}

func (a *App) diagnosisHint() string {
	if !a.OBManaged() || a.BP.Metadata.Product != "aivision" {
		return "this target requires an offline diagnosis storage upgrade before replacement"
	}
	hint := "aiv migrate diagnosis-storage --dry-run --namespace " + shq(a.State.Namespace) + " --workdir " + shq(a.State.Workdir)
	if p := a.Vars["BLUEPRINT_PATH"]; p != "" && p != "(built-in)" {
		hint += " --file " + shq(p)
	}
	if a.VarsFile != "" {
		hint += " --vars-file " + shq(a.VarsFile)
	}
	return "use the same release overrides and run " + hint
}

// CheckDiagnosisUpgrade is mandatory before teardown, independent of gauge.
// Cold starts after a retained-data destroy still have to verify the database
// when the provider starts, before admitting the remaining components.
func (a *App) CheckDiagnosisUpgrade() error {
	if err := a.checkDeploymentDriverMarkers(); err != nil {
		return err
	}
	if err := a.guardDiagnosisJournal(); err != nil {
		return err
	}
	if a.BP.Component("signoz-ob") == nil {
		return nil
	}
	meta, err := a.State.LoadMeta()
	if err != nil && !os.IsNotExist(err) {
		return fmt.Errorf("read deployment metadata: %w", err)
	}
	name := a.ContainerName(*a.BP.Component("signoz-ob"))
	if meta != nil && meta.Containers["signoz-ob"] != "" && meta.Containers["signoz-ob"] != name {
		return fmt.Errorf("data-backend selector changed; reuse the original deployment")
	}
	canScan := a.BP.Metadata.Product == "aivision" && a.OBManaged() && a.Deferred == nil &&
		meta != nil && meta.Containers[dataBackend] == name && meta.DiagnosisInstallation == ""
	if err := a.ValidateDiagnosisStorage(); err != nil {
		if canScan && a.savedLegacyStorage() {
			return &DiagnosisUpgradeCheck{fmt.Errorf("%w; %s", errLegacyStorage, a.diagnosisHint())}
		}
		return fmt.Errorf("%w; %s", err, a.diagnosisHint())
	}
	exists, err := a.checkPhysicalOwner("container", name)
	if err != nil {
		return err
	}
	if exists {
		id, err := a.diagnosisProbe(name)
		if err != nil {
			if canScan && (errors.Is(err, errLegacyStorage) || errors.Is(err, errNoStorageProbe)) {
				return &DiagnosisUpgradeCheck{fmt.Errorf("%w; %s", err, a.diagnosisHint())}
			}
			return fmt.Errorf("%w; %s", err, a.diagnosisHint())
		}
		if meta != nil && meta.DiagnosisInstallation != "" && meta.DiagnosisInstallation != id {
			return fmt.Errorf("diagnosis storage installation differs from saved deployment")
		}
		// Probe addresses the live installation. Never accept it as evidence
		// about a different database selected through new override layers.
		inspect, err := a.inspectMigrationContainer(name)
		if err != nil {
			return err
		}
		if a.BP.Metadata.Product == "aivision" && (inspect.Config.Labels["aivision.forge.namespace"] != a.State.Namespace || inspect.Config.Labels["aivision.forge.component"] != dataBackend) {
			return fmt.Errorf("data-backend ownership does not match this deployment")
		}
		if !inspect.matchesDatabase(a.Vars["OCEANBASE_DSN"]) {
			return fmt.Errorf("database connection differs from installed data backend; reuse the original database settings")
		}
		a.Log.OK("diagnosis storage: ready (%s)", id)
		return nil
	}
	if meta != nil && meta.Containers["signoz-ob"] != "" {
		if meta.DiagnosisInstallation == "" {
			return fmt.Errorf("existing installation has no verified diagnosis storage; restart the previous version before migration; %s", a.diagnosisHint())
		}
		a.Log.Info("diagnosis storage: retained installation will be checked at startup")
		return nil
	}
	if a.OBManaged() {
		// With no installed data backend, existing volumes do not prove an
		// untouched namespace. Check a running database directly if available.
		db := a.BP.Component("oceanbase")
		if db != nil {
			for _, raw := range db.Volumes {
				volume, err := volumeName(expand(raw, a.ComponentVars(*db)))
				if err != nil {
					return err
				}
				if volume == "" {
					continue
				}
				found, err := a.checkPhysicalOwner("volume", volume)
				if err != nil {
					return err
				}
				if !found {
					continue
				}
				if a.BP.Metadata.Product != "aivision" {
					return fmt.Errorf("retained source data requires offline verification")
				}
				image := a.Vars["SIGNOZ_IMAGE"]
				r, err := a.runStorageTool(image, "probe", "", "")
				if err != nil || (r.State != "fresh" && r.State != "ready") {
					return fmt.Errorf("cannot verify retained database volumes; %s", a.diagnosisHint())
				}
				a.Log.Info("diagnosis storage: %s", r.State)
				return nil
			}
		}
		a.Log.Info("diagnosis storage: fresh deployment")
	} else {
		a.Log.Info("diagnosis storage: external database will be checked by the provider at startup")
	}
	return nil
}

func (a *App) checkStartedProvider(c Component, prior string) (string, error) {
	id, err := a.diagnosisProbe(a.ContainerName(c))
	if err != nil {
		return "", err
	}
	if prior != "" && !strings.EqualFold(id, prior) {
		return "", fmt.Errorf("refusing to start services against a different diagnosis installation")
	}
	return id, nil
}
