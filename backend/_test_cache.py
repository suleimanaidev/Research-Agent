import json
import sys
import time
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = "http://localhost:8000"


def run(topic, force_refresh=False):
    body = json.dumps({"topic": topic, "force_refresh": force_refresh}).encode()
    req = urllib.request.Request(
        f"{BASE}/research", data=body, method="POST",
        headers={"Content-Type": "application/json"},
    )
    events = []
    t0 = time.time()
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
                    events.append(json.loads(data))
                except Exception:
                    pass
    elapsed = time.time() - t0
    kinds = [e.get("event") for e in events]
    return elapsed, kinds


topic = "Impact of AI on education"

print("=== 1st run (expect full research) ===")
t1, k1 = run(topic)
print(f"  time: {t1:.1f}s | events: {k1}")

print("\n=== 2nd run (expect cache hit) ===")
t2, k2 = run(topic)
print(f"  time: {t2:.1f}s | events: {k2}")

print(f"\nRESULT: {'CACHE WORKS' if ('cache_hit' in k2 and t2 < 5) else 'CHECK LOG'}")
