//go:build windows

package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
)

func resolveWorkspace(workspace string) (string, error) {
	if workspace == "" {
		workspace = os.Getenv("NEGO_WORKSPACE")
	}
	if workspace == "" {
		executable, err := os.Executable()
		if err != nil {
			return "", err
		}
		workspace = filepath.Dir(executable)
	}
	root, err := resolvePath(workspace)
	if err != nil {
		return "", err
	}
	info, err := os.Stat(root)
	if err != nil {
		return "", err
	}
	if !info.IsDir() {
		return "", fmt.Errorf("workspace must be an existing directory: %s", root)
	}
	return root, nil
}

func resolvePath(value string) (string, error) {
	abs, err := filepath.Abs(value)
	if err != nil {
		return "", err
	}
	current := abs
	var tail []string
	for {
		resolved, err := finalPath(current)
		if err == nil {
			for index := len(tail) - 1; index >= 0; index-- {
				resolved = filepath.Join(resolved, tail[index])
			}
			return filepath.Clean(resolved), nil
		}
		if !os.IsNotExist(err) {
			return "", err
		}
		if attributes, attrErr := windows.GetFileAttributes(windows.StringToUTF16Ptr(current)); attrErr == nil && attributes&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
			return "", fmt.Errorf("unresolvable_link: %s", current)
		}
		parent := filepath.Dir(current)
		if parent == current {
			return "", err
		}
		tail = append(tail, filepath.Base(current))
		current = parent
	}
}

func finalPath(value string) (string, error) {
	handle, err := windows.CreateFile(windows.StringToUTF16Ptr(value), windows.FILE_READ_ATTRIBUTES,
		windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE|windows.FILE_SHARE_DELETE, nil, windows.OPEN_EXISTING,
		windows.FILE_FLAG_BACKUP_SEMANTICS, 0)
	if err != nil {
		return "", err
	}
	defer windows.CloseHandle(handle)
	buffer := make([]uint16, 32768)
	length, err := windows.GetFinalPathNameByHandle(handle, &buffer[0], uint32(len(buffer)), 0)
	if err != nil {
		return "", err
	}
	if length >= uint32(len(buffer)) {
		return "", fmt.Errorf("resolved path is too long: %s", value)
	}
	resolved := windows.UTF16ToString(buffer[:length])
	lower := strings.ToLower(resolved)
	if strings.HasPrefix(lower, `\\?\unc\`) {
		resolved = `\\` + resolved[8:]
	} else if strings.HasPrefix(lower, `\\?\`) {
		resolved = resolved[4:]
	}
	return filepath.Clean(resolved), nil
}

func checkedPath(workspace, value string) (string, error) {
	if !filepath.IsAbs(value) {
		value = filepath.Join(workspace, value)
	}
	target, err := resolvePath(value)
	if err != nil {
		return "", err
	}
	relative, err := filepath.Rel(workspace, target)
	if err != nil || relative == ".." || strings.HasPrefix(relative, ".."+string(filepath.Separator)) || filepath.IsAbs(relative) {
		return "", fmt.Errorf("write_outside_workspace: %s", target)
	}
	return target, nil
}

func makeCheckedDir(workspace, value string) (string, error) {
	path, err := checkedPath(workspace, value)
	if err != nil {
		return "", err
	}
	if err = os.MkdirAll(path, 0700); err != nil {
		return "", err
	}
	return checkedPath(workspace, path)
}
