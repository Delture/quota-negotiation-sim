//go:build windows

package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/egoist/mygo"
	"golang.org/x/sys/windows"
)

const title = "NegoAgent v2.0 · 可视化协商实验台"

// This delivery is explicitly constrained to the workspace authorized for G1.
const authorizedWorkspace = `D:\AAA大三上\新建文件夹\NegoAgent仿真系统`

type runtimeInfo struct {
	Workspace string `json:"workspace"`
	Root      string `json:"runtime_root"`
	DBPath    string `json:"db_path"`
	Protocol  string `json:"protocol_version"`
}

type smokeReport struct {
	runtimeInfo
	RuntimeDir     string `json:"runtime_dir"`
	CacheHit       bool   `json:"cache_hit"`
	Port           int    `json:"port"`
	BackendPID     uint32 `json:"backend_pid"`
	HomeStatus     int    `json:"home_status"`
	WebViewProfile string `json:"webview_profile"`
	BackendReaped  bool   `json:"backend_reaped"`
	InspectPort    int    `json:"inspect_port"`
}

// Resolve links in the deepest existing ancestor, including junctions.
func resolvePath(value string) (string, error) {
	abs, err := filepath.Abs(value)
	if err != nil {
		return "", err
	}
	current := abs
	var tail []string
	for {
		resolved, err := filepath.EvalSymlinks(current)
		if err == nil {
			for i := len(tail) - 1; i >= 0; i-- {
				resolved = filepath.Join(resolved, tail[i])
			}
			return filepath.Clean(resolved), nil
		}
		if !os.IsNotExist(err) {
			return "", err
		}
		parent := filepath.Dir(current)
		if parent == current {
			return "", err
		}
		tail = append(tail, filepath.Base(current))
		current = parent
	}
}

func checkedPath(workspace, value string) (string, error) {
	if !filepath.IsAbs(value) {
		value = filepath.Join(workspace, value)
	}
	target, err := resolvePath(value)
	if err != nil {
		return "", err
	}
	rel, err := filepath.Rel(workspace, target)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) || filepath.IsAbs(rel) {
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

func setupPaths(workspace, runtimeRoot string, inspectPort int, inspectAuto bool) (string, string, error) {
	authorized, err := resolvePath(authorizedWorkspace)
	if err != nil {
		return "", "", err
	}
	root, err := resolvePath(workspace)
	if err != nil {
		return "", "", err
	}
	if !strings.EqualFold(root, authorized) {
		return "", "", errors.New("此 G1 版本只允许在已授权工作区运行")
	}
	if _, err := os.Stat(root); err != nil {
		return "", "", err
	}
	dataRoot, err := makeCheckedDir(root, runtimeRoot)
	if err != nil {
		return "", "", err
	}
	profile := filepath.Join(dataRoot, "profile")
	paths := map[string]string{
		"TEMP": filepath.Join(root, ".agent_tmp"), "TMP": filepath.Join(root, ".agent_tmp"),
		"TMPDIR": filepath.Join(root, ".agent_tmp"), "USERPROFILE": profile,
		"APPDATA": filepath.Join(profile, "roaming"), "LOCALAPPDATA": filepath.Join(profile, "local"),
		"XDG_CONFIG_HOME": profile, "XDG_CACHE_HOME": filepath.Join(root, ".agent_cache"),
		"WEBVIEW2_USER_DATA_FOLDER": filepath.Join(dataRoot, "webview"),
		"NEGO_WORKSPACE":            root, "NEGO_RUNTIME_ROOT": dataRoot,
	}
	for key, value := range paths {
		path, err := makeCheckedDir(root, value)
		if err != nil {
			return "", "", err
		}
		if err := os.Setenv(key, path); err != nil {
			return "", "", err
		}
	}
	cache, err := makeCheckedDir(root, filepath.Join(dataRoot, "webview", "cache"))
	if err != nil {
		return "", "", err
	}
	crash, err := makeCheckedDir(root, filepath.Join(dataRoot, "webview", "crash"))
	if err != nil {
		return "", "", err
	}
	// Set before creating the first WebView environment. Process-only settings.
	args := `--disable-crash-reporter --disable-breakpad --disable-background-networking --disable-component-update --no-first-run --no-default-browser-check --disk-cache-dir="` + cache + `" --crash-dumps-dir="` + crash + `"`
	if inspectPort > 0 || inspectAuto {
		args += " --remote-debugging-address=127.0.0.1 --remote-debugging-port=" + strconv.Itoa(inspectPort)
	}
	os.Setenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", appendAcceptanceBrowserArgs(args))
	os.Setenv("PYTHONDONTWRITEBYTECODE", "1")
	os.Setenv("NEGO_ENABLE_LIVE_TESTS", "0")
	return root, dataRoot, nil
}

func sameFile(a, b string) bool {
	first, err := os.Stat(a)
	if err != nil {
		return false
	}
	second, err := os.Stat(b)
	return err == nil && os.SameFile(first, second)
}

func openWindow(address, root string, inspectPort int, inspectAuto bool) error {
	if !mygo.WebViewAvailable() {
		return errors.New("需要已有 Microsoft Edge WebView2 Runtime；本程序不会自动安装")
	}
	mygo.App.SetName("NegoAgent-v2.0")
	mygo.App.SetPath(mygo.PathUserData, filepath.Join(root, "webview"))
	mygo.App.SetPath(mygo.PathCache, filepath.Join(root, "webview", "cache"))
	mygo.App.SetPath(mygo.PathLogs, filepath.Join(root, "logs"))
	mygo.App.SetPath(mygo.PathDownloads, filepath.Join(root, "downloads"))
	mygo.App.SetPath(mygo.PathTemp, os.Getenv("TEMP"))
	mygo.Theme.SetSource(mygo.ThemeDark)
	mygo.App.WhenReady(func() {
		devtools := mygo.DevToolsDisabled
		if inspectPort > 0 || inspectAuto {
			devtools = mygo.DevToolsEnabled
		}
		win := mygo.NewWindow(mygo.WindowOptions{Title: title, URL: address, Width: 1440, Height: 960, BackgroundColor: "#101722",
			Page: mygo.PageOptions{Untrusted: true, DevTools: devtools}})
		win.Page().SetWindowOpenHandler(func(mygo.WindowOpenRequest) *mygo.WindowOptions { return nil })
		installAcceptance(win, root)
		win.Page().OnWillDownload(func(e *mygo.DownloadEvent) {
			if _, err := checkedPath(os.Getenv("NEGO_WORKSPACE"), e.Path); err != nil {
				e.PreventDefault()
			}
		})
		origin, _ := url.Parse(address)
		win.Page().OnWillNavigate(func(e *mygo.NavigateEvent) {
			target, err := url.Parse(e.URL)
			if err != nil || target.Scheme != origin.Scheme || target.Host != origin.Host {
				e.PreventDefault()
			}
		})
		win.OnClosed(mygo.App.Quit)
	})
	return mygo.App.Run()
}

func run(smoke bool, port, inspectPort int, inspectAuto bool, workspace, runtimeRoot, replayPath string) (r smokeReport, err error) {
	if port < 0 || port > 65535 {
		return r, errors.New("端口须为 0–65535")
	}
	if inspectPort < 0 || inspectPort > 65535 {
		return r, errors.New("检查端口须为 0（禁用）或 1–65535")
	}
	if inspectAuto && inspectPort != 0 {
		return r, errors.New("inspect-auto 与 inspect-port 不能同时指定")
	}
	r.InspectPort = inspectPort
	workspace, root, err := setupPaths(workspace, runtimeRoot, inspectPort, inspectAuto)
	if err != nil {
		return r, err
	}
	if replayPath != "" {
		replayPath, err = checkedPath(workspace, replayPath)
		if err != nil {
			return r, err
		}
		info, statErr := os.Stat(replayPath)
		if statErr != nil {
			return r, statErr
		}
		if info.IsDir() || !strings.EqualFold(filepath.Ext(replayPath), ".html") {
			return r, errors.New("离线回放必须是工作区内已有 HTML 文件")
		}
	}
	r.RuntimeDir, r.CacheHit, err = installRuntime(root)
	if err != nil {
		return r, fmt.Errorf("解包运行时失败：%w", err)
	}
	tempRoot, err := makeCheckedDir(workspace, filepath.Join(workspace, ".agent_tmp"))
	if err != nil {
		return r, err
	}
	temp, err := os.MkdirTemp(tempRoot, "nego-v2-listen-")
	if err != nil {
		return r, err
	}
	defer os.RemoveAll(temp) // generated inside checked tempRoot
	portFile, tokenFile := filepath.Join(temp, "port"), filepath.Join(temp, "token")
	backend, err := startBackend(r.RuntimeDir, workspace, root, portFile, tokenFile, replayPath, port)
	if err != nil {
		return r, fmt.Errorf("启动后端失败：%w", err)
	}
	defer func() {
		stopErr := backend.stop(portFile)
		r.BackendReaped = stopErr == nil
		err = errors.Join(err, stopErr)
	}()
	r.BackendPID = backend.pid
	r.Port, err = backend.port(portFile)
	if err != nil {
		return r, err
	}
	tokenBytes, err := os.ReadFile(tokenFile)
	if err != nil {
		return r, fmt.Errorf("读取本次启动令牌失败：%w", err)
	}
	token := strings.TrimSpace(string(tokenBytes))
	if len(token) < 20 {
		return r, errors.New("后端启动令牌无效")
	}
	address := "http://127.0.0.1:" + strconv.Itoa(r.Port) + "/"
	client := http.Client{Timeout: 25 * time.Second, Transport: &http.Transport{Proxy: nil}}
	request, _ := http.NewRequest("GET", address+"api/v2/runtime", nil)
	request.Header.Set("Authorization", "Bearer "+token)
	resp, err := client.Do(request)
	if err != nil {
		return r, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return r, fmt.Errorf("/api/v2/runtime 返回 %s", resp.Status)
	}
	if err := json.NewDecoder(resp.Body).Decode(&r.runtimeInfo); err != nil {
		return r, err
	}
	if !sameFile(r.Workspace, workspace) || !sameFile(r.Root, root) {
		return r, errors.New("后端工作区或运行根目录与启动参数不符")
	}
	if _, err := checkedPath(workspace, r.DBPath); err != nil {
		return r, err
	}
	r.WebViewProfile = filepath.Join(root, "webview")
	startURL := address + "?token=" + url.QueryEscape(token)
	if !smoke {
		return r, openWindow(startURL, root, inspectPort, inspectAuto)
	}
	home, err := client.Get(startURL)
	if err != nil {
		return r, err
	}
	defer home.Body.Close()
	r.HomeStatus = home.StatusCode
	if home.StatusCode != http.StatusOK {
		return r, fmt.Errorf("首页返回 %s", home.Status)
	}
	_, err = io.Copy(io.Discard, home.Body)
	return r, err
}

func main() {
	acceptanceFlags()
	smoke := flag.Bool("smoke-test", false, "启动隔离后端并核验首页，退出回收后输出 JSON")
	port := flag.Int("port", 0, "本机端口，默认系统分配")
	inspectPort := flag.Int("inspect-port", 0, "仅本机 UI 验收用 CDP 端口；默认 0 禁用")
	inspectAuto := flag.Bool("inspect-auto", false, "仅本机 UI 验收用系统分配 CDP 端口；默认关闭")
	replayPath := flag.String("replay", "", "在同一受控桌面 WebView 中查看工作区内离线 HTML")
	workspace := flag.String("workspace", authorizedWorkspace, "已授权工作区")
	root := flag.String("runtime-root", "data/runtime-g1.2", "工作区内运行根目录")
	flag.Parse()
	report, err := run(*smoke, *port, *inspectPort, *inspectAuto, *workspace, *root, *replayPath)
	if err != nil {
		if *smoke {
			json.NewEncoder(os.Stdout).Encode(map[string]string{"error": err.Error()})
		} else {
			message, _ := windows.UTF16PtrFromString(err.Error())
			caption, _ := windows.UTF16PtrFromString(title)
			windows.MessageBox(0, message, caption, windows.MB_ICONERROR)
		}
		os.Exit(1)
	}
	if *smoke {
		if err := json.NewEncoder(os.Stdout).Encode(report); err != nil {
			os.Exit(1)
		}
	}
}
