# Host install log — web-builder

Append-only. One row per attempt. Name the observed device (hostname) in each row or mark it unknown. For a device-local channel, link the dated rollout view with last observed versions and fresh-load status. An external receipt names the canonical row it owes. Never edit an old row; add a `superseded` row instead.
Evidence: `observed` (agent saw it), `user-reported`, or a path to a screenshot / error text. Every `loaded-smoke-pass` or `confirmed in host` row must link a saved evidence file or fresh-session ID/link; upload-only rows marked `files verified; host load not checked` do not require a session link.
Asset (sha256 first 12): exact archive name and digest prefix; for derived/re-rooted archives (such as a Manus root-layout ZIP from `prep_rollout.py`), record `derived <sha12> from <asset> <sha12>` in the existing Asset/Evidence column without adding columns.
Host load: `confirmed in host` only after an in-host check after restart or fresh chat (skill view, "reveal in folder", arrival line with path); otherwise `files verified; host load not checked`. Matching bytes and `--version` prove the files, not the load.
Append every new row to this one table. Do not repeat the header row or start a second table under a new heading; `check_versions.py` fails a repeated header.

| Date (TZ) | Version | Asset (sha256 first 12) | Host / account | Channel | Action | Result | Displayed | Evidence | Host load | By |
|---|---|---|---|---|---|---|---|---|---|---|
