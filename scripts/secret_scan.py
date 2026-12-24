"""Secret scan of the working tree and the whole git history. Prints file and pattern name, never the value.
Exit 1 if anything is found. Run before every push: python scripts/secret_scan.py"""
import re, subprocess, sys

PATTERNS = {
    "groq key": r"gsk_[A-Za-z0-9]{20,}", "xai key": r"xai-[A-Za-z0-9]{20,}", "google key": r"AIza[0-9A-Za-z_-]{30,}",
    "openai/anthropic key": r"\bsk-[A-Za-z0-9_-]{20,}", "github token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})",
    "aws key": r"\bAKIA[0-9A-Z]{16}\b", "slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}", "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "jwt": r"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}", "url with password": r"https?://[^/\s:@]+:[^/\s:@]+@",
    "bearer": r"(?i)bearer\s+[A-Za-z0-9_\-.=]{24,}",
    "assigned secret": r"(?i)(?:api[_-]?key|secret|token|password)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-/+]{24,}",
}
RX = {k: re.compile(v) for k, v in PATTERNS.items()}
FORBIDDEN = re.compile(r"(^|/)(\.env(\..*)?|.*\.(key|pem|p12|pfx))$")


def git(*a):
    return subprocess.run(["git", *a], capture_output=True, check=True).stdout.decode("utf-8", "replace")


found = set()
for f in git("ls-files", "-co", "--exclude-standard").splitlines():
    if FORBIDDEN.search(f):
        found.add((f, "forbidden file")); continue
    try:
        text = open(f, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    found |= {(f, k) for k, r in RX.items() if r.search(text)}
where = "?"
for line in git("log", "--all", "-p", "--format=commit %h").splitlines():
    if line.startswith("commit "):
        where = line[7:]
    elif line.startswith("+++ b/") and FORBIDDEN.search(line[6:]):
        found.add((where, "forbidden file in history"))
    elif line[:1] in "+-":
        found |= {(f"history {where}", k) for k, r in RX.items() if r.search(line)}
for w, k in sorted(found):
    print("FOUND", k, "in", w)
print("secret scan:", "FAILED" if found else "clean", f"({len(PATTERNS)} patterns, tree and history)")
sys.exit(bool(found))
