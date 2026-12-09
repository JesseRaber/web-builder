# Web Builder (`0.1.0`)

Lightweight, open-source website and SEO checklist skills for AI coding and research agents.

**Author:** [Jesse Raber](https://jesseraber.net) ([GitHub @JesseRaber](https://github.com/JesseRaber)) · **License:** [MIT](LICENSE)

## Which archive to download

| Host | Archive | Install route |
|---|---|---|
| Claude Desktop / Claude Code | `web-builder-0.1.0-claude-code-plugin.zip` | `Plugins -> Your plugins -> Add -> Upload plugin` (or `.claude-plugin/` marketplace). |
| Codex / ChatGPT | `web-builder-0.1.0-codex-chatgpt-plugin.zip` | Personal Plugin upload (`Add -> Upload plugin archive`). |
| Google Antigravity | `web-builder-0.1.0-antigravity-plugin.zip` | Extract into `~/.gemini/config/plugins/web-builder/`. |
| Universal / Single Skill | `<skill-id>-0.1.0-UNIVERSAL-skill.zip` | Upload or extract any of the 6 individual skill archives into your agent's `skills/` directory. |

## Included starter skills (6)

1. **Website Build & Launch** (`website-build-and-launch`) — Launch briefs, isolated staging checks, and pre-launch readiness checklists (`Loaded Website Build & Launch v0.1.0`).
2. **Website Content & Maintenance** (`website-content-and-maintenance`) — Page updates, metadata, internal linking, and saved-vs-rendered preview checks (`Loaded Website Content & Maintenance v0.1.0`).
3. **Website SEO Audit** (`website-seo-audit`) — Technical/on-page SEO, HTTP redirect chains, canonicals, and XML sitemap vs. index coverage (`Loaded Website SEO Audit v0.1.0`).
4. **Website Competitor Research** (`website-competitor-research`) — Search competitor classification, observable content-gap analysis, and service/location page planning (`Loaded Website Competitor Research v0.1.0`).
5. **Search Performance Review** (`search-performance-review`) — Matched-window Google Search Console and analytics review with funnel-stage separation (`Loaded Search Performance Review v0.1.0`).
6. **Audience Research** (`audience-research`) — Public community question clustering and privacy-clean website content briefs (`Loaded Audience Research v0.1.0`).

## Local verification & deterministic packaging

```bash
python -m unittest discover -s tests -v
python packaging/check_versions.py --repo . --version 0.1.0 --config packaging/version_files.json
python packaging/build_packages.py dist
python packaging/verify_release.py --assets dist --version 0.1.0 --plugin-contracts packaging/plugin-contracts.json
```
