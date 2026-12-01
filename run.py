"""
run.py — StockVision Launcher

Starts the FastAPI server via Uvicorn and opens the browser.
Usage: python run.py
"""

import os
import sys
import time
import webbrowser
import threading
import subprocess

HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"

BACKEND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend")


def open_browser():
    """Wait a moment for the server to start, then open the browser."""
    time.sleep(2.5)
    print(f"\n  >>  Opening browser at {URL}\n")
    webbrowser.open(URL)


def main():
    print(f"  >>  Starting server on {URL}")
    print(f"  ->  Backend: {BACKEND_DIR}")
    print(f"  **  Press Ctrl+C to stop\n")

    # Open browser in background thread
    threading.Thread(target=open_browser, daemon=True).start()

    # Launch uvicorn
    try:
        import uvicorn
        os.chdir(BACKEND_DIR)
        sys.path.insert(0, BACKEND_DIR)
        uvicorn.run("main:app", host=HOST, port=PORT, reload=True, log_level="info")
    except ImportError:
        print("  !!  uvicorn not found. Install dependencies first:")
        print("      pip install -r backend/requirements.txt")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n  --  Server stopped. Goodbye!")


if __name__ == "__main__":
    main()
