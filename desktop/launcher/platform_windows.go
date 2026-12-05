package main

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unicode/utf16"
	"unsafe"
)

var (
	kernel = syscall.NewLazyDLL("kernel32.dll")
	crypto = syscall.NewLazyDLL("crypt32.dll")
	shell  = syscall.NewLazyDLL("shell32.dll")
	user32 = syscall.NewLazyDLL("user32.dll")
)

type blob struct {
	size uint32
	data *byte
}

func utf16ptr(text string) *uint16 {
	ptr, _ := syscall.UTF16PtrFromString(text)
	return ptr
}

func cryptData(data []byte, decrypt bool) ([]byte, error) {
	if len(data) == 0 {
		return nil, errors.New("no data to protect")
	}
	input := blob{uint32(len(data)), &data[0]}
	destination := blob{}
	call := crypto.NewProc("CryptProtectData")
	if decrypt {
		call = crypto.NewProc("CryptUnprotectData")
	}
	const noUI = 0x1
	result, _, err := call.Call(uintptr(unsafe.Pointer(&input)), 0, 0, 0, 0,
		noUI, uintptr(unsafe.Pointer(&destination)))
	if result == 0 {
		return nil, err
	}
	defer kernel.NewProc("LocalFree").Call(uintptr(unsafe.Pointer(destination.data)))
	return append([]byte(nil), unsafe.Slice(destination.data, destination.size)...), nil
}

func seal(data []byte) ([]byte, error)   { return cryptData(data, false) }
func unseal(data []byte) ([]byte, error) { return cryptData(data, true) }

func replaceFile(from string, to string) error {
	const replaceExistingWriteThrough = 0x9
	res, _, err := kernel.NewProc("MoveFileExW").Call(uintptr(unsafe.Pointer(utf16ptr(from))),
		uintptr(unsafe.Pointer(utf16ptr(to))), replaceExistingWriteThrough)
	if res == 0 {
		return err
	}
	return nil
}

func platformDataDirectory() string {
	if dir := os.Getenv("LOCALAPPDATA"); dir != "" {
		return dir
	}
	dir, _ := os.UserConfigDir()
	return dir
}

func singleInstance() (func(), error) {
	id, _, err := kernel.NewProc("CreateMutexW").Call(0, 1,
		uintptr(unsafe.Pointer(utf16ptr(`Local\AI-Arena-Desktop-Launcher`))))
	if id == 0 {
		return nil, err
	}
	close := func() { _, _, _ = kernel.NewProc("CloseHandle").Call(id) }
	if errors.Is(err, syscall.Errno(183)) {
		close()
		return nil, errors.New("AI Arena Desktop is already running")
	}
	return close, nil
}

type memoryStatus struct {
	length, load                uint32
	physical, physicalAvailable uint64
	page, pageAvailable         uint64
	virtual, virtualAvailable   uint64
	extendedVirtual             uint64
}

func memoryGiB() int {
	status := memoryStatus{}
	status.length = uint32(unsafe.Sizeof(status))
	result, _, _ := kernel.NewProc("GlobalMemoryStatusEx").Call(uintptr(unsafe.Pointer(&status)))
	if result == 0 {
		return 4
	}
	return int(status.physical >> 30)
}

func wsl(ctx context.Context, args ...string) *exec.Cmd {
	root := os.Getenv("SystemRoot")
	if root == "" {
		root = `C:\Windows`
	}
	command := exec.CommandContext(ctx, filepath.Join(root, "System32", "wsl.exe"), args...)
	command.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	return command
}

func decodeWSL(out []byte) string {
	if len(out) < 2 || (out[1] != 0 && !(out[0] == 255 && out[1] == 254)) {
		return strings.TrimPrefix(string(out), "\ufeff")
	}
	data := make([]uint16, 0, len(out)/2)
	for len(out) > 1 {
		data = append(data, binary.LittleEndian.Uint16(out))
		out = out[2:]
	}
	return strings.TrimPrefix(string(utf16.Decode(data)), "\ufeff")
}

func shellExecute(verb, name, arguments string) error {
	res, _, _ := shell.NewProc("ShellExecuteW").Call(0, uintptr(unsafe.Pointer(utf16ptr(verb))),
		uintptr(unsafe.Pointer(utf16ptr(name))), uintptr(unsafe.Pointer(utf16ptr(arguments))), 0, 1)
	if res <= 32 {
		return fmt.Errorf("Windows shell action failed (%d)", res)
	}
	return nil
}

func installRuntime() error {
	return shellExecute("runas", wsl(context.Background()).Path, "--install --no-distribution --web-download")
}

func openWindow(address string) (*exec.Cmd, error) {
	for _, folder := range []string{os.Getenv("ProgramFiles(x86)"), os.Getenv("ProgramFiles"), os.Getenv("LOCALAPPDATA")} {
		if folder == "" {
			continue
		}
		edge := filepath.Join(folder, "Microsoft", "Edge", "Application", "msedge.exe")
		if info, err := os.Stat(edge); err == nil && !info.IsDir() {
			// A dedicated browser profile lets closing the last app window stop the guest.
			profile := filepath.Join(platformDataDirectory(), "AI Arena Desktop", "window")
			cmd := exec.Command(edge, "--app="+address, "--user-data-dir="+profile,
				"--disable-background-mode", "--no-first-run", "--disable-sync")
			if err := cmd.Start(); err == nil {
				return cmd, nil
			}
		}
	}
	return nil, shellExecute("open", address, "")
}

func displayError(message string) {
	_, _, _ = user32.NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(utf16ptr(message))),
		uintptr(unsafe.Pointer(utf16ptr("AI Arena Desktop"))), 0x10)
}
