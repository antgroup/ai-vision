//go:build !darwin

package state

func driverLockPathKey(path string) (string, error) {
	return path, nil
}
