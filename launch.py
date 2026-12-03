#!/usr/bin/env python3
"""One tap: starts the input server (it also serves the user page) and opens it.

    python launch.py                  # practice: the controller moves a VIRTUAL arm, "Save here" stores its pose
    python launch.py --exe PATH --train --controller   # training on the REAL arm through Sam's exe: the sticks move it, "Save here" stores where it is
    python launch.py --exe PATH       # jobs on the real arm through Sam's exe (the sticks do nothing)
    python launch.py --fake-exe       # the same with a stand-in exe, nothing real moves (add --train to try the sticks)
    python launch.py --controller     # also open the controller window (Xbox/PS5 pad) for training
    python launch.py --local-only     # do not let other devices (a phone) connect
    python launch.py --no-open        # do not open a browser

The first time, Windows asks to allow Python through the firewall: allow it on private networks.
"""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))


def up(url, timeout=0.6):
    try:
        urllib.request.urlopen(url, timeout=timeout).read()
        return True
    except Exception:
        return False


def server_build(server_url):
    """The build id of an input server that is already running: None if none, "unknown" if it is too old to say."""
    try:
        return json.loads(urllib.request.urlopen(server_url + "/health", timeout=1.5).read()).get("build") or "unknown"
    except Exception:
        return None if not up(server_url + "/state") else "unknown"


def current_server_build():
    return hashlib.sha1(("server:%d" % os.stat(os.path.join(ROOT, "server.py")).st_size).encode()).hexdigest()[:7]


def lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--local-only", action="store_true", help="do not accept connections from other devices")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--train", action="store_true", help="with --exe: the controller's sticks move the real arm (for teaching box positions)")
    ap.add_argument("--controller", action="store_true", help="also start the controller window (controller_gui.py) that sends the pad's sticks to the server")
    ap.add_argument("--server-port", type=int, default=8000)
    ap.add_argument("--exe", help="drive the real arm through Sam's exe at this path")
    ap.add_argument("--fake-exe", action="store_true", help="use tools/fake_sam_exe.py instead of the real exe (a stand-in that checks the JSON and waits as long as the move would take; nothing real moves)")
    ap.add_argument("--exe-port", default="", help="the board's COM port, passed to the exe")
    ap.add_argument("--exe-baud", type=int, default=115200)
    ap.add_argument("--exe-args", default="", help="extra arguments after the exe's path (Sam's V2 takes none: the JSON, baud and port go on its standard input)")
    a = ap.parse_args()
    if a.fake_exe and not a.exe:
        a.exe, a.exe_args = sys.executable, '"%s"' % os.path.join(ROOT, "tools", "fake_sam_exe.py")
        a.exe_port = a.exe_port or "FAKE"
    server_url = "http://127.0.0.1:%d" % a.server_port
    proc, gui = None, None
    try:
        running = server_build(server_url)
        if running is not None and running != current_server_build():
            print("an older input server is running (%s, files are %s): replacing it" % (running, current_server_build()))
            try:
                urllib.request.urlopen(urllib.request.Request(server_url + "/shutdown", data=b"{}", method="POST"), timeout=3).read()
            except Exception:
                pass
            for _ in range(30):
                if not up(server_url + "/health"):
                    break
                time.sleep(0.2)
            else:
                print("could not stop the old input server: close its window (or end its python process) and run this again")
                return
        if up(server_url + "/health") or up(server_url + "/state"):
            print("input server already running on :%d" % a.server_port)
        else:
            cmd = [sys.executable, os.path.join(ROOT, "server.py"), "--port", str(a.server_port)]
            if a.local_only:
                cmd += ["--host", "127.0.0.1"]
            if a.exe:
                cmd += ["--ai", "train" if a.train else "exe", "--exe", a.exe, "--exe-port", a.exe_port, "--exe-baud", str(a.exe_baud), "--exe-args", a.exe_args]
            else:
                cmd += ["--ai", "train"]
            proc = subprocess.Popen(cmd, cwd=ROOT)
            for _ in range(50):
                if up(server_url + "/health"):
                    break
                time.sleep(0.2)
            else:
                raise SystemExit("the input server did not start")
        ip = None if a.local_only else lan_ip()
        if ip:
            print("On your phone (same WiFi): http://%s:%d" % (ip, a.server_port))
        if a.controller:
            gui = subprocess.Popen([sys.executable, os.path.join(ROOT, "controller_gui.py"), "--url", server_url + "/input"], cwd=ROOT)
        if not a.no_open:
            webbrowser.open(server_url + "/")
        if proc:
            print("Running. Close this window or press Ctrl+C to stop.")
            while proc.poll() is None:
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for k in (gui, proc):
            if k and k.poll() is None:
                k.terminate()
                try:
                    k.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    k.kill()


if __name__ == "__main__":
    main()
