"""Check relative links, fenced blocks and JSON examples without network access."""

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    files = []
    for directory in (ROOT, ROOT / "docs", ROOT / "tools", ROOT / ".github", ROOT / "results"):
        files.extend(directory.glob("*.md"))
    links = 0
    errors = []
    for page in sorted(files):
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
            url = urlsplit(link)
            if url.scheme or not url.path:
                continue
            dest = (page.parent / unquote(url.path)).resolve()
            if not dest.is_relative_to(ROOT) or not dest.exists():
                errors.append(f"{page}: missing or out-of-tree link {link}")
            links += 1
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(files)} Markdown files and {links} relative links.")


if __name__ == "__main__":
    main()
