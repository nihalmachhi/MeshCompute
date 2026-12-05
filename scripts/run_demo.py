"""Submit a small word-count workload to a running local coordinator."""

import json
import urllib.request

from meshcompute.core.settings import get_settings

settings = get_settings()
if not settings.admin_token:
    raise SystemExit("Set MESH_COMPUTE_ADMIN_TOKEN before submitting the demo job.")

payload = {
    "job_type": "word_count",
    "input_ref": "sample.txt",
    "options": {"chunk_bytes": 64},
}
request = urllib.request.Request(
    f"{settings.coordinator_url}/api/v1/jobs",
    data=json.dumps(payload).encode(),
    headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.admin_token}",
    },
    method="POST",
)
with urllib.request.urlopen(request, timeout=10) as response:
    print(response.status, response.read().decode())
