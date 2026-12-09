---
name: search-performance-review
description: "v0.1.0 Review Google Search Console and web analytics exports across matched date windows while separating query impressions, clicks, engagement, and real leads."
license: MIT
metadata:
  version: "0.1.0"
  repository: https://github.com/JesseRaber/web-builder
---

# Search Performance Review

**Version:** 0.1.0 · **Plugin:** Web Builder Starter (`https://github.com/JesseRaber/web-builder`) · **Author:** Jesse Raber (`https://jesseraber.net`)

Report on load as: **Loaded Search Performance Review v0.1.0 (SKILL.md at <path you loaded>)**.

**Use when:** "review my Search Console export", "compare two pages over the same date window", or "summarize weekly search performance".

## Checklist workflow

1. **Verify exact date windows and filters first:** Confirm both exports use the same property, search type (`Web` vs. `Image`), date range, and reporting time zone, and check that the final day in the export is complete rather than preliminary.
2. **Account for query-table privacy filtering:** Compare the sum of named query rows against total page impressions/clicks so privacy-filtered traffic is reported honestly as unattributed rather than assigned to visible queries.
3. **Distinguish zero clicks from omitted rows:** Keep a query row showing `0` clicks separate from a query that does not appear in the export (`unknown`). Remember two page exports sharing a query do not by themselves prove simultaneous SERP co-appearance.
4. **Keep funnel stages separate:** Report search impressions/clicks, on-site engagement, CTA clicks, and confirmed form submissions or orders as distinct stages without treating an upstream click as a completed lead.

## Evidence discipline

- Separate verified facts (directly observed files, URLs, HTTP responses, or user exports) from inferences and unchecked items.
- Never invent traffic volumes, rankings, conversion counts, or third-party metrics; label missing measurements `UNKNOWN`.
- Propose live site edits, redirects, or publishing steps clearly and wait for explicit site-owner approval before mutating live production systems.
