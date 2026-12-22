// Command meta-benchmark is the launcher. It covers single
// runs, compare, watch, retro, suites, and the results page.
package main

import (
	"bufio"
	"context"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"

	webui "meta-benchmark"
	"meta-benchmark/internal/runner"
	"meta-benchmark/internal/server"
)

// version is set by GoReleaser through ldflags at release time.
var version = "dev"

func versionString() string { return "meta-benchmark " + version }

const usageText = `usage: meta-benchmark [--provider P] [--model M] [--minimal] [--timeout N]
                    [--compare {meta,claude,custom}] [--repeat N] [--race]
                    [--watch [SESSION]] [--retro]
                    [--suite|--manifest [FILE]] [--dry-run] [--resume] [--fresh]
                    [prompt ...]
       meta-benchmark --version
       meta-benchmark serve

With no prompt, opens the prompt loop.

options:
  --provider P
  --model M
  --minimal             repeatable context: no reminders, no foreign context
  --timeout N           per-run timeout in seconds (default 1800, 300 for
                        claude-code, anthropic and codex)
  --compare MODE        compare mode: meta, claude, or custom (COMPARE_MODELS)
  --repeat N            compare or suite rounds (default 1 for compare)
  --race                run the legs of each compare round at the same time
  --watch [SESSION]     watch a Muse session and record each finished turn
  --retro               record finished turns from Muse session logs on disk
  --suite, --manifest [FILE]
                        run a prompt suite or manifest file (default file
                        golden-prompts.json)
  --dry-run             with --suite, list what would run and run nothing
  --resume              with --suite, save progress beside the suite file and
                        skip entries already completed
  --fresh               with --resume, ignore saved progress and run again
  --version             print the version and exit
  -h, --help            show this help and exit

serve serves the results page.`

func main() { os.Exit(run(os.Args[1:])) }

type cliArgs struct {
	promptWords  []string
	provider     string
	model        string
	hasModel     bool
	minimal      bool
	timeout      *int
	compare      string
	hasCompare   bool
	repeat       *int
	race         bool
	watch        bool
	watchSession string
	retro        bool
	suite        bool
	suitePath    string
	suiteDefault bool
	dryRun       bool
	resume       bool
	fresh        bool
}

func cliError(format string, args ...any) (string, int) {
	return "meta-benchmark: error: " + fmt.Sprintf(format, args...), 2
}

func parseArgs(argv []string) (cliArgs, string, int) {
	args := cliArgs{provider: ""}
	nextValue := func(i *int, flag string) (string, bool) {
		if *i+1 >= len(argv) {
			return "", false
		}
		*i++
		return argv[*i], true
	}
	for i := 0; i < len(argv); i++ {
		arg := argv[i]
		name, eqValue, hasEq := strings.Cut(arg, "=")
		valueFor := func() (string, bool) {
			if hasEq {
				return eqValue, true
			}
			return nextValue(&i, name)
		}
		switch name {
		case "--provider":
			v, ok := valueFor()
			if !ok {
				return args, "meta-benchmark: error: argument --provider: expected one argument", 2
			}
			args.provider = v
		case "--model":
			v, ok := valueFor()
			if !ok {
				return args, "meta-benchmark: error: argument --model: expected one argument", 2
			}
			args.model, args.hasModel = v, true
		case "--timeout":
			v, ok := valueFor()
			if !ok {
				return args, "meta-benchmark: error: argument --timeout: expected one argument", 2
			}
			n, err := strconv.Atoi(v)
			if err != nil {
				return args, fmt.Sprintf("meta-benchmark: error: argument --timeout: invalid int value: %q", v), 2
			}
			if n < 1 {
				return args, "meta-benchmark: error: --timeout must be at least 1 second", 2
			}
			args.timeout = &n
		case "--compare":
			v, ok := valueFor()
			if !ok {
				return args, "meta-benchmark: error: argument --compare: expected one argument", 2
			}
			valid := false
			for _, m := range runner.CompareModes {
				if v == m {
					valid = true
				}
			}
			if !valid {
				return args, fmt.Sprintf("meta-benchmark: error: argument --compare: invalid choice: %q (choose from meta, claude, custom)", v), 2
			}
			args.compare, args.hasCompare = v, true
		case "--repeat":
			v, ok := valueFor()
			if !ok {
				return args, "meta-benchmark: error: argument --repeat: expected one argument", 2
			}
			n, err := strconv.Atoi(v)
			if err != nil {
				return args, fmt.Sprintf("meta-benchmark: error: argument --repeat: invalid int value: %q", v), 2
			}
			args.repeat = &n
		case "--minimal":
			args.minimal = true
		case "--race":
			args.race = true
		case "--retro":
			args.retro = true
		case "--dry-run":
			args.dryRun = true
		case "--resume":
			args.resume = true
		case "--fresh":
			args.fresh = true
		case "--watch":
			args.watch = true
			if hasEq {
				args.watchSession = eqValue
			} else if i+1 < len(argv) && !strings.HasPrefix(argv[i+1], "--") {
				i++
				args.watchSession = argv[i]
			}
		case "--suite", "--manifest":
			args.suite = true
			args.suitePath = runner.SuiteDefaultName
			args.suiteDefault = true
			if hasEq {
				args.suitePath, args.suiteDefault = eqValue, false
			} else if i+1 < len(argv) && !strings.HasPrefix(argv[i+1], "--") {
				i++
				args.suitePath, args.suiteDefault = argv[i], false
			}
		case "--help", "-h":
			return args, usageText, 0
		default:
			if strings.HasPrefix(arg, "-") && arg != "-" {
				return args, fmt.Sprintf("meta-benchmark: error: unrecognized arguments: %s", arg), 2
			}
			args.promptWords = append(args.promptWords, arg)
		}
	}
	return args, "", -1
}

func run(argv []string) int {
	// A launcher started from a non-interactive shell inherits
	// SIGINT as ignored. Restore the default disposition first,
	// then install our own handling for runs.
	signal.Reset(os.Interrupt)
	// A reader closing our stdout pipe mid-run must not kill
	// the launcher and orphan the agent. Receiving SIGPIPE on
	// a channel nothing acts on turns the write into an EPIPE
	// error instead. Notify, not Ignore, so the agent process
	// does not inherit an ignored SIGPIPE.
	pipeCh := make(chan os.Signal, 1)
	signal.Notify(pipeCh, syscall.SIGPIPE)
	defer signal.Stop(pipeCh)
	if len(argv) == 1 && argv[0] == "--version" {
		fmt.Println(versionString())
		return 0
	}
	if len(argv) > 0 && argv[0] == "serve" {
		return runServe()
	}
	port, portMessage := server.UsePort()
	if portMessage != "" {
		fmt.Println(portMessage)
		return 2
	}
	args, parseMessage, parseCode := parseArgs(argv)
	if parseCode >= 0 {
		if parseMessage != "" {
			if parseCode == 0 {
				fmt.Println(parseMessage)
			} else {
				fmt.Fprintln(os.Stderr, parseMessage)
			}
		}
		return parseCode
	}
	if args.repeat != nil && !args.hasCompare && !args.suite {
		msg, code := cliError("--repeat needs --compare or --suite")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if args.race && !args.hasCompare {
		msg, code := cliError("--race needs --compare")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if args.suite && (len(args.promptWords) > 0 || args.hasCompare || args.watch || args.retro) {
		msg, code := cliError("--suite takes no prompt, --compare, --watch or --retro")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if (args.dryRun || args.resume || args.fresh) && !args.suite {
		msg, code := cliError("--dry-run, --resume and --fresh need --suite")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if args.fresh && !args.resume {
		msg, code := cliError("--fresh needs --resume")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if args.watch && (len(args.promptWords) > 0 || args.hasCompare) {
		msg, code := cliError("--watch takes no prompt or --compare")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if args.retro && (len(args.promptWords) > 0 || args.hasCompare || args.watch) {
		msg, code := cliError("--retro takes no prompt, --compare or --watch")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	repeat := 1
	if args.repeat != nil {
		repeat = *args.repeat
	}
	if (args.hasCompare || args.suite) && repeat < 1 {
		msg, code := cliError("--repeat must be at least 1")
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	dataDir := runner.ResolveDataDir()
	// Dotenv comes first, so MUSE_PROVIDER there counts for
	// single runs the way it already did for suite entries.
	runner.LoadDefaultDotenv(dataDir)
	provider := args.provider
	if provider == "" {
		provider = runner.DefaultProvider()
	}
	if err := runner.ValidateProvider(provider); err != nil {
		msg, code := cliError("%s", err)
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	if warning := runner.DataDirWarning(dataDir,
		runner.RunningInWSL()); warning != "" {
		fmt.Fprintln(os.Stderr, warning)
	}
	if _, err := runner.EnvPricing(); err != nil {
		msg, code := cliError("%s", err)
		fmt.Fprintln(os.Stderr, msg)
		return code
	}
	suiteModel := args.model
	model := args.model
	if !args.hasModel {
		if def, ok := runner.DefaultModel(provider); ok {
			model = def
		}
	}
	if !args.suite && !args.watch && !args.retro {
		if args.hasCompare {
			models, err := runner.CompareModelsFor(args.compare)
			if err != nil {
				msg, code := cliError("%s", err)
				fmt.Fprintln(os.Stderr, msg)
				return code
			}
			for _, leg := range models {
				if _, err := runner.ResolveModel(leg.Provider, leg.Model); err != nil {
					msg, code := cliError("%s", err)
					fmt.Fprintln(os.Stderr, msg)
					return code
				}
			}
		} else {
			resolved, err := runner.ResolveModel(provider, model)
			if err != nil {
				msg, code := cliError("%s", err)
				fmt.Fprintln(os.Stderr, msg)
				return code
			}
			model = resolved
		}
	}

	exe, _ := os.Executable()
	if exe == "" {
		exe = os.Args[0]
	}
	ui := &runner.UI{Port: port, DataDir: dataDir, ExecPath: exe,
		Out: os.Stdout, ErrOut: os.Stderr}
	r := runner.New(dataDir)

	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, stopSignals()...)
	defer signal.Stop(sigCh)

	if args.suite {
		// Only a bare --suite gets the embedded default. A file
		// the user named must exist, even under the default name.
		load := runner.LoadManifest
		if args.suiteDefault {
			load = func(path string) (*runner.Manifest, error) {
				return runner.LoadDefaultManifest(path, webui.DefaultSuite())
			}
		}
		manifest, err := load(args.suitePath)
		if err != nil {
			msg, code := cliError("%s", err)
			fmt.Fprintln(os.Stderr, msg)
			return code
		}
		if args.resume && !args.fresh {
			if _, err := runner.LoadState(args.suitePath); err != nil {
				msg, code := cliError("%s", err)
				fmt.Fprintln(os.Stderr, msg)
				return code
			}
		}
		runner.ApplySuiteModel(manifest.Entries, provider, suiteModel)
		if err := runner.ValidateSuiteModels(manifest.Entries); err != nil {
			msg, code := cliError("%s", err)
			fmt.Fprintln(os.Stderr, msg)
			return code
		}
		if args.dryRun {
			code, runErr := r.RunSuite(context.Background(), args.suitePath,
				args.timeout, args.repeat, true, args.resume, args.fresh, manifest)
			if runErr != nil {
				fmt.Fprintln(os.Stderr, runErr)
				return 1
			}
			return code
		}
		ui.Ensure()
		r.UIURL = ui.URL()
		r.UIEnabled = ui.Enabled()
		ctx, cancel, stop := runContext(sigCh)
		code, runErr := r.RunSuite(ctx, args.suitePath, args.timeout,
			args.repeat, false, args.resume, args.fresh, manifest)
		cancel()
		if runErr != nil {
			fmt.Fprintln(os.Stderr, runErr)
			return 1
		}
		if code == 130 {
			code = stop.exitCode()
		}
		return code
	}

	ui.Ensure()
	r.UIURL = ui.URL()
	r.UIEnabled = ui.Enabled()

	if args.watch {
		ctx, cancel, _ := runContext(sigCh)
		err := r.RunWatch(ctx, args.watchSession)
		cancel()
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			return 1
		}
		return 0
	}
	if args.retro {
		ctx, cancel, stop := runContext(sigCh)
		code, err := r.RunRetro(ctx)
		cancel()
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			return 1
		}
		if code == 130 {
			code = stop.exitCode()
		}
		return code
	}

	prompt := strings.TrimSpace(strings.Join(args.promptWords, " "))
	opts := runner.Options{Provider: provider, Model: model,
		Minimal: args.minimal, Timeout: args.timeout}
	if prompt != "" && args.hasCompare {
		ctx, cancel, stop := runContext(sigCh)
		code, runErr := r.RunCompare(ctx, prompt, args.compare, args.minimal,
			args.timeout, repeat, args.race)
		cancel()
		if runErr != nil {
			fmt.Fprintln(os.Stderr, runErr)
			return 1
		}
		if code == 130 {
			code = stop.exitCode()
		}
		return code
	}
	if prompt != "" {
		ctx, cancel, stop := runContext(sigCh)
		rep, runErr := r.RunPrompt(ctx, prompt, opts)
		cancel()
		if runErr != nil {
			fmt.Fprintln(os.Stderr, runErr)
			return 1
		}
		status := ""
		if rep.Status != nil {
			status = *rep.Status
		}
		if status == "interrupted" {
			return stop.exitCode()
		}
		return runner.ExitCodeFor(status)
	}

	contextLabel := "full"
	if args.minimal {
		contextLabel = "minimal"
	}
	mode := "single"
	if args.hasCompare {
		mode = args.compare
	}
	if mode == "single" {
		fmt.Printf("Model: %s/%s (%s context). Type a prompt, /quit to exit.%s\n",
			provider, model, contextLabel, r.UISuffix())
	} else {
		fmt.Printf("%s. Type a prompt, /mode to switch, /quit to exit.%s\n",
			runner.DescribeMode(mode), r.UISuffix())
	}
	reader := bufio.NewReader(os.Stdin)
	for {
		promptStr := "muse> "
		if mode != "single" {
			promptStr = "muse[" + mode + "]> "
		}
		fmt.Print(promptStr)
		line, sig := readLine(reader, sigCh)
		if sig != nil {
			fmt.Println()
			if sig != os.Interrupt {
				return exitForSignal(sig)
			}
			break
		}
		if line == nil {
			fmt.Println()
			break
		}
		result := runner.HandleCommand(*line, mode)
		mode = result.Mode
		switch result.Action {
		case "quit":
			return 0
		case "message":
			fmt.Println(result.Text)
		case "prompt":
			ctx, cancel, stop := runContext(sigCh)
			var runErr error
			if mode == "single" {
				_, runErr = r.RunPrompt(ctx, result.Text, opts)
			} else {
				_, runErr = r.RunCompare(ctx, result.Text, mode,
					args.minimal, args.timeout, repeat, args.race)
			}
			cancel()
			if runErr != nil {
				fmt.Fprintln(os.Stderr, runErr)
			}
			if stop.sawNonInterrupt() {
				return stop.exitCode()
			}
			// A Ctrl+C that stopped the run was consumed by the
			// run context. The loop carries on.
		}
	}
	return 0
}

// stopSignals are the signals that stop a run: Ctrl+C plus
// SIGTERM and SIGHUP, so the launcher no longer orphans the
// agent when it is killed. SIGHUP is left alone when it was
// already ignored, so nohup still works.
func stopSignals() []os.Signal { return stopSignalsWith(signal.Ignored) }

// stopSignalsWith takes the ignored check as an argument, so
// tests can cover the nohup case without mutating the test
// process. signal.Reset does not undo signal.Ignore, so a test
// that ignored SIGHUP for real would leave it ignored for every
// child it spawns later.
func stopSignalsWith(ignored func(os.Signal) bool) []os.Signal {
	sigs := []os.Signal{os.Interrupt, syscall.SIGTERM}
	if !ignored(syscall.SIGHUP) {
		sigs = append(sigs, syscall.SIGHUP)
	}
	return sigs
}

// exitForSignal maps a stop signal onto the shell convention:
// Ctrl+C is 130, SIGTERM is 143 and SIGHUP is 129.
func exitForSignal(sig os.Signal) int {
	switch sig {
	case syscall.SIGTERM:
		return 143
	case syscall.SIGHUP:
		return 129
	default:
		return 130
	}
}

// stopInfo records which signal stopped the run, so the
// launcher exit follows the shell convention while the stored
// status stays interrupted.
type stopInfo struct {
	sig atomic.Value // os.Signal, unset when no signal arrived
}

func (s *stopInfo) note(sig os.Signal) { s.sig.Store(sig) }

func (s *stopInfo) signal() os.Signal {
	if v := s.sig.Load(); v != nil {
		if sig, ok := v.(os.Signal); ok {
			return sig
		}
	}
	return nil
}

// exitCode is 130 when no signal arrived, for the plain
// Ctrl+C path the runner tests exercise without a launcher.
func (s *stopInfo) exitCode() int {
	if sig := s.signal(); sig != nil {
		return exitForSignal(sig)
	}
	return 130
}

// sawNonInterrupt reports a SIGTERM or SIGHUP stop. The prompt
// loop exits on those and carries on after Ctrl+C.
func (s *stopInfo) sawNonInterrupt() bool {
	switch s.signal() {
	case syscall.SIGTERM, syscall.SIGHUP:
		return true
	default:
		return false
	}
}

func readLine(reader *bufio.Reader, sigCh <-chan os.Signal) (*string, os.Signal) {
	type result struct {
		line string
		err  error
	}
	ch := make(chan result, 1)
	go func() {
		line, err := reader.ReadString('\n')
		ch <- result{line, err}
	}()
	select {
	case sig := <-sigCh:
		return nil, sig
	case res := <-ch:
		if res.err != nil && res.line == "" {
			return nil, nil
		}
		line := strings.TrimRight(res.line, "\n")
		return &line, nil
	}
}

// runContext cancels when the next stop signal lands on sigCh,
// recording which signal arrived for the launcher exit code.
func runContext(sigCh <-chan os.Signal) (context.Context, context.CancelFunc, *stopInfo) {
	ctx, cancel := context.WithCancel(context.Background())
	stop := &stopInfo{}
	go func() {
		select {
		case sig := <-sigCh:
			stop.note(sig)
			cancel()
		case <-ctx.Done():
		}
	}()
	return ctx, cancel, stop
}

func runServe() int {
	port, message := server.UsePort()
	if message != "" {
		fmt.Println(message)
		return 2
	}
	dataDir := runner.ResolveDataDir()
	srv := server.New(server.Config{DataDir: dataDir, WebFS: webui.Files(), Port: port})
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		fmt.Fprintln(os.Stderr, "Could not start the server:", err)
		return 1
	}
	srv.SetPort(port)
	if err := runner.WritePidfile(dataDir, port); err != nil {
		fmt.Fprintln(os.Stderr, "Could not write the server pidfile:", err)
	}
	defer runner.RemovePidfile(port)
	httpServer := &http.Server{Handler: srv.Handler()}
	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	go func() {
		<-sigCh
		_ = httpServer.Close()
	}()
	if err := httpServer.Serve(ln); err != nil && err != http.ErrServerClosed {
		if strings.Contains(err.Error(), "use of closed network connection") {
			return 0
		}
		fmt.Fprintln(os.Stderr, "Server stopped:", err)
		return 1
	}
	return 0
}
