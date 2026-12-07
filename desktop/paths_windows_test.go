//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"golang.org/x/sys/windows"
)

func TestWorkspaceSelection(t *testing.T) {
	t.Setenv("NEGO_WORKSPACE", "")
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	want, err := resolvePath(filepath.Dir(executable))
	if err != nil {
		t.Fatal(err)
	}
	actual, err := resolveWorkspace("")
	if err != nil || actual != want {
		t.Fatalf("default workspace = %q, %v; want %q", actual, err, want)
	}
	root := t.TempDir()
	environment := filepath.Join(root, "环境 workspace")
	explicit := filepath.Join(root, "explicit")
	for _, directory := range []string{environment, explicit} {
		if err := os.Mkdir(directory, 0700); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("NEGO_WORKSPACE", environment)
	actual, err = resolveWorkspace("")
	if err != nil || actual != environment {
		t.Fatalf("environment workspace = %q, %v", actual, err)
	}
	actual, err = resolveWorkspace(explicit)
	if err != nil || actual != explicit {
		t.Fatalf("explicit workspace = %q, %v", actual, err)
	}
	file := filepath.Join(root, "file")
	if err := os.WriteFile(file, []byte("fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	for _, invalid := range []string{file, filepath.Join(root, "missing")} {
		if _, err := resolveWorkspace(invalid); err == nil {
			t.Fatalf("accepted invalid workspace %q", invalid)
		}
	}
}

func TestWorkspaceBoundary(t *testing.T) {
	root := t.TempDir()
	workspace := filepath.Join(root, "selected")
	outside := filepath.Join(root, "outside")
	for _, directory := range []string{workspace, outside} {
		if err := os.Mkdir(directory, 0700); err != nil {
			t.Fatal(err)
		}
	}
	inside, err := makeCheckedDir(workspace, filepath.Join("data", "nested"))
	if err != nil || inside != filepath.Join(workspace, "data", "nested") {
		t.Fatalf("inside path = %q, %v", inside, err)
	}
	for _, target := range []string{filepath.Join("..", "outside", "new"), filepath.Join(outside, "new")} {
		if _, err := makeCheckedDir(workspace, target); err == nil {
			t.Fatalf("accepted outside write %q", target)
		}
	}
	if _, err := os.Stat(filepath.Join(outside, "new")); !os.IsNotExist(err) {
		t.Fatalf("outside path was created: %v", err)
	}
}

func TestJunctionEscapeRejected(t *testing.T) {
	shell, err := exec.LookPath("pwsh")
	if err != nil {
		shell, err = exec.LookPath("powershell")
	}
	if err != nil {
		t.Skip("PowerShell unavailable")
	}
	root := t.TempDir()
	workspace := filepath.Join(root, "selected")
	outside := filepath.Join(root, "outside")
	for _, directory := range []string{workspace, outside} {
		if err := os.Mkdir(directory, 0700); err != nil {
			t.Fatal(err)
		}
	}
	link := filepath.Join(workspace, "external-junction")
	command := exec.Command(shell, "-NoProfile", "-NonInteractive", "-Command", "New-Item -ItemType Junction -Path $env:NEGO_PATH_LINK -Target $env:NEGO_PATH_TARGET -ErrorAction Stop | Out-Null")
	command.Env = append(os.Environ(), "NEGO_PATH_LINK="+link, "NEGO_PATH_TARGET="+outside)
	if output, err := command.CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %v %s", err, output)
	}
	attributes, err := windows.GetFileAttributes(windows.StringToUTF16Ptr(link))
	if err != nil || attributes&windows.FILE_ATTRIBUTE_REPARSE_POINT == 0 {
		t.Fatalf("junction was not identified as a reparse point: %v", err)
	}
	t.Cleanup(func() {
		if err := os.Remove(link); err != nil {
			t.Errorf("remove junction entry: %v", err)
		}
	})
	if _, err := makeCheckedDir(workspace, filepath.Join(link, "new")); err == nil {
		t.Fatal("accepted junction escape")
	}
	if _, err := os.Stat(filepath.Join(outside, "new")); !os.IsNotExist(err) {
		t.Fatalf("junction escape created outside path: %v", err)
	}
}

func TestDanglingJunctionEscapeRejected(t *testing.T) {
	shell, err := exec.LookPath("pwsh")
	if err != nil {
		shell, err = exec.LookPath("powershell")
	}
	if err != nil {
		t.Skip("PowerShell unavailable")
	}
	root := t.TempDir()
	workspace := filepath.Join(root, "selected")
	target := filepath.Join(root, "outside")
	if err := os.Mkdir(workspace, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(target, 0700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(workspace, "external-junction")
	command := exec.Command(shell, "-NoProfile", "-NonInteractive", "-Command", "New-Item -ItemType Junction -Path $env:NEGO_PATH_LINK -Target $env:NEGO_PATH_TARGET -ErrorAction Stop | Out-Null")
	command.Env = append(os.Environ(), "NEGO_PATH_LINK="+link, "NEGO_PATH_TARGET="+target)
	if output, err := command.CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %v %s", err, output)
	}
	t.Cleanup(func() {
		if err := os.Remove(link); err != nil {
			t.Errorf("remove dangling junction entry: %v", err)
		}
	})
	if err := os.Remove(target); err != nil {
		t.Fatal(err)
	}
	if _, err := makeCheckedDir(workspace, filepath.Join(link, "new")); err == nil {
		t.Fatal("accepted dangling junction escape")
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatalf("dangling junction target was created: %v", err)
	}
}
