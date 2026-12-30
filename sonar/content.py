"""Markdown content: static pages (about, help, legal, pricing, docs) and blog posts.

Files live in content/pages/<slug>.md and content/blog/<slug>.md, each starting
with a small front-matter block:

    ---
    title: About
    description: One line for search results.
    date: 2026-11-17          (blog only)
    category: Guides          (blog only)
    ---

Placeholders like {app}, {base_url}, {support_email} are filled from settings,
so the same files work before and after the company details are final.
The raw Markdown is also served to AI crawlers (Accept: text/markdown or .md).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import markdown as md

from sonar.settings import get_settings

ROOT = Path(__file__).resolve().parent.parent / "content"


@dataclass
class Doc:
    slug: str
    title: str
    description: str
    body_md: str
    date: date | None = None
    category: str = ""

    @property
    def html(self) -> str:
        return md.markdown(self.body_md, extensions=["tables", "fenced_code", "sane_lists", "toc"])

    @property
    def toc(self) -> list[tuple[str, str]]:
        """(anchor, title) for each second-level heading, matching the ids the toc extension writes."""
        conv = md.Markdown(extensions=["toc"])
        conv.convert(self.body_md)
        return [(t["id"], t["name"]) for t in getattr(conv, "toc_tokens", []) if t.get("level") == 2]

    def as_markdown(self, canonical: str) -> str:
        head = f"---\ntitle: \"{self.title}\"\ndescription: \"{self.description}\"\ncanonical: {canonical}\n"
        if self.date:
            head += f"last-updated: {self.date.isoformat()}\n"
        return head + "---\n\n# " + self.title + "\n\n" + self.body_md


def _fill(text: str) -> str:
    s = get_settings()
    return (text.replace("{app}", s.app_name).replace("{base_url}", s.base_url)
            .replace("{support_email}", s.support_email).replace("{legal_entity}", s.legal_entity)
            .replace("{legal_city}", s.legal_city).replace("{free_applies}", str(s.free_applies_per_day))
            .replace("{free_links}", str(s.free_apply_links_per_week))
            .replace("{free_contacts}", str(s.free_contacts))
            .replace("{starter_contacts}", str(s.starter_contacts))
            .replace("{starter_links}", str(s.starter_apply_links_per_week)))


def _read(path: Path) -> Doc | None:
    if not path.exists():
        return None
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---\n"):
        head, _, body = raw[4:].partition("\n---\n")
        for line in head.splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip().strip('"')
    d = None
    if meta.get("date"):
        try:
            d = date.fromisoformat(meta["date"])
        except ValueError:
            d = None
    return Doc(slug=path.stem, title=_fill(meta.get("title", path.stem)), description=_fill(meta.get("description", "")),
               body_md=_fill(body.strip() + "\n"), date=d, category=meta.get("category", ""))


def page(slug: str) -> Doc | None:
    if not slug.replace("-", "").isalnum():
        return None
    return _read(ROOT / "pages" / f"{slug}.md")


def post(slug: str) -> Doc | None:
    if not slug.replace("-", "").isalnum():
        return None
    return _read(ROOT / "blog" / f"{slug}.md")


def posts() -> list[Doc]:
    out = [d for p in sorted((ROOT / "blog").glob("*.md")) if (d := _read(p))]
    return sorted(out, key=lambda d: d.date or date.min, reverse=True)


@lru_cache
def page_slugs() -> tuple[str, ...]:
    return tuple(sorted(p.stem for p in (ROOT / "pages").glob("*.md")))
