---
name: website-content-and-maintenance
description: "v0.1.0 Draft, edit, and verify website posts, landing pages, SEO titles/descriptions, internal links, and post-update preview checks without breaking existing layouts."
license: MIT
metadata:
  version: "0.1.0"
  repository: https://github.com/JesseRaber/web-builder
---

# Website Content & Maintenance

**Version:** 0.1.0 · **Plugin:** Web Builder Starter (`https://github.com/JesseRaber/web-builder`) · **Author:** Jesse Raber (`https://jesseraber.net`)

Report on load as: **Loaded Website Content & Maintenance v0.1.0 (SKILL.md at <path you loaded>)**.

**Use when:** "update this web page", "draft a new article or service page", or "refresh page metadata and internal links".

## Checklist workflow

1. **Inspect the current page before editing:** Record the current URL slug, publish status, page builder or editor format, existing title tag, meta description, canonical URL, and outbound/inbound internal links.
2. **Preserve layout and URL stability:** Keep working URL slugs stable unless a permanent `301` redirect is planned. Match the existing editor format (block editor, Markdown, or template fields) instead of mixing incompatible markup.
3. **Write clear, task-focused copy and metadata:** Align the visible `H1`, `<title>`, meta description, and subheadings around one clear user topic, and add natural internal links to related pages.
4. **Verify both saved fields and rendered HTML:** After saving a draft or live update, check the rendered page preview to confirm the `<title>`, meta description, canonical tag, images, and layout actually appear as intended after cache refresh.

## Evidence discipline

- Separate verified facts (directly observed files, URLs, HTTP responses, or user exports) from inferences and unchecked items.
- Never invent traffic volumes, rankings, conversion counts, or third-party metrics; label missing measurements `UNKNOWN`.
- Propose live site edits, redirects, or publishing steps clearly and wait for explicit site-owner approval before mutating live production systems.
