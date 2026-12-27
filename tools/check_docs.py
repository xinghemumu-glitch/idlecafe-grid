"""Check Markdown links, heading anchors, fenced blocks and JSON examples offline."""

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", "local", "private", ".mypy_cache", ".pytest_cache"}


def markdown_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*.md"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        files.append(path)
    return sorted(files)


def slugify(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[^\w\s\-]", "", text, flags=re.UNICODE)
    return text.replace(" ", "-")


def anchors_for(content: str) -> set[str]:
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    in_fence = False
    for line in content.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not match:
            continue
        base = slugify(match.group(1))
        count = seen.get(base, 0)
        seen[base] = count + 1
        anchors.add(base if count == 0 else f"{base}-{count}")
    return anchors


def main() -> None:
    files = markdown_files()
    anchor_cache: dict[Path, set[str]] = {}
    links = 0
    anchors_checked = 0
    errors: list[str] = []

    def anchors_of(path: Path) -> set[str]:
        if path not in anchor_cache:
            anchor_cache[path] = anchors_for(path.read_text(encoding="utf-8"))
        return anchor_cache[path]

    for page in files:
        content = page.read_text(encoding="utf-8")
        parts = re.split(r"^```", content, flags=re.M)
        if len(parts) % 2 == 0:
            errors.append(f"{page}: unclosed code fence")
        for block in parts[1::2]:
            if block.startswith("json\n"):
                try:
                    json.loads(block[5:])
                except ValueError as exc:
                    errors.append(f"{page}: {exc}")
        for link in re.findall(r"\]\(([^)]+)\)", "\n".join(parts[::2])):
            if link.startswith("<") and link.endswith(">"):
                link = link[1:-1]
            if " " in link and not link.startswith(("http://", "https://")):
                link = link.split(" ")[0]  # optional title
            url = urlsplit(link)
            if url.scheme or link.startswith("//"):
                continue
            if not url.path:
                if not url.fragment:
                    continue
                dest = page
            else:
                dest = (page.parent / unquote(url.path)).resolve()
                if not dest.is_relative_to(ROOT) or not dest.exists():
                    errors.append(f"{page}: missing or out-of-tree link {link}")
                    continue
                links += 1
            if url.fragment and dest.is_file() and dest.suffix.lower() == ".md":
                anchors_checked += 1
                fragment = unquote(url.fragment).lower()
                if fragment not in anchors_of(dest):
                    errors.append(f"{page}: missing heading anchor #{url.fragment} in {dest}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(files)} Markdown files, {links} relative links and {anchors_checked} heading anchors.")


if __name__ == "__main__":
    main()
