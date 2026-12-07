package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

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
	workspace := os.Getenv("NEGO_WORKSPACE")
	parent, err := checkedPath(workspace, filepath.Join(root, "runtime"))
	if err != nil {
		return "", false, err
	}
	dir = filepath.Join(parent, hash[:12])
	if _, err = checkedPath(workspace, dir); err != nil {
		return "", false, err
	}
	actual := sha256.Sum256(payload)
	if !bytes.Equal(actual[:], digest) {
		return "", false, fmt.Errorf("内嵌运行时的 SHA-256 校验失败")
	}
	archive, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return "", false, err
	}
	manifestFile, err := archive.Open("runtime-manifest.json")
	if err != nil { return "", false, err }
	manifestBytes, err := io.ReadAll(manifestFile)
	manifestFile.Close()
	if err != nil { return "", false, err }
	manifestDigest := sha256.Sum256(manifestBytes)
	ready := func() bool {
		b, err := os.ReadFile(filepath.Join(dir, ".sha256"))
		return err == nil && string(b) == hash && verifyRuntime(dir,manifestDigest) == nil
	}
	if ready() { return dir,true,nil }
	for _, file := range archive.File {
		name := strings.ReplaceAll(file.Name, "\\", "/")
		if strings.HasPrefix(name, "/") || strings.Contains(name, ":") || strings.Contains("/"+name, "/../") ||
			(file.Mode().Type() != 0 && !file.FileInfo().IsDir()) {
			return "", false, fmt.Errorf("运行时包含非法成员 %q", file.Name)
		}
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
	if err := verifyRuntime(stage,manifestDigest); err != nil {
		return "", false, err
	}
	if err := os.WriteFile(filepath.Join(stage, ".sha256"), []byte(hash), 0600); err != nil {
		return "", false, err
	}
	if _, err := os.Stat(dir); err == nil && !ready() {
		// Preserve a corrupt cache for diagnosis; never touch any database.
		bad, err := os.MkdirTemp(parent, ".corrupt-")
		if err != nil {
			return "", false, err
		}
		if err := os.Remove(bad); err != nil {
			return "", false, err
		}
		if err := os.Rename(dir, bad); err != nil {
			return "", false, err
		}
	}
	if err := os.Rename(stage, dir); err != nil {
		if ready() { // 另一个同时启动的窗口先完成了解包。
			return dir, true, nil
		}
		return "", false, err
	}
	return dir, false, nil
}

func verifyRuntime(dir string, manifestDigest [sha256.Size]byte) error {
	raw, err := os.ReadFile(filepath.Join(dir, "runtime-manifest.json"))
	if err != nil {
		return err
	}
	if sha256.Sum256(raw) != manifestDigest { return fmt.Errorf("运行时清单与内嵌版本不一致") }
	var manifest struct {
		Files map[string]string `json:"files"`
	}
	if err := json.Unmarshal(raw, &manifest); err != nil {
		return err
	}
	if _, ok := manifest.Files["NegoBackend-v2.exe"]; !ok {
		return fmt.Errorf("运行时清单缺少后端")
	}
	for name, expected := range manifest.Files {
		path, err := checkedPath(dir, filepath.Join(dir, filepath.FromSlash(name)))
		if err != nil {
			return err
		}
		file, err := os.Open(path)
		if err != nil {
			return err
		}
		h := sha256.New()
		_, copyErr := io.Copy(h, file)
		closeErr := file.Close()
		if copyErr != nil {
			return copyErr
		}
		if closeErr != nil {
			return closeErr
		}
		if hex.EncodeToString(h.Sum(nil)) != expected {
			return fmt.Errorf("运行时文件校验失败: %s", name)
		}
	}
	return nil
}
