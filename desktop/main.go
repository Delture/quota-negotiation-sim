//go:build windows

package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"github.com/egoist/mygo"
	"golang.org/x/sys/windows"
)

const title = "园区配额协商控制室"

type runtimeInfo struct {
	PiReady   bool   `json:"pi_ready"`
	PiSource  string `json:"pi_source"`
	PiVersion string `json:"pi_version"`
	NodePath  string `json:"node_path"`
	DBPath    string `json:"db_path"`
}

type smokeReport struct {
	runtimeInfo
	RuntimeDir string `json:"runtime_dir"`
	CacheHit   bool   `json:"cache_hit"`
	Port       int    `json:"port"`
	BackendPID uint32 `json:"backend_pid"`
	HomeStatus int    `json:"home_status"`
}

// Windows may report the same file through a long path or its 8.3 alias.
func sameFile(a, b string) bool {
	first, err := os.Stat(a)
	if err != nil {
		return false
	}
	second, err := os.Stat(b)
	return err == nil && os.SameFile(first, second)
}

func openWindow(url, root string) error {
	if !mygo.WebViewAvailable() {
		return errors.New("请安装 Microsoft Edge WebView2 Runtime 后重新打开")
	}
	mygo.App.SetName("QuotaNegotiation")
	mygo.App.SetPath(mygo.PathUserData, filepath.Join(root, "webview"))
	mygo.Theme.SetSource(mygo.ThemeDark)
	mygo.App.WhenReady(func() {
		win := mygo.NewWindow(mygo.WindowOptions{
			Title: title, URL: url, Width: 1440, Height: 900, BackgroundColor: "#0a0a0a",
		})
		win.OnClosed(mygo.App.Quit)
	})
	return mygo.App.Run()
}

func run(smoke bool, port int) (r smokeReport, err error) {
	if port < 0 || port > 65535 {
		return r, errors.New("端口须为 0–65535")
	}
	local, err := os.UserCacheDir()
	if err != nil {
		return r, err
	}
	root := filepath.Join(local, "QuotaNegotiation")
	r.RuntimeDir, r.CacheHit, err = installRuntime(root)
	if err != nil {
		return r, fmt.Errorf("解包运行时失败：%w", err)
	}
	database := filepath.Join(root, "data", "negotiation.db")
	if err := installSeed(filepath.Join(r.RuntimeDir, "seed", "negotiation.db"), database); err != nil {
		return r, fmt.Errorf("初始化用户数据库失败：%w", err)
	}
	temp, err := os.MkdirTemp("", "quota-listen-")
	if err != nil {
		return r, err
	}
	defer os.RemoveAll(temp)
	portFile := filepath.Join(temp, "port")
	backend, err := startBackend(r.RuntimeDir, database, portFile, port)
	if err != nil {
		return r, fmt.Errorf("启动后端失败：%w", err)
	}
	defer func() { err = errors.Join(err, backend.stop(portFile)) }()
	r.BackendPID = backend.pid
	r.Port, err = backend.port(portFile)
	if err != nil {
		return r, err
	}
	url := "http://127.0.0.1:" + strconv.Itoa(r.Port) + "/"
	client := http.Client{Timeout: 25 * time.Second}
	resp, err := client.Get(url + "api/runtime")
	if err != nil {
		return r, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return r, fmt.Errorf("/api/runtime 返回 %s", resp.Status)
	}
	if err := json.NewDecoder(resp.Body).Decode(&r.runtimeInfo); err != nil {
		return r, err
	}
	if !smoke {
		return r, openWindow(url, root)
	}
	if !r.PiReady || r.PiSource != "bundled" || r.PiVersion != "1.7.0" {
		return r, fmt.Errorf("pi 校验失败（ready=%t, source=%q, version=%q）", r.PiReady, r.PiSource, r.PiVersion)
	}
	if !sameFile(r.DBPath, database) ||
		!sameFile(r.NodePath, filepath.Join(r.RuntimeDir, "runtime", "node", "node.exe")) {
		return r, errors.New("后端返回的用户数据库或内置 Node 路径与启动参数不符")
	}
	home, err := client.Get(url)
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
	smoke := flag.Bool("smoke-test", false, "检查内置后端与首页后输出 JSON")
	port := flag.Int("port", 0, "本地端口，默认由系统分配")
	flag.Parse()
	report, err := run(*smoke, *port)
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
