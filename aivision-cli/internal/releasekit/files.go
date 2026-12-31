//go:build !windows

// Package releasekit verifies the same publisher assets for release prepare
// and for upgrades using an unstripped local release.
package releasekit

import (
	"archive/tar"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"syscall"
	"time"
)

const Repository = "antgroup/ai-vision"

func Archive(system, arch string) (string, error) {
	if arch == "amd64" {
		arch = "x64"
	}
	if (system != "linux" && system != "darwin") || (arch != "x64" && arch != "arm64") {
		return "", fmt.Errorf("no release CLI archive for %s/%s", system, arch)
	}
	return "aiv-" + system + "-" + arch + ".tar.gz", nil
}

func VerifyCLIVersion(ctx context.Context, binary, version string, timeout time.Duration) error {
	// The staged CLI runs gauge and cast before permanent installation.
	// Check its own report against the already verified release manifest.
	localTimeout := errors.New("staged CLI version check timed out")
	versionCtx, stop := context.WithTimeoutCause(ctx, timeout, localTimeout)
	defer stop()
	cmd := exec.CommandContext(versionCtx, binary, "--version")
	cmd.WaitDelay = time.Second
	started := time.Now()
	report, err := cmd.Output()
	// Check the deadline first. CommandContext may itself have killed the child.
	if ctxErr := versionCtx.Err(); ctxErr != nil {
		if context.Cause(versionCtx) == localTimeout {
			return fmt.Errorf("verify staged CLI version: --version timed out after %s (%w). No upgrade kit was published. Check host load before retrying", timeout, ctxErr)
		}
		if errors.Is(ctxErr, context.DeadlineExceeded) {
			return fmt.Errorf("verify staged CLI version: release preparation timed out (%w). No upgrade kit was published. Check release download times before retrying", ctxErr)
		}
		return fmt.Errorf("verify staged CLI version: %w", ctxErr)
	}
	if err != nil {
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) {
			if status, ok := exitErr.Sys().(syscall.WaitStatus); ok && status.Signaled() {
				failed := time.Now()
				return fmt.Errorf("verify staged CLI version: %w (pid=%d, signal=%d, version=%s, failed_at=%s, elapsed=%s). No upgrade kit was published. Check the %s/%s host logs and execution policy before retrying",
					err, exitErr.Pid(), status.Signal(), version, failed.UTC().Format(time.RFC3339), failed.Sub(started).Round(time.Millisecond), runtime.GOOS, runtime.GOARCH)
			}
		}
		return fmt.Errorf("verify staged CLI version: %w", err)
	}
	if strings.TrimSuffix(string(report), "\n") != "aiv "+version {
		return fmt.Errorf("staged CLI does not report aiv %s", version)
	}
	return nil
}

func Checksum(list []byte, name string) (string, error) {
	var result string
	for _, line := range strings.Split(string(list), "\n") {
		row := strings.Fields(line)
		if len(row) != 2 || row[1] != name {
			continue
		}
		decoded, err := hex.DecodeString(row[0])
		if result != "" || err != nil || len(decoded) != sha256.Size {
			return "", fmt.Errorf("invalid or duplicate SHA-256 for %s", name)
		}
		result = strings.ToLower(row[0])
	}
	if result == "" {
		return "", fmt.Errorf("missing SHA-256 for %s", name)
	}
	return result, nil
}

func VerifyManifest(path, tag, version string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var manifest struct {
		Repository string `json:"source_repository"`
		Tag        string `json:"release_tag"`
		Version    string `json:"product_version"`
	}
	if err := json.Unmarshal(data, &manifest); err != nil {
		return fmt.Errorf("read release manifest: %w", err)
	}
	if manifest.Repository != Repository || manifest.Tag != tag || manifest.Version != version {
		return fmt.Errorf("release manifest does not identify %s at %s", Repository, tag)
	}
	return nil
}

func ExtractBinary(archive, destination string, digest io.Writer) error {
	file, err := os.Open(archive)
	if err != nil {
		return err
	}
	defer file.Close()
	gz, err := gzip.NewReader(file)
	if err != nil {
		return err
	}
	defer gz.Close()
	files := tar.NewReader(io.LimitReader(gz, 128<<20))
	found := false
	for {
		header, err := files.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return err
		}
		if header.Name != "aiv" {
			continue
		}
		if found || header.Typeflag != tar.TypeReg || header.Size < 1 || header.Size > 128<<20 {
			return errors.New("archive must contain one regular aiv executable")
		}
		f, err := os.OpenFile(destination, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0700)
		if err != nil {
			return err
		}
		_, err = io.Copy(io.MultiWriter(f, digest), files)
		if err := errors.Join(err, f.Close()); err != nil {
			return err
		}
		found = true
	}
	if !found {
		return errors.New("archive has no aiv executable")
	}
	return nil
}
