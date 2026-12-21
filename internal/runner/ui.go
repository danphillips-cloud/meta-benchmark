package runner

import (
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"meta-benchmark/internal/server"
)

// UI manages the log page for one runner process. Server
// lifecycle uses a per-port pidfile and a version check, so no
// lsof or /proc hunt is needed on any platform.
type UI struct {
	Port     int
	DataDir  string
	StateDir string // pidfile folder. Tests set it, real runs derive it
	ExecPath string // this binary, re-run with the hidden serve arg
	Out      io.Writer
	ErrOut   io.Writer

	blocked bool
	// Injectable for tests.
	FetchLogs   func() (map[string]any, bool)
	PortAccepts func() bool
	StartServer func() error
	OpenBrowser func(url string)
	KillPID     func(pid int) error
	PIDAlive    func(pid int) bool
	Identity    func(pid int) (started, command string)
}

// URL is the page address.
func (u *UI) URL() string { return fmt.Sprintf("http://127.0.0.1:%d/", u.Port) }

// Enabled reports whether the UI line should be shown.
func (u *UI) Enabled() bool {
	return os.Getenv("RUN_MUSE_NO_UI") == "" && !u.blocked
}

// stateDir holds the pidfiles. The port belongs to the whole
// machine rather than to one project, so the proof of who holds
// it can't live in a project's data folder. A launcher run from
// another folder would never find it there.
func stateDir() string {
	if dir := os.Getenv("META_BENCHMARK_STATE_DIR"); dir != "" {
		return dir
	}
	cache, err := os.UserCacheDir()
	if err != nil {
		return ""
	}
	return filepath.Join(cache, "meta-benchmark")
}

func (u *UI) stateDir() string {
	if u.StateDir != "" {
		return u.StateDir
	}
	return stateDir()
}

// pidfilePath names this port's record, or "" when no per-user
// folder could be found. One file per port means a preview on
// another port can't clobber the real server's proof.
func pidfilePath(dir string, port int) string {
	if dir == "" {
		return ""
	}
	return filepath.Join(dir, fmt.Sprintf("server-%d.pid", port))
}

func (u *UI) pidfilePath() string { return pidfilePath(u.stateDir(), u.Port) }

// legacyPidfilePath is where servers up to v0.3.0 wrote their
// record. The launcher still reads it, so an upgrade can restart
// a server the old version started in this same folder.
func (u *UI) legacyPidfilePath() string {
	return filepath.Join(u.DataDir, "server.pid")
}

// sameDir compares two data folders as the same place, through
// symlinks where both sides exist.
func sameDir(a, b string) bool {
	canonical := func(p string) string {
		if p == "" {
			return ""
		}
		if abs, err := filepath.Abs(p); err == nil {
			p = abs
		}
		if resolved, err := filepath.EvalSymlinks(p); err == nil {
			p = resolved
		}
		return filepath.Clean(p)
	}
	return a != "" && canonical(a) == canonical(b)
}

// pidfileRecord is written after binding the port, and it names
// how the process started as well as its pid. A bare pid proves
// nothing once a killed server's pid gets reused, which is why
// records from v0.2.1 and earlier can't be acted on.
type pidfileRecord struct {
	PID     int    `json:"pid"`
	Port    int    `json:"port"`
	Version int    `json:"version"`
	Started string `json:"started"`
	Command string `json:"command"`
	DataDir string `json:"data_dir,omitempty"`
}

func readPidfileRecord(path string) (pidfileRecord, bool) {
	var rec pidfileRecord
	if path == "" {
		return rec, false
	}
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &rec) != nil {
		return rec, false
	}
	// A pid-only file from an older Go server fails here too.
	// It never carried enough to prove ownership.
	if rec.PID <= 0 || rec.Started == "" || rec.Command == "" {
		return rec, false
	}
	return rec, true
}

// ProcessIdentity reports when pid started and its command
// line, as the OS gives them now. Either part is empty when the
// OS won't say, and an empty part never verifies.
func ProcessIdentity(pid int) (string, string) {
	proc := fmt.Sprintf("/proc/%d", pid)
	if stat, err := os.ReadFile(proc + "/stat"); err == nil {
		text := string(stat)
		end := strings.LastIndex(text, ")")
		if end < 0 {
			return "", ""
		}
		// Count fields after the bracketed name, which can hold
		// spaces. Start time is field 22, index 19 from there.
		fields := strings.Fields(text[end+1:])
		cmdline, err := os.ReadFile(proc + "/cmdline")
		if err != nil || len(fields) <= 19 {
			return "", ""
		}
		command := strings.TrimSpace(strings.ReplaceAll(string(cmdline), "\x00", " "))
		return fields[19], command
	}
	return psField(pid, "lstart"), psField(pid, "command")
}

func psField(pid int, field string) string {
	cmd := exec.Command("ps", "-p", strconv.Itoa(pid), "-o", field+"=")
	// C locale and UTC keep the start time comparable when the
	// server and the launcher inherited different settings.
	cmd.Env = append(os.Environ(), "LC_ALL=C", "TZ=UTC")
	out, err := cmd.Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(out))
}

func (u *UI) identity(pid int) (string, string) {
	if u.Identity != nil {
		return u.Identity(pid)
	}
	return ProcessIdentity(pid)
}

// verifiedPidfilePID returns the pid to signal only when the
// record names this port and the version the port just answered
// with, and the pid is still the very process that wrote it.
func (u *UI) verifiedPidfilePID(version float64) (int, bool) {
	for _, path := range []string{u.pidfilePath(), u.legacyPidfilePath()} {
		rec, ok := readPidfileRecord(path)
		if !ok || rec.Port != u.Port || float64(rec.Version) != version {
			continue
		}
		started, command := u.identity(rec.PID)
		if started != rec.Started || command != rec.Command {
			continue
		}
		if u.pidAlive(rec.PID) {
			return rec.PID, true
		}
	}
	return 0, false
}

// WritePidfile records this process as the UI server on port.
// The serve entry calls it after binding, so the record only
// ever names a process that really held the port. Writing over
// an older record for the same port is correct here, because
// holding the port is the proof that the older server is gone.
func WritePidfile(dataDir string, port int) error {
	path := pidfilePath(stateDir(), port)
	if path == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	started, command := ProcessIdentity(os.Getpid())
	data, err := json.Marshal(pidfileRecord{PID: os.Getpid(), Port: port,
		Version: server.Version, Started: started, Command: command,
		DataDir: dataDir})
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o644)
}

// RemovePidfile clears this port's record when it names this
// process. A later server's record is left alone.
func RemovePidfile(port int) {
	path := pidfilePath(stateDir(), port)
	if rec, ok := readPidfileRecord(path); ok && rec.PID == os.Getpid() {
		_ = os.Remove(path)
	}
}

func (u *UI) fetchLogs() (map[string]any, bool) {
	if u.FetchLogs != nil {
		return u.FetchLogs()
	}
	client := &http.Client{
		Timeout:   2 * time.Second,
		Transport: &http.Transport{Proxy: nil},
	}
	resp, err := client.Get(u.URL() + "api/logs")
	if err != nil {
		return nil, false
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, false
	}
	var logs map[string]any
	if json.NewDecoder(resp.Body).Decode(&logs) != nil {
		return nil, false
	}
	if _, ok := logs["version"]; !ok {
		return nil, false
	}
	return logs, true
}

func (u *UI) portAccepts() bool {
	if u.PortAccepts != nil {
		return u.PortAccepts()
	}
	conn, err := net.DialTimeout("tcp", fmt.Sprintf("127.0.0.1:%d", u.Port), 500*time.Millisecond)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

func (u *UI) portInUseMessage() string {
	return fmt.Sprintf("Port %d is in use by another app. Set PORT to another port, e.g. PORT=%d meta-benchmark",
		u.Port, u.Port+1)
}

func (u *UI) block() { u.blockWith(u.portInUseMessage()) }

func (u *UI) blockWith(message string) {
	u.blocked = true
	errOut := u.ErrOut
	if errOut == nil {
		errOut = os.Stderr
	}
	fmt.Fprintln(errOut, message)
}

func (u *UI) startServer() error {
	if u.StartServer != nil {
		return u.StartServer()
	}
	if err := os.MkdirAll(u.DataDir, 0o755); err != nil {
		return err
	}
	logFile, err := os.OpenFile(filepath.Join(u.DataDir, "server.log"),
		os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o666)
	if err != nil {
		return err
	}
	defer logFile.Close()
	cmd := exec.Command(u.ExecPath, "serve")
	cmd.Stdout = logFile
	cmd.Stderr = logFile
	// Keys never reach the server. It never uses one.
	env := CleanEnv()
	env = append(env, "PORT="+strconv.Itoa(u.Port))
	if home := os.Getenv("META_BENCHMARK_HOME"); home != "" {
		env = append(env, "META_BENCHMARK_HOME="+home)
	}
	cmd.Env = env
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := cmd.Start(); err != nil {
		return err
	}
	_ = cmd.Process.Release()
	for i := 0; i < 20; i++ {
		if _, ok := u.fetchLogs(); ok {
			break
		}
		time.Sleep(250 * time.Millisecond)
	}
	return nil
}

func (u *UI) killPID(pid int) error {
	if u.KillPID != nil {
		return u.KillPID(pid)
	}
	proc, err := os.FindProcess(pid)
	if err != nil {
		return err
	}
	return proc.Signal(syscall.SIGTERM)
}

func (u *UI) pidAlive(pid int) bool {
	if u.PIDAlive != nil {
		return u.PIDAlive(pid)
	}
	proc, err := os.FindProcess(pid)
	if err != nil {
		return false
	}
	return proc.Signal(syscall.Signal(0)) == nil
}

// restart stops a server the pidfile proves is ours, then
// starts a fresh one for this data folder. A process we can't
// prove is ours is never signalled. The clash is named and left
// alone, with the command that identifies it.
func (u *UI) restart(version float64) {
	pid, proven := u.verifiedPidfilePID(version)
	if !proven {
		u.blockWith(fmt.Sprintf("Port %d has a log UI that this launcher can't prove it started. Find it with lsof -nP -iTCP:%d -sTCP:LISTEN and stop it yourself, or set PORT to another port, e.g. PORT=%d meta-benchmark", u.Port, u.Port, u.Port+1))
		return
	}
	_ = u.killPID(pid)
	for i := 0; i < 20; i++ {
		if _, ok := u.fetchLogs(); !ok {
			break
		}
		time.Sleep(250 * time.Millisecond)
	}
	_ = u.startServer()
}

// Ensure makes the page reachable and opens it in a browser. A
// server is reused only when it's current and serving this data
// folder. One serving another project gets restarted, because
// showing the wrong history quietly would be worse than the
// brief interruption.
func (u *UI) Ensure() {
	if os.Getenv("RUN_MUSE_NO_UI") != "" {
		return
	}
	out := u.Out
	if out == nil {
		out = os.Stdout
	}
	logs, up := u.fetchLogs()
	switch {
	case !up:
		if u.portAccepts() {
			u.block()
			return
		}
		_ = u.startServer()
	case versionOf(logs) != server.Version:
		fmt.Fprintln(out, "Updating the log UI to the current version…")
		u.restart(versionOf(logs))
	case !sameDir(dataDirOf(logs), u.DataDir):
		fmt.Fprintln(out, "Switching the log UI to this folder…")
		u.restart(versionOf(logs))
	}
	if u.Enabled() {
		u.openBrowser(u.URL())
	}
}

func versionOf(logs map[string]any) float64 {
	switch v := logs["version"].(type) {
	case float64:
		return v
	case json.Number:
		f, _ := v.Float64()
		return f
	}
	return -1
}

func (u *UI) openBrowser(url string) {
	if u.OpenBrowser != nil {
		u.OpenBrowser(url)
		return
	}
	argv := browserCommand(runtime.GOOS, RunningInWSL(), exec.LookPath, url)
	if len(argv) == 0 {
		return
	}
	_ = exec.Command(argv[0], argv[1:]...).Run()
}

// RunningInWSL checks this process against the WSL markers.
func RunningInWSL() bool { return IsWSL(os.Getenv, readOSRelease()) }

func readOSRelease() string {
	data, err := os.ReadFile("/proc/sys/kernel/osrelease")
	if err != nil {
		return ""
	}
	return string(data)
}

// DataDirWarning warns once when the data dir sits under a
// Windows mount inside WSL. It returns "" otherwise. Warn
// only: it never blocks a run.
func DataDirWarning(dataDir string, isWSL bool) string {
	if !isWSL {
		return ""
	}
	abs, err := filepath.Abs(dataDir)
	if err != nil {
		abs = dataDir
	}
	if strings.HasPrefix(abs, "/mnt/") {
		return "Note: muse-runs is under /mnt/. For best results clone under your Linux home directory or set META_BENCHMARK_HOME there."
	}
	return ""
}

// IsWSL detects WSL from the standard markers.
func IsWSL(getenv func(string) string, osrelease string) bool {
	if getenv("WSL_DISTRO_NAME") != "" || getenv("WSL_INTEROP") != "" {
		return true
	}
	return strings.Contains(strings.ToLower(osrelease), "microsoft")
}

// BrowserCommand picks the opener argv for a platform. It
// returns nil when no opener is available. The printed UI line
// is the fallback, so a failed open is never a dead end.
func BrowserCommand(goos string, isWSL bool, lookPath func(string) (string, error), url string) []string {
	return browserCommand(goos, isWSL, lookPath, url)
}

func browserCommand(goos string, isWSL bool, lookPath func(string) (string, error), url string) []string {
	switch goos {
	case "darwin":
		return []string{"open", url}
	case "linux":
		if isWSL {
			if _, err := lookPath("wslview"); err == nil {
				return []string{"wslview", url}
			}
			return []string{"explorer.exe", url}
		}
		if _, err := lookPath("xdg-open"); err == nil {
			return []string{"xdg-open", url}
		}
	}
	return nil
}

func dataDirOf(logs map[string]any) string {
	dir, _ := logs["data_dir"].(string)
	return dir
}
