//go:build windows && acceptance

package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/egoist/mygo"
)

var acceptanceOutput string
var acceptanceDeviceScale string

func acceptanceFlags() {
	flag.StringVar(&acceptanceOutput, "ui-test-output", "", "仅 acceptance 构建：工作区内验收输出目录；空值禁用")
	flag.Func("ui-device-scale", "仅 acceptance 构建：WebView 设备比例 1、1.25 或 1.5；不改变系统 DPI", func(value string) error {
		switch value {
		case "1", "1.25", "1.5":
			acceptanceDeviceScale = value
			return nil
		default:
			return fmt.Errorf("ui-device-scale 仅允许 1、1.25 或 1.5")
		}
	})
}

func appendAcceptanceBrowserArgs(args string) string {
	if acceptanceDeviceScale != "" {
		return args + " --force-device-scale-factor=" + acceptanceDeviceScale
	}
	return args
}

// This server is compiled only with -tags acceptance. It operates on the real
// window through MyGo's native APIs; it never creates another browser or page.
func installAcceptance(win *mygo.Window, root string) {
	if acceptanceOutput == "" {
		return
	}
	workspace := os.Getenv("NEGO_WORKSPACE")
	directory, err := makeCheckedDir(workspace, acceptanceOutput)
	if err != nil {
		panic(err)
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		panic(err)
	}
	secret := make([]byte, 32)
	if _, err := rand.Read(secret); err != nil {
		listener.Close()
		panic(err)
	}
	token := hex.EncodeToString(secret)
	var serial sync.Mutex
	respond := func(w http.ResponseWriter, code int, value any) {
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(code)
		json.NewEncoder(w).Encode(value)
	}
	server := &http.Server{ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 40 * time.Second}
	server.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host, _, _ := net.SplitHostPort(r.RemoteAddr)
		provided := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		if host != "127.0.0.1" || r.Header.Get("Origin") != "" || subtle.ConstantTimeCompare([]byte(provided), []byte(token)) != 1 {
			respond(w, 403, map[string]string{"error": "forbidden"})
			return
		}
		serial.Lock()
		defer serial.Unlock()
		ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
		defer cancel()
		var body struct {
			Code   string `json:"code"`
			Name   string `json:"name"`
			Width  int    `json:"width"`
			Height int    `json:"height"`
		}
		if r.Method == "POST" {
			if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1024*1024)).Decode(&body); err != nil {
				respond(w, 400, map[string]string{"error": "invalid_json"})
				return
			}
		}
		switch {
		case r.URL.Path == "/status" && r.Method == "GET":
			value, err := win.Page().EvalContext(ctx, "({title:document.title,ready:document.readyState,url:location.origin+location.pathname})")
			if err != nil {
				respond(w, 503, map[string]string{"error": err.Error()})
				return
			}
			respond(w, 200, map[string]any{"result": value, "kind": "native_webview_acceptance"})
		case r.URL.Path == "/eval" && r.Method == "POST":
			value, err := win.Page().EvalContext(ctx, body.Code)
			if err != nil {
				respond(w, 400, map[string]string{"error": err.Error()})
				return
			}
			respond(w, 200, map[string]any{"result": value})
		case r.URL.Path == "/capture" && r.Method == "POST":
			if filepath.Ext(body.Name) == "" {
				body.Name += ".png"
			}
			if body.Name == "" || filepath.Base(body.Name) != body.Name || !strings.EqualFold(filepath.Ext(body.Name), ".png") {
				respond(w, 400, map[string]string{"error": "png_basename_required"})
				return
			}
			path, err := checkedPath(workspace, filepath.Join(directory, body.Name))
			if err != nil {
				respond(w, 400, map[string]string{"error": err.Error()})
				return
			}
			png, err := win.CapturePage()
			if err == nil {
				err = os.WriteFile(path, png, 0600)
			}
			if err != nil {
				respond(w, 500, map[string]string{"error": err.Error()})
				return
			}
			respond(w, 200, map[string]any{"path": path, "bytes": len(png)})
		case r.URL.Path == "/resize" && r.Method == "POST":
			if body.Width < 320 || body.Height < 300 || body.Width > 3840 || body.Height > 2160 {
				respond(w, 400, map[string]string{"error": "invalid_size"})
				return
			}
			win.SetSize(body.Width, body.Height)
			respond(w, 200, map[string]any{"width": body.Width, "height": body.Height})
		case r.URL.Path == "/focus" && r.Method == "POST":
			win.Show()
			win.Focus()
			respond(w, 200, map[string]any{"focused": win.IsFocused(), "desktop_pid": os.Getpid(), "method": "MyGo.Window.Focus"})
		case r.URL.Path == "/close" && r.Method == "POST":
			respond(w, 200, map[string]bool{"closing": true})
			go win.Close()
		default:
			respond(w, 404, map[string]string{"error": "not_found"})
		}
	})
	handshake := filepath.Join(directory, "access.json")
	_, portText, _ := net.SplitHostPort(listener.Addr().String())
	port, _ := strconv.Atoi(portText)
	access, _ := json.Marshal(map[string]any{"url": "http://" + listener.Addr().String(), "port": port, "token": token, "pid": os.Getpid(), "desktop_pid": os.Getpid(), "runtime_root": root, "kind": "acceptance_only"})
	if err := os.WriteFile(handshake, access, 0600); err != nil {
		listener.Close()
		panic(err)
	}
	win.OnClosed(func() { server.Close(); os.Remove(handshake) })
	go func() {
		if err := server.Serve(listener); err != nil && err != http.ErrServerClosed {
			fmt.Fprintln(os.Stderr, "acceptance server:", err)
		}
	}()
}
