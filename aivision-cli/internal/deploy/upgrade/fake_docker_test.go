//go:build !windows

package upgrade

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// Exercise the compiled CLI, including its shell hooks, through a private
// PATH entry. The fixture persists only in the test's temporary directory.
func TestMain(m *testing.M) {
	if filepath.Base(os.Args[0]) == "docker" && os.Getenv("TEST_DOCKER_STATE") != "" {
		fakeDocker(os.Args[1:])
		return
	}
	os.Exit(m.Run())
}

type dockerFixture struct {
	Labels     map[string]map[string]string
	Containers map[string]*fixtureContainer
	Cached     string
	Events     []string
}

type fixtureContainer struct {
	container
	StartedAt string
}

func (d *dockerFixture) save(path string) {
	raw, err := json.Marshal(d)
	if err != nil {
		panic(err)
	}
	if err := os.WriteFile(path, raw, 0600); err != nil {
		panic(err)
	}
}

func loadDocker(path string) dockerFixture {
	var d dockerFixture
	b, err := os.ReadFile(path)
	if err != nil {
		panic(err)
	}
	if err := json.Unmarshal(b, &d); err != nil {
		panic(err)
	}
	return d
}

func fakeImage(ref string) image {
	cfg := &config{}
	switch {
	case strings.Contains(ref, "/backend@"):
		cfg.Entrypoint = []string{"/usr/local/bin/docker-entrypoint.sh"}
	case strings.Contains(ref, "/diagnosis@"):
		cfg.Entrypoint = []string{"/usr/local/bin/agentlens-entrypoint"}
	case strings.Contains(ref, "/data-backend@"):
		cfg.Entrypoint = []string{"/app/signoz"}
		cfg.Cmd = []string{"server"}
	}
	return image{ID: fmt.Sprintf("sha256:%x", sha256.Sum256([]byte(ref))), OS: "linux", Architecture: "amd64", RepoDigests: []string{ref}, Config: cfg}
}

func fixtureRun(args []string) *fixtureContainer {
	c := &fixtureContainer{StartedAt: time.Now().UTC().Format(time.RFC3339Nano)}
	c.ID = fmt.Sprintf("%x", sha256.Sum256([]byte(c.StartedAt)))
	c.State.Status, c.State.Running = "running", true
	c.Config.Labels = map[string]string{}
	c.HostConfig.PortBindings = portBindings{}
	for i, arg := range args {
		switch arg {
		case "--name":
			c.Name = "/" + args[i+1]
		case "--network":
			c.HostConfig.NetworkMode = args[i+1]
			c.NetworkSettings.Networks = map[string]any{args[i+1]: struct{}{}}
		case "--label":
			key, value, _ := strings.Cut(args[i+1], "=")
			c.Config.Labels[key] = value
		case "-p":
			p := strings.Split(args[i+1], ":")
			c.HostConfig.PortBindings[p[2]+"/tcp"] = []struct{ HostIP, HostPort string }{{p[0], p[1]}}
		case "-e":
			env := args[i+1]
			if !strings.Contains(env, "=") {
				env += "=" + os.Getenv(env)
			}
			c.Config.Env = append(c.Config.Env, env)
		case "-v", "--mount":
			kind, source, dest := "volume", "", ""
			if arg == "-v" {
				source, dest, _ = strings.Cut(args[i+1], ":")
			} else {
				kind = "bind"
				for _, spec := range strings.Split(args[i+1], ",") {
					if v, ok := strings.CutPrefix(spec, "source="); ok {
						source = v
					}
					if v, ok := strings.CutPrefix(spec, "target="); ok {
						dest = v
					}
				}
			}
			c.Mounts = append(c.Mounts, struct {
				Type, Source, Destination, Name string
				RW                              bool
			}{kind, source, dest, source, true})
		}
		if imagePin.MatchString(arg) {
			img := fakeImage(arg)
			c.Image, c.Config.Image = img.ID, arg
			c.Config.Cmd, c.Config.Entrypoint = img.Config.Cmd, img.Config.Entrypoint
		}
	}
	c.NetworkSettings.Ports = c.HostConfig.PortBindings
	return c
}

func fakeDocker(args []string) {
	path := os.Getenv("TEST_DOCKER_STATE")
	d := loadDocker(path)
	last := args[len(args)-1]
	missing := func(kind string) {
		fmt.Fprintln(os.Stderr, "Error: No such "+kind+": "+last)
		os.Exit(1)
	}
	c := d.Containers[last]
	for _, other := range d.Containers {
		if other.ID == last {
			c = other
		}
	}
	out := json.NewEncoder(os.Stdout)
	switch args[0] {
	case "version":
		if strings.Contains(last, ".Server.Os") {
			fmt.Println("linux/amd64")
		} else {
			fmt.Println("29.0.0")
		}
	case "image":
		if last == os.Getenv("TEST_MISSING_IMAGE") && last != d.Cached {
			missing("image")
		}
		img := fakeImage(last)
		img.Config.Labels = d.Labels[last]
		out.Encode([]image{img})
	case "network":
		fmt.Println("[{}]")
	case "volume":
		out.Encode([]map[string]string{{"Name": last}})
	case "container":
		if args[1] == "ls" {
			for _, item := range d.Containers {
				if strings.Contains(last, ".Label") {
					fmt.Println(item.Config.Labels["aivision.forge.namespace"])
				} else {
					fmt.Println(strings.TrimPrefix(item.Name, "/"))
				}
			}
		} else if c == nil {
			missing("container")
		} else if slices.Contains(args, "-f") {
			fmt.Println(c.State.Status)
		} else {
			out.Encode([]*fixtureContainer{c})
		}
	case "inspect":
		if c == nil {
			missing("container")
		}
		switch {
		case strings.Contains(args[2], ".Config.Labels"):
			fmt.Println("ce-v1")
		case strings.Contains(args[2], ".State"):
			out.Encode(c)
		default:
			fmt.Println(c.ID)
		}
	case "exec":
		if last == "--print-org" {
			fmt.Println("fixture-organization")
		}
	case "pull":
		if os.Getenv("TEST_LOCAL_ONLY") != "" {
			if last != os.Getenv("TEST_ALLOW_PULL") || d.Cached != "" || slices.Contains(d.Events, "kill aivision-fe") {
				os.Exit(1)
			}
			d.Cached = last
		}
		d.Events = append(d.Events, "pull")
		d.save(path)
	case "run":
		item := fixtureRun(args)
		if os.Getenv("TEST_LOCAL_ONLY") != "" && !slices.Contains(args, "--pull=never") {
			os.Exit(2)
		}
		name := strings.TrimPrefix(item.Name, "/")
		if name == os.Getenv("TEST_FAIL_START") {
			os.Exit(1)
		}
		if key := os.Getenv("TEST_DROP_BACKEND_SETTING"); key != "" && name == "aivision-be" {
			item.Config.Env = slices.DeleteFunc(item.Config.Env, func(row string) bool {
				return strings.HasPrefix(row, key+"=")
			})
		}
		d.Containers[name] = item
		d.Events = append(d.Events, "start "+name)
		d.save(path)
	case "kill", "stop", "rm":
		if c == nil {
			missing("container")
		}
		name := strings.TrimPrefix(c.Name, "/")
		if args[0] == "rm" {
			delete(d.Containers, name)
		} else {
			c.State.Status, c.State.Running = "exited", false
			if args[0] == "kill" && name == os.Getenv("TEST_FAIL_STOP") {
				c.State.OOMKilled = true
			}
		}
		d.Events = append(d.Events, args[0]+" "+name)
		d.save(path)
	default:
		fmt.Fprintln(os.Stderr, "unsupported fixture operation", args[0])
		os.Exit(2)
	}
}
