package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

type backendProcess struct {
	job     windows.Handle
	process windows.Handle
	pid     uint32
}

func startBackend(dir, database, portFile string, port int) (*backendProcess, error) {
	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return nil, err
	}
	proc, err := launchInJob(job, dir, database, portFile, port)
	if err != nil {
		windows.CloseHandle(job)
		return nil, err
	}
	windows.CloseHandle(proc.Thread)
	return &backendProcess{job: job, process: proc.Process, pid: proc.ProcessId}, nil
}

func launchInJob(job windows.Handle, dir, database, portFile string, port int) (windows.ProcessInformation, error) {
	var proc windows.ProcessInformation
	var limits windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
	limits.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	_, err := windows.SetInformationJobObject(job, windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&limits)), uint32(unsafe.Sizeof(limits)))
	if err != nil {
		return proc, err
	}
	attrs, err := windows.NewProcThreadAttributeList(1)
	if err != nil {
		return proc, err
	}
	defer attrs.Delete()
	// PROC_THREAD_ATTRIBUTE_JOB_LIST assigns the job inside CreateProcess, before any child code can run.
	const jobList = 0x0002000D
	if err := attrs.Update(jobList, unsafe.Pointer(&job), unsafe.Sizeof(job)); err != nil {
		return proc, err
	}
	var startup windows.StartupInfoEx
	startup.Cb = uint32(unsafe.Sizeof(startup))
	startup.ProcThreadAttributeList = attrs.List()
	exe := filepath.Join(dir, "QuotaBackend.exe")
	args := []string{exe, "--no-browser", "--host", "127.0.0.1", "--port", strconv.Itoa(port),
		"--db", database, "--port-file", portFile}
	command, err := windows.UTF16PtrFromString(windows.ComposeCommandLine(args))
	if err != nil {
		return proc, err
	}
	app, _ := windows.UTF16PtrFromString(exe)
	cwd, _ := windows.UTF16PtrFromString(dir)
	err = windows.CreateProcess(app, command, nil, nil, false,
		windows.CREATE_NO_WINDOW|windows.EXTENDED_STARTUPINFO_PRESENT, nil, cwd, &startup.StartupInfo, &proc)
	return proc, err
}

func (p *backendProcess) port(file string) (int, error) {
	for deadline := time.Now().Add(time.Minute); time.Now().Before(deadline); {
		b, err := os.ReadFile(file)
		if err == nil {
			port, err := strconv.Atoi(string(b))
			if err != nil || port < 1 || port > 65535 {
				return 0, fmt.Errorf("后端回报了无效端口 %q", b)
			}
			return port, nil
		}
		if !os.IsNotExist(err) {
			return 0, err
		}
		event, err := windows.WaitForSingleObject(p.process, 75)
		if err != nil {
			return 0, err
		}
		if event == windows.WAIT_OBJECT_0 {
			var code uint32
			windows.GetExitCodeProcess(p.process, &code)
			return 0, fmt.Errorf("后端在绑定端口时退出，退出码 %d", code)
		}
	}
	return 0, fmt.Errorf("等待后端绑定端口超时")
}

func (p *backendProcess) stop(portFile string) error {
	defer windows.CloseHandle(p.process)
	if os.Remove(portFile) == nil {
		// 先让 Python 完成 SQLite 事务、取消 pi 会话。
		windows.WaitForSingleObject(p.process, 5000)
	}
	if err := windows.CloseHandle(p.job); err != nil {
		return err
	}
	state, err := windows.WaitForSingleObject(p.process, 5000)
	if err == nil && state != windows.WAIT_OBJECT_0 {
		return fmt.Errorf("等待后端退出超时")
	}
	return err
}
