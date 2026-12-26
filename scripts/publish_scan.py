"""Secret and personal-data scan of everything a publication would contain: every blob reachable from any ref, commit metadata, and
the files that are tracked or would be added. Values are never printed - only the kind, the place and a masked sample.

    python scripts/publish_scan.py [--report out.json]

It finds the values of this installation's own secret files exactly, and other material by pattern. A pattern scan can miss things."""
from __future__ import annotations

import argparse
import collections
import io
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATTERNS = {
    "private key": rb"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY",
    "vendor API key": rb"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})",
    "JSON web token": rb"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}",
    "bearer token literal": rb"Bearer [A-Za-z0-9_\-]{32,}",
    "password in a connection URL": rb"(?:postgres(?:ql)?(?:\+asyncpg)?|mysql|amqp|redis)://[^\s:/@'\"{}$<>]+:[^\s@'\"{}$<>]{6,}@",
    "e-mail address outside reserved domains": rb"\b[A-Za-z0-9._%+-]+@(?![A-Za-z0-9.-]*(?:example|\.test\b|\.invalid\b|\.local\b|localhost))[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b",
    "Windows user profile path": rb"(?i)[A-Z]:\\{1,2}Users\\{1,2}(?!Public\b|<|%)[A-Za-z0-9._-]+",
}


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def own_secrets() -> dict[bytes, str]:
    """Every value of 8 characters or more in any local secrets or .env file, mapped to 'file:NAME'."""
    out: dict[bytes, str] = {}
    files = [p for d in (ROOT / "infra" / "compose").glob("secrets*") for p in d.glob("*.env")] + list(ROOT.glob(".env*"))
    for f in files:
        if f.name.endswith(".example") or f.name == "deploy.env":
            continue
        for line in f.read_bytes().splitlines():
            name, sep, value = line.partition(b"=")
            value = value.strip().strip(b"'\"")
            if sep and len(value) >= 8 and re.search(rb"(?i)key|token|pass|secret|pwd|_url", name):
                out[value] = f"{f.relative_to(ROOT).as_posix()}:{name.decode()}"
                if (m := re.search(rb"://[^:/@]+:([^@]{6,})@", value)):
                    out[m.group(1)] = f"{f.relative_to(ROOT).as_posix()}:{name.decode()} (password part)"
    return out


def mask(found: bytes) -> str:
    text = found.decode("utf-8", "replace")
    return f"{text[:4]}...{text[-2:]} ({len(text)} chars)"


def scan(data: bytes, secrets: dict[bytes, str]) -> list[tuple[str, str]]:
    hits = [("THIS INSTALLATION'S SECRET " + name, "[not shown]") for value, name in secrets.items() if value in data]
    for kind, pattern in PATTERNS.items():
        hits += [(kind, mask(m)) for m in sorted(set(re.findall(pattern, data, re.I if kind.startswith("e-mail") else 0)))[:20]]
    return hits


def blobs():
    """(sha, path, bytes) of every blob reachable from any ref, then every untracked, not ignored file."""
    names = {}
    for line in git("rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines():
        sha, _, path = line.partition(" ")
        names[sha] = path
    raw = subprocess.run(["git", "-C", str(ROOT), "cat-file", "--batch"], input="\n".join(names).encode(), check=True, capture_output=True).stdout
    stream = io.BytesIO(raw)
    while header := stream.readline():
        sha, kind, size = header.decode().split()
        body = stream.read(int(size))
        stream.read(1)
        if kind == "blob":
            yield sha, names.get(sha, "?"), body
    for path in git("ls-files", "--others", "--exclude-standard", "-z").decode().split("\0"):
        if path:
            yield "untracked", path, (ROOT / path).read_bytes()


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--report")
    a = args.parse_args()
    secrets = own_secrets()
    found: dict[str, set] = collections.defaultdict(set)
    count = 0
    for _sha, path, body in blobs():
        count += 1
        for kind, sample in scan(body, secrets):
            found[kind].add((path, sample))
    for kind, sample in scan(git("log", "--all", "--format=%an <%ae>%n%cn <%ce>%n%B"), secrets):
        found[kind].add(("(commit metadata)", sample))
    print(f"scanned {count} file versions and the commit metadata; {len(secrets)} local secret values looked for")
    for kind, places in sorted(found.items()):
        paths = sorted({p for p, _ in places})
        print(f"\n{kind}: {len(paths)} file(s); samples {sorted({s for _, s in places})[:6]}")
        for p in paths[:8]:
            print(f"    {p}")
    if not found:
        print("nothing found")
    if a.report:
        pathlib.Path(a.report).write_text(json.dumps({k: sorted(map(list, v)) for k, v in found.items()}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
