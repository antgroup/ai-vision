//go:build !windows

package cli

import (
	"fmt"
	"net"
	"regexp"
	"strconv"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func lockDeployment(g *globalOpts) (func(), error) {
	bp, _, err := resolveBlueprint(g.file)
	if err != nil {
		return nil, err
	}
	if g.namespace != "" {
		bp.Metadata.Namespace = g.namespace
	}
	if err := blueprint.ValidateNamespace(bp.Metadata.Namespace); err != nil {
		return nil, err
	}
	if g.workdir != "" {
		bp.Config.Workdir = g.workdir
	}
	return state.NewState(bp.Config.Workdir, bp.Metadata.Namespace).AcquireDeploymentLock()
}

func (g *globalOpts) hasOBFlags() bool {
	return g.obHost != "" || g.obPort != "" || g.obTenant != "" || g.obUser != "" ||
		g.obPasswordFile != "" || g.obPasswordEnv != ""
}

var databaseAccount = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)
var databaseHostname = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]*$`)

func (g *globalOpts) deferredCredentials() (*state.DatabaseTarget, map[string]string, error) {
	host := strings.ToLower(strings.TrimSpace(g.obHost))
	if !databaseHostname.MatchString(host) && net.ParseIP(host).To4() == nil {
		return nil, nil, fmt.Errorf("supply --ob-host with a Docker-reachable hostname or IPv4 address")
	}
	if !databaseAccount.MatchString(g.obTenant) {
		return nil, nil, fmt.Errorf("supply --ob-tenant using letters, digits, underscores or hyphens")
	}
	port := g.obPort
	if port == "" {
		port = "2881"
	}
	n, err := strconv.Atoi(port)
	if err != nil || n < 1 || n > 65535 {
		return nil, nil, fmt.Errorf("invalid --ob-port")
	}
	user := g.obUser
	if user == "" {
		user = "root"
	}
	user = strings.TrimSuffix(user, "@"+g.obTenant)
	if !databaseAccount.MatchString(user) {
		return nil, nil, fmt.Errorf("supply --ob-user as an account in the selected tenant")
	}
	vars, err := g.externalOBVars()
	if err != nil {
		return nil, nil, err
	}
	if !databaseAccount.MatchString(vars["OB_TENANT_PASSWORD"]) {
		return nil, nil, fmt.Errorf("supply a nonempty database password via --ob-password-env or --ob-password-file using letters, digits, underscores or hyphens")
	}
	port = strconv.Itoa(n)
	vars["OB_HOST"], vars["OB_HOST_LOCAL"] = host, host
	vars["OB_HOST_PORT"], vars["OB_PORT_LOCAL"] = port, port
	vars["OB_USER"] = user + "@" + g.obTenant
	return &state.DatabaseTarget{Host: host, Port: port, Tenant: g.obTenant}, vars, nil
}

func runDeferredCast(app *runtime.App, g *globalOpts) error {
	if g.deferDB {
		return app.PrepareDeferredDatabase()
	}
	if app.Deferred == nil {
		return fmt.Errorf("no pending deployment; first run aiv cast --defer-db")
	}
	if app.Deferred.DatabaseInitialized() {
		if g.hasOBFlags() {
			return fmt.Errorf("database initialization is already complete; run aiv cast without database flags to start services")
		}
		return app.StartDeferredServices()
	}
	if !g.configureDB {
		return fmt.Errorf("Database configuration required (%s); run aiv cast --configure-db", app.Deferred.Phase)
	}
	target := &state.DatabaseTarget{
		Host: app.Vars["OB_HOST"], Port: app.Vars["OB_HOST_PORT"], Tenant: app.Vars["OB_TENANT"],
	}
	return app.ConfigureDeferredDatabase(target)
}
