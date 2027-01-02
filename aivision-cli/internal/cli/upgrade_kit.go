//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const upgradeProtocol = "docker-ce-offline-v1"
const upgradeArchive = "aiv-linux-x64.tar.gz"
const upgradeVars = "release-images.vars.yaml"

var upgradeMembers = []string{"SHA256SUMS", "release-manifest.json", upgradeVars, upgradeArchive}

type upgradeBuild struct {
	Schema           int    `json:"schema_version"`
	Component        string `json:"component"`
	Version          string `json:"product_version"`
	ComponentVersion string `json:"component_version"`
	Source           string `json:"source_sha"`
	Build            string `json:"build_id"`
	Channel          string `json:"target_channel"`
	BuiltAt          string `json:"built_at"`
	Dirty            *bool  `json:"dirty"`
}

type upgradeRelease struct {
	Version    string                  `json:"product_version"`
	Tag        string                  `json:"release_tag"`
	Source     string                  `json:"source_sha"`
	Build      string                  `json:"build_id"`
	Channel    string                  `json:"channel"`
	Repository string                  `json:"source_repository"`
	Databases  map[string]string       `json:"databases"`
	Images     map[string]string       `json:"images"`
	Components map[string]upgradeBuild `json:"component_builds"`
}
type upgradeKit struct {
	release        upgradeRelease
	overlay        map[string]string
	binary, digest string
}

func upgradeDigest(path string) (string, error) {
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

var (
	sourceSHA      = regexp.MustCompile("^[0-9a-f]{40}$")
	releaseAttempt = regexp.MustCompile("^[1-9][0-9]*[.][1-9][0-9]*$")
	upgradeVersion = regexp.MustCompile(`^([1-9][0-9]*[.]|0[.](9|[1-9][0-9]+)[.])`)
)

func (r upgradeRelease) valid() bool {
	if r.Repository != officialReleaseRepository || r.Tag != "v"+r.Version || !versionedReleaseTag.MatchString(r.Tag) ||
		!sourceSHA.MatchString(r.Source) || !releaseAttempt.MatchString(r.Build) || len(r.Images) != 5 ||
		len(r.Components) != 4 || !strings.HasPrefix(r.Databases["oceanbase"], "oceanbase/oceanbase-ce@sha256:") ||
		!pinnedImage.MatchString(r.Databases["oceanbase"]) {
		return false
	}
	channel := "stable"
	if _, suffix, found := strings.Cut(r.Version, "-"); found {
		switch {
		case strings.HasPrefix(suffix, "rc."):
			channel = "rc"
		case dailyReleaseSuffix.MatchString("-" + suffix):
			channel = "daily"
		default:
			return false
		}
	}
	// 发布流水线允许复用旧的组件构建，产品版本与组件版本分别核验。
	for _, name := range []string{"aivision-be", "aivision-fe", "antcollector-gw", "agentlens"} {
		b := r.Components[name]
		_, err := time.Parse(time.RFC3339, b.BuiltAt)
		if err != nil || b.Schema != 1 || b.Component != name || !versionedReleaseTag.MatchString(b.Version) ||
			!sourceSHA.MatchString(b.Source) || !releaseAttempt.MatchString(b.Build) || b.Dirty == nil || *b.Dirty || b.Channel == "" {
			return false
		}
	}
	return channel == r.Channel
}

// 所有后续操作只读校验过的私有副本，禁止重新打开来源不明的同名文件。
func stageUpgrade(directory, stage string) (upgradeKit, error) {
	var kit upgradeKit
	var list []byte
	for _, name := range upgradeMembers {
		path := filepath.Join(directory, name)
		info, err := os.Lstat(path)
		limit := int64(2 << 20)
		if name == upgradeArchive {
			limit = 128 << 20
		}
		if err != nil || !info.Mode().IsRegular() || info.Size() < 1 || info.Size() > limit {
			return kit, fmt.Errorf("missing or invalid bundle member %s", name)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return kit, err
		}
		if name == "SHA256SUMS" {
			list = data
			if err := os.WriteFile(filepath.Join(stage, name), data, 0600); err != nil {
				return kit, err
			}
			continue
		}
		digest, err := releaseChecksum(list, name)
		if err != nil || digest != fmt.Sprintf("%x", sha256.Sum256(data)) {
			return kit, fmt.Errorf("checksum mismatch for %s", name)
		}
		if err := os.WriteFile(filepath.Join(stage, name), data, 0600); err != nil {
			return kit, err
		}
		if name == "release-manifest.json" {
			r := &kit.release
			if json.Unmarshal(data, r) != nil || !r.valid() || !upgradeVersion.MatchString(r.Version) {
				return kit, errors.New("expected a matching upgrade-capable release from v0.9.0 onwards")
			}
		}
		if name == upgradeVars {
			vars, err := readUpgradeVars(name, data)
			if err != nil || len(vars) != 8 || vars["OB_BACKEND"] != "oceanbase" || vars["OB_IMAGE"] == "" || vars["OB_IMAGE"] != kit.release.Databases["oceanbase"] {
				return kit, errors.New("expected the release OceanBase CE configuration")
			}
		}
	}
	if _, err := writeUpgradeVars(stage, upgradeVars, ""); err != nil {
		return kit, err
	}
	overlay, err := loadVarsFile(filepath.Join(stage, "upgrade.vars.yaml"))
	if err != nil || len(overlay) != 6 {
		return kit, errors.New("invalid release overlay")
	}
	kit.overlay = overlay
	kit.binary = filepath.Join(stage, "aiv")
	h := sha256.New()
	if err := extractReleaseBinary(filepath.Join(stage, upgradeArchive), kit.binary, h); err != nil {
		return kit, err
	}
	kit.digest = hex.EncodeToString(h.Sum(nil))
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := verifyStagedCLIVersion(ctx, kit.binary, kit.release.Version, 15*time.Second); err != nil {
		return kit, err
	}
	status, err := exec.CommandContext(ctx, kit.binary, "upgrade", "--capabilities").Output()
	if err != nil || strings.TrimSpace(string(status)) != upgradeProtocol {
		return kit, errors.New("target CLI lacks the required offline upgrade capability")
	}
	return kit, nil
}

// 原始设置与校验过的发布包隔离保存，升级后也能检查同一批恢复输入。
func (kit upgradeKit) preserve(dir, settings string) (string, error) {
	if err := os.Mkdir(dir, 0700); err != nil && !os.IsExist(err) {
		return "", err
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 {
		return "", errors.New("expected a private upgrade directory")
	}
	inputs, err := os.MkdirTemp(dir, "inputs-")
	if err != nil {
		return "", err
	}
	for _, name := range append(upgradeMembers, "original-vars.json") {
		src := filepath.Join(filepath.Dir(kit.binary), name)
		if name == "original-vars.json" {
			src = settings
		}
		data, err := os.ReadFile(src)
		if err != nil {
			os.RemoveAll(inputs)
			return "", err
		}
		if err := os.WriteFile(filepath.Join(inputs, name), data, 0600); err != nil {
			os.RemoveAll(inputs)
			return "", err
		}
	}
	return inputs, nil
}

func (kit upgradeKit) install(path string) error {
	script := strings.NewReplacer("@VERSION@", kit.release.Version, "@SHA256@", kit.digest).Replace(preparedInstaller)
	file := filepath.Join(filepath.Dir(kit.binary), "install-prepared-cli.sh")
	if err := os.WriteFile(file, []byte(script), 0600); err != nil {
		return err
	}
	cmd := exec.Command("sh", file, path)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		return err
	}
	if digest, err := upgradeDigest(path); err != nil || digest != kit.digest {
		return errors.New("permanent CLI digest mismatch")
	}
	return nil
}
