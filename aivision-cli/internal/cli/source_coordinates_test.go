package cli

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
)

func TestSourceBlueprintRecordsActualCheckoutAtStart(t *testing.T) {
	app, err := buildApp(&globalOpts{file: "../../../deploy/blueprints/aivision-source.yaml", workdir: t.TempDir(), sourceRoot: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	be := *app.BP.Component("be")
	repo := app.RepoDir(be)
	if err := os.MkdirAll(repo, 0755); err != nil {
		t.Fatal(err)
	}
	if err := app.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	check := func(t *testing.T, want string) {
		t.Helper()
		if err := app.RunSteps(be, be.PreStart, app.ComponentVars(be), "prestart"); err != nil {
			t.Fatal(err)
		}
		got, err := os.ReadFile(filepath.Join(app.State.ArtifactDir, "source-checkout"))
		if err != nil || string(got) != want {
			t.Fatalf("checkout record = %q, %v; want %q", got, err, want)
		}
	}
	git := func(args ...string) string {
		t.Helper()
		cmd := exec.Command("git", args...)
		cmd.Dir = repo
		output, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %s: %v", args, output, err)
		}
		return strings.TrimSpace(string(output))
	}
	check(t, "") // Source archive without .git.
	git("init", "-b", "feature/local")
	git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "-c", "core.hooksPath="+t.TempDir(), "commit", "--allow-empty", "-m", "fixture")
	sha := git("rev-parse", "HEAD")
	check(t, "feature/local\n" + sha + "\n")
	t.Run("inherited Git directory", func(t *testing.T) {
		other := filepath.Join(t.TempDir(), "other.git")
		git("init", "--bare", "-b", "other", other)
		t.Setenv("GIT_DIR", other)
		check(t, "feature/local\n" + sha + "\n")
	})
	git("checkout", "--detach", "HEAD")
	check(t, "\n" + sha + "\n")
}

func TestPublicSourceBlueprintCoordinatesAndExplicitForkOverrides(t *testing.T) {
	for _, file := range []string{"../../blueprints/aivision-source.yaml", "../../../deploy/blueprints/aivision-source.yaml"} {
		for _, custom := range []bool{false, true} {
			t.Run(file+map[bool]string{false: "/defaults", true: "/overrides"}[custom], func(t *testing.T) {
				g := &globalOpts{file: file, namespace: "source-coordinates", workdir: t.TempDir()}
				product, signoz, branch := "https://github.com/antgroup/ai-vision.git", "https://github.com/ob-labs/signoz.git", "main"
				if custom {
					product, signoz, branch = "ssh://internal.example/product.git", "https://github.com/example/telemetry.git", "feature/source-test"
					g.vars = varFlags{"AIVISION_REPO=" + product, "SIGNOZ_REPO=" + signoz, "AIVISION_BRANCH=" + branch, "SIGNOZ_BRANCH=" + branch}
				}
				app, err := buildApp(g)
				if err != nil {
					t.Fatal(err)
				}
				count := 0
				for _, component := range app.BP.Components {
					if component.Repo == nil {
						continue
					}
					count++
					want := product
					if component.Name == "signoz-ob" {
						want = signoz
					}
					vars := app.ComponentVars(component)
					if got := blueprint.Expand(component.Repo.URL, vars); got != want {
						t.Errorf("%s clone source = %q, want %q", component.Name, got, want)
					}
					if component.Name != "signoz-ob" && blueprint.Expand(component.Repo.Path, vars) != "ai-vision" {
						t.Errorf("%s must use the public product checkout directory", component.Name)
					}
					if got := blueprint.Expand(component.Repo.Branch, vars); got != branch {
						t.Errorf("%s source branch = %q, want %q", component.Name, got, branch)
					}
				}
				if count != 5 {
					t.Fatalf("resolved %d source components, want the two-repository five-component stack", count)
				}
			})
		}
	}
}
