package runtime

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func (a *App) deferredProbeName() string {
	return a.State.Namespace + "-database-probe"
}

func (a *App) cleanupDeferredProbe() error {
	c := Component{Name: "database-probe", ContainerName: a.deferredProbeName()}
	id, _, err := a.deferredContainer(c)
	if err != nil || id == "" {
		return err
	}
	label, err := a.Docker.Run(a.Ctx, true, "inspect", "--format", `{{index .Config.Labels "io.aivision.component"}}`, id)
	if err != nil || strings.TrimSpace(label) != "database-probe" {
		return fmt.Errorf("refusing to remove a container without the database-probe ownership label")
	}
	if _, err := a.Docker.Run(a.Ctx, true, "stop", "--time", "10", id); err != nil {
		exists, checkErr := a.checkPhysicalOwner("container", a.deferredProbeName())
		if checkErr != nil {
			return checkErr
		}
		if !exists {
			return nil
		}
		return fmt.Errorf("could not stop the owned database probe; retry when Docker is available")
	}
	if _, err := a.Docker.Run(a.Ctx, true, "rm", id); err != nil {
		// --rm can remove the container as soon as it stops.
		exists, checkErr := a.checkPhysicalOwner("container", a.deferredProbeName())
		if checkErr != nil {
			return checkErr
		}
		if exists {
			return fmt.Errorf("could not remove the owned database probe")
		}
	}
	return nil
}

var migrationRevisionPattern = regexp.MustCompile(`(?:Applying\s+([A-Za-z0-9_]+\.[0-9][A-Za-z0-9_]*)|Running upgrade[^\r\n]* -> ([A-Za-z0-9_]+))`)
var terminalEscapePattern = regexp.MustCompile("\x1b\\[[0-9;]*m")

// Retain only structured, allowlisted diagnostics. Raw driver messages may
// contain connection URLs or credentials and never enter state or CLI output.
func bootstrapDiagnostic(stage, output string, secrets []string) *state.InitializationFailure {
	d := &state.InitializationFailure{Stage: stage, Category: "initialization_failed", ManualInspection: true}
	clean := terminalEscapePattern.ReplaceAllString(output, "")
	revisions := migrationRevisionPattern.FindAllStringSubmatch(clean, -1)
	if strings.Contains(stage, "migration") && len(revisions) > 0 {
		candidate := revisions[len(revisions)-1][1] + revisions[len(revisions)-1][2]
		safe := true
		for _, secret := range secrets {
			if secret != "" && strings.Contains(candidate, secret) {
				safe = false
			}
		}
		if safe {
			d.Revision = candidate
		}
	}
	lower := strings.ToLower(clean)
	switch {
	case strings.Contains(lower, "1050") || strings.Contains(lower, "1060") || strings.Contains(lower, "1061") || strings.Contains(lower, "already exists") || strings.Contains(lower, "duplicate column"):
		d.Category = "schema_conflict"
	case strings.Contains(lower, "1045"):
		d.Category = "authentication_rejected"
	case strings.Contains(lower, "1044") || strings.Contains(lower, "1142") || strings.Contains(lower, "permission denied"):
		d.Category = "permission_denied"
	case strings.Contains(lower, "timeout") || strings.Contains(lower, "timed out"):
		d.Category = "timeout"
	case strings.Contains(lower, "operationalerror"):
		d.Category = "database_operational_error"
	case strings.Contains(lower, "programmingerror"):
		d.Category = "database_programming_error"
	}
	return d
}

func (a *App) persistBootstrapFailure() error {
	role := a.bootstrapFailureRole
	if role == "" {
		return fmt.Errorf("bootstrap failure stage is unavailable; containers retained")
	}
	c := a.BP.Component(role)
	if c == nil {
		return fmt.Errorf("bootstrap failure component is missing; containers retained")
	}
	id, _, err := a.deferredContainer(*c)
	if err != nil {
		return err
	}
	output := ""
	if id != "" {
		output, err = a.Docker.Run(a.Ctx, true, "logs", "--tail", "300", id)
		if err != nil {
			return fmt.Errorf("could not capture initialization diagnostic; containers retained")
		}
	}
	secrets := []string{}
	for key, value := range a.Vars {
		if isSecretKey(key) {
			secrets = append(secrets, value)
		}
	}
	a.Deferred.Failure = bootstrapDiagnostic(role+"/"+a.bootstrapFailureStage, output, secrets)
	a.Deferred.Phase = state.DBInitFailed
	if err := a.State.SaveDeferred(a.Deferred); err != nil {
		return fmt.Errorf("could not persist initialization diagnostic; containers retained: %w", err)
	}
	d := a.Deferred.Failure
	a.Log.Err("Initialization failed: stage=%s revision=%s category=%s. Inspect the retained database schema before retrying.", d.Stage, d.Revision, d.Category)
	return nil
}
