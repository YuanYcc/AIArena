//go:build !windows

package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
)

func unsupported() error                    { return errors.New("This launcher requires Windows with WSL 2") }
func platformDataDirectory() string         { d, _ := os.UserConfigDir(); return d }
func memoryGiB() int                        { return 8 }
func singleInstance() (func(), error)       { return nil, unsupported() }
func installRuntime() error                 { return unsupported() }
func seal([]byte) ([]byte, error)           { return nil, unsupported() }
func unseal([]byte) ([]byte, error)         { return nil, unsupported() }
func replaceFile(source, dest string) error { return os.Rename(source, dest) }
func wsl(ctx context.Context, args ...string) *exec.Cmd {
	return exec.CommandContext(ctx, "wsl.exe", args...)
}
func decodeWSL(out []byte) string          { return string(out) }
func openWindow(string) (*exec.Cmd, error) { return nil, unsupported() }
func displayError(message string)          { fmt.Fprintln(os.Stderr, message) }
