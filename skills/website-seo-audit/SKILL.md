---
name: website-seo-audit
description: "v0.1.0 Audit technical and on-page SEO, HTTP status and redirect chains, canonical tags, robots rules, and XML sitemap vs. indexed URL coverage."
license: MIT
metadata:
  version: "0.1.0"
  repository: https://github.com/JesseRaber/web-builder
---

# Website SEO Audit

**Version:** 0.1.0 · **Plugin:** Web Builder Starter (`https://github.com/JesseRaber/web-builder`) · **Author:** Jesse Raber (`https://jesseraber.net`)

Report on load as: **Loaded Website SEO Audit v0.1.0 (SKILL.md at <path you loaded>)**.

**Use when:** "audit this website for SEO", "check my redirect chains and canonicals", or "compare my XML sitemap to indexed pages".

## Checklist workflow

1. **Bind the audit to one canonical site origin:** Confirm the exact protocol and domain (`https://...`) before reviewing crawls, sitemaps, or Search Console exports so staging or unrelated domains are not mixed together.
2. **Inspect HTTP status and redirect chains:** Check `first_status`, intermediate redirect hops, `final_url`, and `final_status`. Separate intentional permanent redirects (`301 -> 200` on the same site) and single-tool network hiccups from genuinely broken routes (`404`/`5xx`).
3. **Compare active XML sitemap URLs against indexed pages:** List URLs present in both the live sitemap and index report, legacy indexed URLs no longer in the sitemap, and live sitemap URLs missing from the index export (noting any 1,000-row export caps).
4. **Prioritize actionable fixes:** Group findings into high-impact blockers (broken canonical pages, accidental `noindex`, redirect loops), medium on-page improvements (missing titles, thin duplicates, orphan pages), and intentional exclusions to leave alone.

## Evidence discipline

- Separate verified facts (directly observed files, URLs, HTTP responses, or user exports) from inferences and unchecked items.
- Never invent traffic volumes, rankings, conversion counts, or third-party metrics; label missing measurements `UNKNOWN`.
- Propose live site edits, redirects, or publishing steps clearly and wait for explicit site-owner approval before mutating live production systems.
