import socket
import threading
import webbrowser
import os
import sys

HOSTED_UI = "https://neuroanatomy.github.io/matchmaker/"


def find_free_port(start=5000, end=5010):
    for port in range(start, end):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"No free port found in range {start}–{end}")


class _QuietAccessLog:
    """Drop routine successful GET lines (health checks, job polling, file loads) from the
    request log. Anything else (POST/PUT/DELETE, errors, redirects) is still shown."""

    def filter(self, record):
        import re
        msg = re.sub(r"\x1b\[[0-9;]*m", "", record.getMessage())  # werkzeug may colour status codes
        if "development server" in msg or "Press CTRL+C" in msg or "Running on" in msg:
            return False  # startup chatter; cli.main() prints its own summary
        return not ('"GET ' in msg and (msg.rstrip().endswith(" 200 -") or msg.rstrip().endswith(" 304 -")))


def _quiet_server_output(verbose):
    if verbose:
        return
    import logging
    logging.getLogger("werkzeug").addFilter(_QuietAccessLog())
    # Flask's "development server" banner is noise for a local single-user tool
    import flask.cli
    flask.cli.show_server_banner = lambda *a, **k: None


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="matchmaker", description="Start the Match Maker backend.")
    ap.add_argument("--local", action="store_true",
                    help="open the UI served by the local server instead of the hosted one on GitHub Pages")
    ap.add_argument("--no-browser", action="store_true", help="start the server without opening a browser")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="show every request and Flask's startup banner")
    args = ap.parse_args()
    _quiet_server_output(args.verbose)

    # Resolve the data root: directory where the user launched matchmaker,
    # or the repo root when running with `python -m matchmaker`.
    data_root = os.environ.get("MATCHMAKER_ROOT", os.getcwd())

    port = int(os.environ["MATCHMAKER_PORT"]) if "MATCHMAKER_PORT" in os.environ else find_free_port()
    url = f"http://localhost:{port}"
    ui_url = url if args.local else f"{HOSTED_UI}?port={port}"

    print(f"Match Maker {__import__('matchmaker').__version__}")
    print(f"Data root : {data_root}")
    print(f"Server    : {url}")
    print(f"UI        : {ui_url}")
    print("Ready. Press Ctrl-C to stop.")

    from matchmaker.server import create_app
    app = create_app(data_root=data_root)

    # Open browser after a short delay so the server is ready. 0.8s is a fixed
    # guess (not a readiness poll) — long enough for Flask to bind the port on
    # a typical machine without adding a noticeable startup delay.
    def _open():
        import time
        time.sleep(0.8)
        webbrowser.open(ui_url)

    if not args.no_browser:
        threading.Thread(target=_open, daemon=True).start()

    try:
        app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
