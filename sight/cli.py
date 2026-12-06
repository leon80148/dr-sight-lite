"""CLI entry point for Dr Sight Lite."""
import argparse
import os
import threading
import time
import webbrowser


def main():
    parser = argparse.ArgumentParser(description="Dr Sight Lite — Pure-CPU Fundus AI Screening & Reporting Workstation")
    parser.add_argument("--host", default=None, help="Bind address (default: 127.0.0.1; use 0.0.0.0 for LAN)")
    parser.add_argument("--port", type=int, default=None, help="Port number (default: 8765)")
    parser.add_argument("--lan", action="store_true", help="Bind to 0.0.0.0 for local-network access")
    parser.add_argument("--research", action="store_true", help="Show advanced/research UI controls")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open web UI in default browser")
    args = parser.parse_args()

    if args.lan:
        os.environ["SIGHT_HOST"] = "0.0.0.0"
    elif args.host:
        os.environ["SIGHT_HOST"] = args.host
    if args.port:
        os.environ["SIGHT_PORT"] = str(args.port)
    if args.research:
        os.environ["SIGHT_RESEARCH_UI"] = "1"

    import uvicorn
    from app import app
    from sight import config as cfg

    if args.open_browser:
        url = f"http://127.0.0.1:{cfg.PORT}"
        threading.Thread(target=lambda: (time.sleep(2.0), webbrowser.open(url)), daemon=True).start()

    uvicorn.run(app, host=cfg.HOST, port=cfg.PORT, log_level="info")


if __name__ == "__main__":
    main()
