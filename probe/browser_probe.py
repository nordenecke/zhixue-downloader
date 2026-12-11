import os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, ".")
from zx import chrome
exe, label = chrome.find_browser()
print("find_browser:", exe, label)
print("chrome candidates:", [str(Path(os.path.expandvars(p))) for p in chrome.CHROME_CANDIDATES][:3])
print("exists:", Path(exe).exists())
args = [str(exe), "--headless=new", "--remote-debugging-port=9333",
        f"--user-data-dir={chrome.default_profile_dir()}", "--no-first-run", "about:blank"]
proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(4)
print("alive:", proc.poll() is None, "rc:", proc.returncode)
try:
    print("port:", chrome._http_json(9333, "/json/version", timeout=3).get("Browser"))
except Exception as exc:
    print("port err:", exc)
proc.kill()
