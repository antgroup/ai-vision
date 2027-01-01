//go:build !windows

package upgrade

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"github.com/antgroup/ai-vision/aivision-cli/internal/runner"
)

type config struct {
	Image                string
	Labels               map[string]string
	Env, Entrypoint, Cmd []string
}

type image struct {
	ID, OS, Architecture, Variant string
	RepoDigests                   []string
	Config                        *config
}

var imageID = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
var imagePin = regexp.MustCompile(`^[a-z0-9][a-zA-Z0-9._/:-]*@sha256:[0-9a-f]{64}$`)

var absent = errors.New("Docker resource absent")

// Only explicit absence is recoverable. Never return inspect output, including
// daemon diagnostics, because container configurations carry credentials.
func inspect[T any](a *runtime.App, kind, ref string) (*T, error) {
	ctx, cancel := context.WithTimeout(a.Ctx, 30*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, a.Docker.Bin, kind, "inspect", ref).Output()
	var exit *exec.ExitError
	if errors.As(err, &exit) && exit.ExitCode() == 1 {
		msg := strings.TrimSpace(string(exit.Stderr))
		if kind == "container" && runner.DockerContainerMissing(msg, ref) ||
			kind == "image" && strings.HasSuffix(msg, "No such image: "+ref) {
			return nil, absent
		}
	}
	var rows []*T
	if err != nil || json.Unmarshal(out, &rows) != nil || len(rows) != 1 || rows[0] == nil {
		return nil, fmt.Errorf("could not inspect Docker %s", kind)
	}
	return rows[0], nil
}

func platform(name string) string {
	switch name {
	case "linux/amd64/v1":
		return "linux/amd64"
	case "linux/arm64/v8":
		return "linux/arm64"
	}
	return name
}

func activePlatform(a *runtime.App) (string, error) {
	name := os.Getenv("DOCKER_DEFAULT_PLATFORM")
	if name == "" {
		out, err := a.Docker.Run(a.Ctx, true, "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
		if err != nil {
			return "", errors.New("cannot resolve the Docker server platform")
		}
		name = out
	}
	name = platform(name)
	if name != "linux/amd64" && name != "linux/arm64" {
		return "", errors.New("expected a Linux Docker engine on amd64 or arm64")
	}
	return name, nil
}

func repository(ref string) string {
	name, _, _ := strings.Cut(ref, "@")
	name = strings.TrimPrefix(strings.TrimPrefix(name, "index.docker.io/"), "docker.io/")
	if i := strings.LastIndexByte(name, ':'); i > strings.LastIndexByte(name, '/') {
		name = name[:i]
	}
	if !strings.Contains(name, "/") {
		name = "library/" + name
	}
	return name
}

func (o *operation) localImage(ref string) (*image, error) {
	img, err := inspect[image](o.app, "image", ref)
	if err != nil {
		return nil, err
	}
	p := img.OS + "/" + img.Architecture
	if img.Variant != "" {
		p += "/" + img.Variant
	}
	_, digest, _ := strings.Cut(ref, "@")
	hasDigest := slices.ContainsFunc(img.RepoDigests, func(pin string) bool {
		return strings.HasSuffix(pin, "@"+digest) && repository(pin) == repository(ref)
	})
	if !imagePin.MatchString(ref) || !hasDigest || !imageID.MatchString(img.ID) || platform(p) != o.platform || img.Config == nil {
		return nil, errors.New("local image digest or platform mismatch")
	}
	return img, nil
}

// Resolve tags against the running image ID, never against today's tag. A
// retry with the container temporarily absent still needs this exact local ID.
func (o *operation) pinDatabase() error {
	r, a := o.record, o.app
	saved := a.Vars["OB_IMAGE"]
	if r.Stage == "" {
		db, err := inspect[container](a, "container", r.OriginalMeta.Containers["oceanbase"])
		if err != nil || !db.State.Running || !imageID.MatchString(db.Image) || db.Config.Image != saved {
			return errors.New("running OceanBase image differs from the saved deployment")
		}
		r.DatabaseID = db.Image
		r.Database = saved
		if !imagePin.MatchString(saved) {
			img, err := inspect[image](a, "image", db.Image)
			if err != nil || img.ID != db.Image {
				return errors.New("cannot identify the running OceanBase image")
			}
			var matches []string
			for _, pin := range img.RepoDigests {
				if repository(pin) == repository(saved) && imagePin.MatchString(pin) {
					matches = append(matches, pin)
				}
			}
			if len(matches) != 1 {
				return errors.New("expected one immutable digest for the running OceanBase image")
			}
			r.Database = matches[0]
		}
	}
	if !imagePin.MatchString(r.Database) || repository(r.Database) != repository(saved) || imagePin.MatchString(saved) && saved != r.Database {
		return errors.New("OceanBase pin differs from the original deployment")
	}
	img, err := o.localImage(r.Database)
	if err != nil || img.ID != r.DatabaseID {
		return errors.New("the original OceanBase digest must resolve locally to the running database image on the active Docker platform")
	}
	a.Vars["OB_IMAGE"] = r.Database
	setPin(a.Overrides, "OB_IMAGE", r.Database)
	return nil
}

// Check the same labels as scripts/ci/release_image.py. Reused service
// images retain their own versions. SigNoz is identified by the exact
// upstream digest pinned by the manifest's data_backend_mirror.
func (img *image) matchesBuild(m *releasekit.Manifest, role components.Component) bool {
	if role.ID == "data-backend" {
		return m.Mirror["mirror_ref"] == m.Images[role.DockerName]
	}
	build := m.Builds[role.DockerName]
	labels := img.Config.Labels
	return labels["org.opencontainers.image.version"] == build.Version &&
		labels["org.opencontainers.image.revision"] == build.Source &&
		labels["io.aivision.build-id"] == build.ID
}

// A read-only inspection never pulls. At apply time cache only missing service
// digests, then re-inspect the exact platform and image defaults before stop.
func (o *operation) prepareImages(pull bool) error {
	a := o.app
	var missing []error
	for _, role := range components.All() {
		if role.ID == "database" {
			continue
		}
		ref := o.kit.Manifest.Images[role.DockerName]
		img, err := o.localImage(ref)
		if errors.Is(err, absent) && pull {
			if _, err := a.Docker.Run(a.Ctx, true, "pull", "--platform", o.platform, ref); err != nil {
				return fmt.Errorf("could not pull the pinned %s image before shutdown", role.ID)
			}
			img, err = o.localImage(ref)
		}
		if errors.Is(err, absent) {
			missing = append(missing, fmt.Errorf("%s image unavailable; run docker pull --platform %s %s", role.ID, o.platform, ref))
			continue
		}
		if err != nil {
			return fmt.Errorf("%s image unavailable: %w", role.ID, err)
		}
		if !img.matchesBuild(o.kit.Manifest, role) {
			return fmt.Errorf("target %s image build differs from the release manifest", role.ID)
		}
		c := a.BP.Component(role.LegacyName)
		if err := o.checkConfig(*c, *img.Config, true); err != nil {
			return fmt.Errorf("target %s image: %w", role.ID, err)
		}
	}
	return errors.Join(missing...)
}
