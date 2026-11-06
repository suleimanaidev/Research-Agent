import json
import re
import sys
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = "http://localhost:8000"
topic = "Impact of renewable energy on climate change"

body = json.dumps({"topic": topic, "force_refresh": True}).encode()
req = urllib.request.Request(f"{BASE}/research", data=body, method="POST",
                             headers={"Content-Type": "application/json"})

report = ""
with urllib.request.urlopen(req, timeout=180) as resp:
    buffer = b""
    for chunk in iter(lambda: resp.read(1024), b""):
        buffer += chunk
        while b"\n\n" in buffer:
            raw, buffer = buffer.split(b"\n\n", 1)
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                continue
            try:
                evt = json.loads(data)
            except Exception:
                continue
            if evt.get("event") == "complete":
                report = evt.get("report", "")

# Check for inline citation markers [n]
citations = re.findall(r"\[\d+\]", report)
print("Report length:", len(report))
print("Inline citations found:", len(citations))
print("Sample citations:", citations[:15] if citations else "NONE")

# Show a snippet around the first citation
m = re.search(r"\[\d+\]", report)
if m:
    start = max(0, m.start() - 80)
    end = min(len(report), m.end() + 80)
    print("\nSnippet around first citation:")
    print("  ...", report[start:end].replace("\n", " "), "...")

print("\nSources section snippet:")
idx = report.find("## Sources")
if idx >= 0:
    print(report[idx:idx+300])
