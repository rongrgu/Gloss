"""Write backend/gloss/released_prompts.json: the hash of every version of every runtime prompt in git history plus
the working tree. `seed_workspace` (config.py) uses it to tell a prompt a user edited from one Gloss shipped.

    uv run python scripts/released_prompts.py
"""

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


hashes = set()
for commit in git("log", "--format=%H", "--", "claude_workspace").split():
    for f in git("ls-tree", "-r", "--name-only", commit, "claude_workspace").splitlines():
        if f.endswith(".md") and "/courses/" not in f:
            data = subprocess.run(["git", "show", f"{commit}:{f}"], cwd=ROOT, capture_output=True, check=True).stdout
            hashes.add(hashlib.sha256(data).hexdigest())
for f in (ROOT / "claude_workspace").rglob("*.md"):
    if "courses" not in f.parts:
        hashes.add(hashlib.sha256(f.read_bytes()).hexdigest())
out = ROOT / "backend/gloss/released_prompts.json"
out.write_text(json.dumps(sorted(hashes), indent=0) + "\n")
print(f"{len(hashes)} prompt versions -> {out.relative_to(ROOT)}")
