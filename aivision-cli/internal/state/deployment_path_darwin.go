package state

import (
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unicode/utf8"
	"unsafe"
)

// _PC_CASE_SENSITIVE from Darwin's sys/unistd.h.
const pathconfCaseSensitive = 11

// Use each existing parent volume's lookup rules, then apply those rules to
// any missing descendants. Inspect the filesystem spelling of existing names
// first, including Unicode aliases that a simple lower-case conversion misses.
func driverLockPathKey(path string) (string, error) {
	if path == "/" {
		return path, nil
	}
	actual, key := "/", "/"
	missing := false
	var caseSensitive bool
	for _, name := range strings.Split(strings.TrimPrefix(path, "/"), "/") {
		if !missing {
			value, err := syscall.Pathconf(actual, pathconfCaseSensitive)
			if err != nil {
				return "", fmt.Errorf("read filesystem case sensitivity for %s: %w", actual, err)
			}
			if value != 0 && value != 1 {
				return "", fmt.Errorf("unknown filesystem case sensitivity for %s", actual)
			}
			caseSensitive = value == 1
			spelling, err := deploymentEntrySpelling(actual, name)
			if err != nil && !os.IsNotExist(err) {
				return "", err
			}
			missing = os.IsNotExist(err)
			if !missing {
				name = spelling
			}
		}
		if missing && len(name) != utf8.RuneCountInString(name) {
			return "", fmt.Errorf("create the directory first to resolve its filesystem spelling: %s", filepath.Join(actual, name))
		}
		actual = filepath.Join(actual, name)
		if !caseSensitive && len(name) == utf8.RuneCountInString(name) {
			name = strings.ToLower(name)
		}
		key = filepath.Join(key, name)
	}
	return key, nil
}

func deploymentEntrySpelling(parent, name string) (string, error) {
	path := filepath.Join(parent, name)
	info, err := os.Lstat(path)
	if err != nil {
		return "", err
	}
	if info.Mode()&os.ModeSymlink != 0 {
		return "", fmt.Errorf("deployment path changed to a symbolic link: %s", path)
	}

	// Darwin's getattrlist returns ATTR_CMN_NAME for the individual entry and
	// requires path lookup instead of a directory listing. Keep this usable
	// in the CLI's CGO_ENABLED=0 builds.
	const (
		attrCmnName   = 1
		fsoptNoFollow = 1
		nameRef       = 4 // attrreference begins just after the result length
		fixedSize     = nameRef + 8
	)
	attrs := struct {
		count                                 uint16
		_                                     uint16
		common, volume, directory, file, fork uint32
	}{count: 5, common: attrCmnName}
	pathPtr, err := syscall.BytePtrFromString(path)
	if err != nil {
		return "", err
	}
	var result [fixedSize + 1024]byte
	_, _, errno := syscall.Syscall6(syscall.SYS_GETATTRLIST, uintptr(unsafe.Pointer(pathPtr)),
		uintptr(unsafe.Pointer(&attrs)), uintptr(unsafe.Pointer(&result[0])), uintptr(len(result)), fsoptNoFollow, 0)
	if errno != 0 {
		return "", fmt.Errorf("read filesystem spelling for %s: %w", path, errno)
	}

	total := int(binary.NativeEndian.Uint32(result[:4]))
	start := nameRef + int(int32(binary.NativeEndian.Uint32(result[nameRef:])))
	length := int(binary.NativeEndian.Uint32(result[nameRef+4:]))
	if total < fixedSize || total > len(result) || start < fixedSize || start >= total ||
		length < 2 || length > total-start || result[start+length-1] != 0 {
		return "", fmt.Errorf("invalid filesystem spelling for %s", path)
	}
	spelling := string(result[start : start+length-1])
	if spelling == "." || spelling == ".." || strings.ContainsAny(spelling, "/\x00") {
		return "", fmt.Errorf("invalid filesystem spelling for %s", path)
	}
	actual, err := os.Lstat(filepath.Join(parent, spelling))
	if err != nil || !os.SameFile(info, actual) {
		return "", fmt.Errorf("filesystem spelling changed for %s", path)
	}
	return spelling, nil
}
