package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
)

//go:embed runtime.zip
var payload []byte

//go:embed runtime.sha256
var checksum string

func installRuntime(root string) (dir string, cached bool, err error) {
	hash := strings.TrimSpace(checksum)
	digest, err := hex.DecodeString(hash)
	if err != nil || len(digest) != sha256.Size {
		return "", false, fmt.Errorf("内嵌运行时的 SHA-256 格式错误")
	}
	parent := filepath.Join(root, "runtime")
	dir = filepath.Join(parent, hash[:12])
	ready := func() bool {
		b, err := os.ReadFile(filepath.Join(dir, ".sha256"))
		return err == nil && string(b) == hash
	}
	if ready() {
		return dir, true, nil
	}
	actual := sha256.Sum256(payload)
	if !bytes.Equal(actual[:], digest) {
		return "", false, fmt.Errorf("内嵌运行时的 SHA-256 校验失败")
	}
	archive, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return "", false, err
	}
	if err := os.MkdirAll(parent, 0700); err != nil {
		return "", false, err
	}
	stage, err := os.MkdirTemp(parent, ".unpack-")
	if err != nil {
		return "", false, err
	}
	defer os.RemoveAll(stage)
	if err := os.CopyFS(stage, archive); err != nil {
		return "", false, err
	}
	if err := os.WriteFile(filepath.Join(stage, ".sha256"), []byte(hash), 0600); err != nil {
		return "", false, err
	}
	if err := os.Rename(stage, dir); err != nil {
		if ready() { // 另一个同时启动的窗口先完成了解包。
			return dir, true, nil
		}
		return "", false, err
	}
	return dir, false, nil
}

func installSeed(source, target string) error {
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		return err
	}
	dir := filepath.Dir(target)
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	in, err := os.Open(source)
	if err != nil {
		return err
	}
	defer in.Close()
	temp, err := os.CreateTemp(dir, ".seed-")
	if err != nil {
		return err
	}
	defer os.Remove(temp.Name())
	_, copyErr := io.Copy(temp, in)
	closeErr := temp.Close()
	if copyErr != nil {
		return copyErr
	}
	if closeErr != nil {
		return closeErr
	}
	// MoveFile 原子发布且不会覆盖另一实例已创建的用户库。两个路径均来自 Windows 文件系统。
	from, _ := windows.UTF16PtrFromString(temp.Name())
	to, _ := windows.UTF16PtrFromString(target)
	err = windows.MoveFile(from, to)
	if os.IsExist(err) {
		return nil
	}
	return err
}
