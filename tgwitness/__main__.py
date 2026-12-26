import argparse
import os
import sys
import threading
from pathlib import Path

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
COMMANDS_HELP = """commands:
  setup                 Choose how to open the panel
  open                  Show the panel address and access key
  status                Show whether the panel is running and its address
  start, stop, restart  Control the panel service or background process
  logs                  Show recent panel logs
  doctor                Check the installation, storage, keys and port
  guide, paths          Operator guide; program and data locations
  token rotate          Replace the administrator access key
  tunnel on|off|restart|status
                        Control the temporary HTTPS link
  verify ARCHIVE        Check a signed export, report or proof offline
  index, search, context, messages, stats, export
                        Read the saved journal from the command line
  backup FOLDER         Copy the data directory while the panel keeps running
  verify-backup FOLDER  Check a backup folder against its manifest
  renew FILE            Add a new archive time stamp to a signed PDF or ASiC-E

Commands from setup to tunnel need a copy installed by install.sh or install.ps1.
Details: tgwitness COMMAND --help
Without a command, an installed copy opens its panel; otherwise the panel server starts."""


def should_open_browser(host, no_browser, environ=os.environ, interactive=None):
    if interactive is None:

        interactive = all(stream is not None and getattr(stream, "isatty", lambda: False)()
                          for stream in (sys.stdin, sys.stdout))
    return interactive and host in LOOPBACK and not no_browser and not environ.get("TGWITNESS_NO_BROWSER")


def open_when_ready(url, host, port, token_file=None, timeout=60):
    import socket
    import time
    import webbrowser
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                break
        except OSError:
            time.sleep(0.3)
    else:
        return False
    if token_file is not None and token_file.is_file():
        print("Panel token:", token_file.read_text(encoding="utf-8").strip(), flush=True)
    webbrowser.open(url)
    return True


def raise_open_files(limit=65536):
    try:
        import resource
    except ImportError:
        return None
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    ceiling = limit if hard == resource.RLIM_INFINITY else min(hard, limit)
    if soft == resource.RLIM_INFINITY or soft >= ceiling:
        return soft
    for wanted in (ceiling, min(ceiling, 10240)):
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
            return wanted
        except (ValueError, OSError):
            continue
    return soft


def banner(demo, stream=None):
    from . import __version__
    stream = stream or sys.stdout
    if not (stream and getattr(stream, "isatty", lambda: False)()):
        print("TgWitness")
        return
    from .verify import Console
    console = Console(stream, color=not os.environ.get("NO_COLOR"))
    console.banner("TgWitness " + __version__ + ("  · demo" if demo else ""),
                   "Telegram evidence workspace · signed · self-hosted")


SERVICE_COMMANDS = ("setup", "open", "status", "start", "stop", "restart", "logs", "doctor", "guide", "paths", "token", "tunnel")


def main():
    from . import __version__
    from .cli import COMMANDS
    if sys.argv[1:2] and sys.argv[1] in SERVICE_COMMANDS:
        raise SystemExit("tgwitness " + sys.argv[1] + " needs a copy installed by install.sh or install.ps1; this copy runs the "
                         "panel server directly.\nUse 'tgwitness --check' to check this installation, 'tgwitness' to start the "
                         "panel and 'tgwitness --help' for the other options.")
    if sys.argv[1:2] == ["verify"]:
        from .verify import main as verify
        sys.argv = ["tgwitness verify", *sys.argv[2:]]
        raise SystemExit(verify())
    if sys.argv[1:2] and sys.argv[1] in COMMANDS:
        from .cli import main as command
        raise SystemExit(command(sys.argv[1:]))
    parser = argparse.ArgumentParser(prog="tgwitness", description="TgWitness observation journal", epilog=COMMANDS_HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("TGWITNESS_HOST", "127.0.0.1"),
                        help="Listen address (default 127.0.0.1, env TGWITNESS_HOST). Expose remotely only behind HTTPS")
    parser.add_argument("--port", type=int, default=os.environ.get("TGWITNESS_PORT", "8787"),
                        help="Listen port (default 8787, env TGWITNESS_PORT)")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="Data directory (default data/live, or data/demo with --demo; env TGWITNESS_DATA)")
    parser.add_argument("--demo", action="store_true", help="Use a separate synthetic journal; Telegram login disabled")
    parser.add_argument("--version", action="version", version="TgWitness " + __version__, help="Show the version and exit")
    parser.add_argument("--check", action="store_true", help="Check local installation, storage, keys and port; do not start")
    parser.add_argument("--json", action="store_true", help="JSON output for --check")
    parser.add_argument("--no-browser", action="store_true",
                        help="Do not open the panel in a browser (env TGWITNESS_NO_BROWSER)")
    parser.add_argument("--watch", action="store_true",
                        help="Open the public channels page, which needs no Telegram account, instead of the panel")
    args = parser.parse_args()
    root = (args.data_dir or Path(os.environ.get("TGWITNESS_DATA", "data/demo" if args.demo else "data/live"))).resolve()
    journal = root / "journal.sqlite3"
    writable = os.access(root, os.W_OK) and (not journal.exists() or os.access(journal, os.W_OK))
    if not args.check and root.is_dir() and not writable:
        print("This data directory is read-only: " + str(root) + "\nThe panel writes to it. Read it with "
              "`tgwitness stats --data-dir DIR` or `tgwitness messages --data-dir DIR`, or copy it to a writable folder.",
              file=sys.stderr)
        raise SystemExit(3)
    if args.check:
        from .doctor import inspect_environment, print_report
        report = inspect_environment(root, args.host, args.port)
        print_report(report, args.json)
        raise SystemExit(0 if report["ready"] else 1)
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    if root.exists():
        from .security import InstanceLock
        try:
            InstanceLock(root).close()
        except RuntimeError:
            print("This data directory is already open in another TgWitness: " + str(root)
                  + "\nOpen that panel, stop it first, or choose another folder with --data-dir.", file=sys.stderr)
            raise SystemExit(3)
        except OSError:
            pass
    raise_open_files()
    import uvicorn
    from .app import create_app
    from .logging_config import server_logging
    from .middleware import KEEP_ALIVE_SECONDS
    banner(args.demo)
    host ="127.0.0.1" if args.host == "0.0.0.0" else "[" + args.host + "]" if ":" in args.host else args.host
    url = "http://" + host + ":" + str(args.port)
    print("Panel: " + url)
    print("Data directory:", root)
    if args.demo:
        print("Local demo opens without copying a token. Real account authorization is disabled.")
        print("For remote demo access, read", root / "panel-token.txt", "after startup.")
    else:
        print("Panel token: read", root / "panel-token.txt", "after startup (or use TGWITNESS_TOKEN).")
    print("For remote access, place the panel behind HTTPS or use an SSH tunnel.", flush=True)
    if should_open_browser(args.host, args.no_browser):
        print("Opening the panel in your browser. Keep this window open while observing.", flush=True)
        threading.Thread(target=open_when_ready, daemon=True,
                         args=(url + "/watch" if args.watch else url, args.host, args.port, None if args.demo else root / "panel-token.txt")).start()
    from .workers import responsive_threads
    responsive_threads()
    uvicorn.run(create_app(root, demo=args.demo), host=args.host, port=args.port, workers=1,
                access_log=False, log_level="info", log_config=server_logging(root),
                timeout_keep_alive=KEEP_ALIVE_SECONDS, proxy_headers=False)


if __name__ == "__main__":
    main()
