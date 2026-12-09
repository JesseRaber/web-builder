#!/usr/bin/env python3
"""Read-only pre-tag checks for a skill repository.

Checks that every version touch point names the new version, lists leftover
mentions of the previous version outside history files, confirms the release
notes file exists and reads as a released note (no candidate wording, no
placeholders, no pre-written dates, no internal IDs), checks record files for
encoding damage, lints the release workflow for draft-first publishing, and
optionally lists repository copies that drifted from the skill's templates.
At tag time (gate G1c) it also confirms the tag target is the merge commit of a
merged PR and that origin/main has not moved since, from saved PR JSON.

Usage:
  python check_versions.py --repo . --version X.Y.Z [--previous X.Y.W]
                           [--config packaging/version_files.json]
                           [--workflow .github/workflows/release.yml]
                           [--drift-against path/to/skills/github-release]
                           [--tag-target SHA --pr-json pr.json [--main-sha SHA]]

  pr.json: gh pr view <n> --json number,state,mergeCommit > pr.json
           (or the REST object from gh api repos/<o>/<r>/pulls/<n>)

Exit 0 when every check passes, 1 when any fails, 2 on usage errors.
Standard library only; no network; never writes to the repository.
"""
import argparse
import fnmatch
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys

__version__ = '1.11.0'
SEMVER = re.compile(r'^\d+\.\d+\.\d+$')
SHA40 = re.compile(r'^[0-9a-f]{40}$')
TEXT_SUFFIXES = {'.md', '.py', '.json', '.yml', '.yaml', '.txt', '.ps1', '.toml', '.cfg'}
SKIP_DIRS = {'.git', '__pycache__', 'node_modules', 'dist'}
DEFAULT_HISTORY = ['CHANGELOG.md', 'packaging/RELEASE_NOTES_v*.md', 'HOST_INSTALL_LOG.md']
DEFAULT_RECORDS = ['HOST_INSTALL_LOG.md', 'CHANGELOG.md', 'README.md', 'packaging/RELEASE_NOTES_v*.md']
# Wording that must never reach a published release body (observed on immutable releases).
NOTES_FORBIDDEN = [
    (r'\(candidate\)|status:\s*(local |release )?candidate|\bcandidate[,;]? not\b', 'candidate status wording'),
    (r'\bnot (yet )?released\b', '"not released" wording'),
    (r'\bnot (yet )?(committed|published)\b', '"not committed/published" wording'),
    (r'\bTBD\b|\bTODO\b', 'TBD/TODO'),
    (r'verification required before release', 'pre-release checklist'),
    (r'SKILL-NAME|X\.Y\.Z|YYYY-MM-DD|<[a-z][a-z -]*>', 'template placeholder'),
    (r'^\s*-\s*$', 'empty bullet'),
    (r'\breleased (on )?\d{4}-\d{2}-\d{2}', 'pre-written publish date (GitHub shows published_at)'),
]
NOTES_WARN = [
    (r'\bcandidate\b', 'the word "candidate" (fine when it describes a feature, never as release status)'),
    (r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', 'session UUID (internal ID)'),
    (r'\b[RWL]-?\d{3}\b', 'register/tracker row ID (internal ID)'),
]
# Repository copy -> skill path, for --drift-against.
DRIFT_PAIRS = [
    ('packaging/check_versions.py', 'scripts/check_versions.py'),
    ('packaging/verify_release.py', 'scripts/verify_release.py'),
    ('packaging/check_skill_duplicates.py', 'scripts/check_skill_duplicates.py'),
    ('packaging/build_packages.py', 'templates/build_packages.py'),
    ('packaging/release_checks.py', 'templates/release_checks.py'),
    ('packaging/release_records.py', 'templates/release_records.py'),
    ('.github/workflows/release.yml', 'templates/release.yml'),
    ('.github/workflows/ci.yml', 'templates/ci.yml'),
    ('.gitattributes', 'templates/gitattributes'),
]


def safe_stdout():
    if hasattr(sys.stdout, 'buffer'):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', newline='\n')


def load_config(repo, path):
    if path is None:
        default = repo / 'packaging' / 'version_files.json'
        if not default.exists():
            return {'files': [], 'history': DEFAULT_HISTORY}
        path = default
    cfg = json.loads(Path(path).read_text(encoding='utf-8'))
    cfg.setdefault('files', [])
    cfg.setdefault('history', DEFAULT_HISTORY)
    independent = cfg.get('independent_version_files', [])
    if (not isinstance(independent, list) or any(
            not isinstance(p, str) or '\\' in p or any(c in p for c in '*?[]:') or
            any(part in ('', '.', '..') for part in p.split('/')) for p in independent)):
        raise ValueError('independent_version_files must contain exact repository-relative file paths')
    return cfg


def check_touch_points(repo, cfg, version, results):
    v = re.escape(version) + r'(?![\d.]*\d)'  # 1.2.1 must not match 1.2.10
    for entry in cfg['files']:
        rel = entry['path']
        pattern = entry.get('pattern', '{v}').replace('{v}', v)
        p = repo / rel
        if not p.is_file():
            results.append(('FAIL', 'touch point missing: %s' % rel))
            continue
        text = p.read_text(encoding='utf-8', errors='replace')
        n = len(re.findall(pattern, text, re.M))
        if n == 0:
            results.append(('FAIL', '%s does not match %s' % (rel, entry.get('pattern', '{v}'))))
        else:
            results.append(('PASS', '%s names %s' % (rel, version)))


def check_notes(repo, version, results, package_inventory=False):
    rel = 'packaging/RELEASE_NOTES_v%s.md' % version
    if (repo / rel).is_file():
        results.append(('PASS', 'release notes present: %s' % rel))
        lint_notes(repo / rel, rel, results)
        if package_inventory:
            check_notes_packages(repo / rel, repo / 'packaging/packages.json', version, results)
    else:
        results.append(('FAIL', 'release notes missing: %s (the workflow will refuse to publish)' % rel))


def check_notes_packages(notes, config, version, results):
    try:
        spec = json.loads(config.read_text(encoding='utf-8'))
        expected = {'%s-%s-%s.zip' % (spec['skill'], version, flavor) for flavor in spec['packages']}
        if not expected:
            raise ValueError('package config has no archives')
        text = re.sub(r'<!--.*?-->', '', notes.read_text(encoding='utf-8'), flags=re.S)
        table = re.findall(r'^\|\s*`([^`|]+\.zip)`\s*\|\s*[^|\s][^|]*\|', text, re.M)
        if len(table) != len(set(table)) or set(table) != expected:
            raise ValueError('missing=%s extra=%s duplicate rows=%s' %
                             (sorted(expected - set(table)), sorted(set(table) - expected),
                              len(table) != len(set(table))))
        results.append(('PASS', 'notes package table matches all configured archives'))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        results.append(('FAIL', 'notes package table: %s' % exc))


def check_cowork_wrapper(repo, version, results):
    try:
        spec = json.loads((repo / 'packaging/packages.json').read_text(encoding='utf-8'))
        package = spec['packages']['copilot-cowork-plugin']
        wrapper = package['wrapper_version']
        if not isinstance(wrapper, str) or not SEMVER.fullmatch(wrapper):
            raise ValueError('invalid Cowork wrapper version')
        docs = (
            ('README.md', r'Copilot Cowork[^\n|]*wrapper (\d+\.\d+\.\d+)\b'),
            ('packaging/INSTALL-copilot-cowork.md', r'import wrapper is (\d+\.\d+\.\d+)\b'),
            ('packaging/RELEASE_NOTES_v%s.md' % version, r'Copilot Cowork[^\n|]*wrapper (\d+\.\d+\.\d+)\b'),
        )
        for path, pattern in docs:
            claims = re.findall(pattern, (repo / path).read_text(encoding='utf-8'))
            if claims != [wrapper]:
                raise ValueError('%s declares %s, expected wrapper %s' % (path, claims, wrapper))
        if re.findall(r'wrapper (\d+\.\d+\.\d+)\b', package['description']) != [wrapper]:
            raise ValueError('package description wrapper does not match its configuration')
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        results.append(('FAIL', 'Cowork wrapper consistency: %s' % exc))
    else:
        results.append(('PASS', 'Cowork wrapper %s agrees across current package documentation' % wrapper))


def rollout_versions(rows):
    installed, dispositions = set(), set()
    columns = None
    for row in rows:
        if not row.startswith('|'):
            continue
        cells = [cell.strip() for cell in row.strip('|').split('|')]
        headings = [cell.casefold() for cell in cells]
        if {'version', 'result', 'evidence'}.issubset(headings):
            columns = tuple(headings.index(name) for name in ('version', 'result', 'evidence'))
            continue
        if columns is None or len(cells) <= max(columns):
            continue
        version, result, evidence = (cells[index] for index in columns)
        match = re.fullmatch(r'v?(\d+\.\d+\.\d+)(?:\s+\((published|not installed|deferred)\))?',
                             version, re.I)
        if not match or not result or not evidence:
            continue
        number, label = match.groups()
        if label and label.casefold() in ('not installed', 'deferred'):
            dispositions.add(number)
        elif not re.match(r'^(?:not run|rejected|blocked|planned|removed)\b', result, re.I):
            installed.add(number)
    return installed, dispositions


def check_notes_history(repo, cfg, results):
    uncovered = [p.relative_to(repo).as_posix() for p in sorted((repo / 'packaging').glob('RELEASE_NOTES_v*.md'))
                 if not is_history(p.relative_to(repo).as_posix(), cfg['history'])]
    results.append(('FAIL' if uncovered else 'PASS',
                    'notes excluded from version history: ' + ', '.join(uncovered) if uncovered
                    else 'version history covers all release notes files'))


def lint_notes(path, rel, results):
    """The notes file becomes the public release body; it must read as released text."""
    text = path.read_text(encoding='utf-8', errors='replace')
    # HTML comments are template guidance, not public text; blank them but keep line numbers.
    text = re.sub(r'<!--.*?-->', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.S)
    lines = text.splitlines()
    bad = 0
    for i, line in enumerate(lines, 1):
        for pat, label in NOTES_FORBIDDEN:
            # Inline code can document a literal <token>. Keep other placeholder
            # lint, including version/date markers, active inside code spans.
            pattern = pat
            checked = line
            if label == 'template placeholder':
                pattern = r'SKILL-NAME|X\.Y\.Z|YYYY-MM-DD'
                checked = re.sub(r'`+[^`]*`+', '', line)
                if re.search(r'<[a-z][a-z -]*>', checked, re.I):
                    checked = line
                    pattern = pat
            if re.search(pattern, checked if pattern == pat else line, re.I if label != 'TBD/TODO' else 0):
                results.append(('FAIL', 'notes %s:%d %s: %s' % (rel, i, label, line.strip()[:100])))
                bad += 1
        for pat, label in NOTES_WARN:
            if re.search(pat, line):
                results.append(('WARN', 'notes %s:%d %s; keep it in the PR body: %s' % (rel, i, label, line.strip()[:100])))
    if not bad:
        results.append(('PASS', 'notes body lint: no candidate wording, placeholders or pre-written dates'))


def check_records(repo, patterns, results):
    """Record files must be UTF-8 without BOM, no NUL bytes, LF line endings."""
    seen = set()
    for pat in patterns:
        for p in sorted(repo.glob(pat)):
            if not p.is_file() or p in seen:
                continue
            seen.add(p)
            rel = p.relative_to(repo).as_posix()
            data = p.read_bytes()
            problems = []
            if data.startswith(b'\xef\xbb\xbf'):
                problems.append('UTF-8 BOM')
            if data[:2] in (b'\xff\xfe', b'\xfe\xff') or b'\x00' in data:
                problems.append('%d NUL byte(s) (UTF-16 write?)' % data.count(b'\x00'))
            if b'\r\n' in data:
                problems.append('CRLF line endings')
            try:
                data.decode('utf-8')
            except UnicodeDecodeError as e:
                problems.append('not UTF-8 (byte %d)' % e.start)
            if p.name == 'HOST_INSTALL_LOG.md':
                text = data.decode('utf-8', errors='replace')
                heads = [l.strip() for l in text.splitlines() if re.match(r'^\|\s*Date\b', l)]
                if not heads:
                    problems.append('no table header row')
                elif len(heads) != len(set(heads)):
                    # A new column set may start a new appended table; the same header twice means a rewrite.
                    problems.append('repeated identical table header row')
            if problems:
                results.append(('FAIL', 'record %s: %s' % (rel, '; '.join(problems))))
            else:
                results.append(('PASS', 'record %s: UTF-8, no BOM, no NUL, LF' % rel))


def check_drift(repo, skill_dir, results):
    import hashlib
    skill = Path(skill_dir)
    if not (skill / 'SKILL.md').is_file():
        results.append(('FAIL', 'drift: no SKILL.md in %s' % skill))
        return
    stale = 0
    for repo_rel, skill_rel in DRIFT_PAIRS:
        a, b = repo / repo_rel, skill / skill_rel
        if not a.is_file():
            continue  # repository does not carry this copy
        if not b.is_file():
            results.append(('WARN', 'drift: skill has no %s to compare with %s' % (skill_rel, repo_rel)))
            continue
        same = hashlib.sha256(a.read_bytes()).digest() == hashlib.sha256(b.read_bytes()).digest()
        if not same:
            stale += 1
        results.append(('PASS' if same else 'FAIL', 'drift: %s %s skill %s' % (repo_rel, '==' if same else 'differs from', skill_rel)))
    log, tmpl = repo / 'HOST_INSTALL_LOG.md', skill / 'templates' / 'HOST_INSTALL_LOG.md'
    if log.is_file() and tmpl.is_file():
        def header(p):
            heads = [l.strip() for l in p.read_text(encoding='utf-8', errors='replace').splitlines()
                     if re.match(r'^\|\s*Date\b', l)]
            return heads[-1] if heads else None  # the table new rows are appended to
        same = header(log) == header(tmpl)
        if not same:
            stale += 1
        results.append(('PASS' if same else 'FAIL', 'drift: HOST_INSTALL_LOG.md current (last) table header %s template' % ('matches' if same else 'differs from')))
    results.append(('INFO', 'drift: %d stale cop%s' % (stale, 'y' if stale == 1 else 'ies')))


def read_json_text(path):
    """Text of a JSON capture. Windows PowerShell 5.1 `>` writes UTF-16LE with a BOM; decode it instead of failing."""
    raw = Path(path).read_bytes()
    try:
        if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
            return raw.decode('utf-16')
        if b'\x00' in raw[:64]:
            raise ValueError('looks like UTF-16 without a byte-order mark; re-save the capture as UTF-8 '
                             '(see publish.md, "Capture JSON as UTF-8")')
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError as e:
        raise ValueError('not valid UTF-8 or UTF-16 JSON text (%s); Windows PowerShell 5.1 `>` writes UTF-16LE, '
                         're-save the capture as UTF-8 (see publish.md, "Capture JSON as UTF-8")' % e.reason)


def read_pr(path):
    """(number, state, merged, merge sha) from `gh pr view --json number,state,mergeCommit` or REST pulls/<n>."""
    data = json.loads(read_json_text(path))
    if not isinstance(data, dict):
        raise ValueError('expected ONE pull request object')
    if 'merged' in data:  # REST: merge_commit_sha is also set on open PRs (a test merge), so trust only `merged`
        merged = data['merged'] is True
        sha = data.get('merge_commit_sha') if merged else None
    elif 'state' in data:  # gh pr view --json
        merged = data['state'] == 'MERGED'
        sha = (data.get('mergeCommit') or {}).get('oid') if merged else None
    else:
        raise ValueError('not a pull request object; use gh pr view <n> --json number,state,mergeCommit')
    return data.get('number', '?'), data.get('state'), merged, sha


def check_tag_target(pr_json, target, main_sha, results):
    """Gate G1c at tag time: the tag goes on the merge commit of a merged PR, and main has not moved since."""
    target = target.strip().lower()
    if not SHA40.match(target):
        results.append(('FAIL', 'tag target: --tag-target must be a full 40-character commit SHA'))
        return
    try:
        number, state, merged, sha = read_pr(pr_json)
    except (OSError, UnicodeError, ValueError) as e:
        results.append(('FAIL', 'tag target: cannot read PR JSON %s: %s' % (pr_json, e)))
        return
    if not merged:
        results.append(('FAIL', 'tag target: PR #%s is not merged (state %s); re-read GitHub after the merge, '
                                'a "merged" message is not evidence' % (number, state)))
        return
    sha = (sha or '').lower()
    if not SHA40.match(sha):
        results.append(('FAIL', 'tag target: merged PR #%s has no merge commit SHA in %s' % (number, pr_json)))
        return
    if target != sha:
        results.append(('FAIL', 'tag target %s is not the merge commit %s of PR #%s' % (target, sha, number)))
        return
    results.append(('PASS', 'tag target is the merge commit of merged PR #%s (%s)' % (number, sha)))
    if main_sha is None:
        results.append(('WARN', 'tag target: origin/main not compared; pass --main-sha after git fetch'))
    elif main_sha.strip().lower() != sha:
        results.append(('FAIL', 'tag target: origin/main is %s, not the merge commit; commits after the merge '
                                'are unreviewed, re-review or explain before tagging' % main_sha.strip()))
    else:
        results.append(('PASS', 'tag target: origin/main still equals the merge commit'))


def is_history(rel, patterns):
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def _scan_previous(base, label, pat, history, hits, independent=()):
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(files):
            p = Path(root) / f
            if p.suffix.lower() not in TEXT_SUFFIXES:
                continue
            rel = p.relative_to(base).as_posix()
            if rel in independent or (history is not None and is_history(rel, history)):
                continue
            try:
                lines = p.read_text(encoding='utf-8').splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(lines, 1):
                if pat.search(line):
                    hits.append('%s%s:%d: %s' % (label, rel, i, line.strip()[:120]))


def check_previous(repo, cfg, previous, results, extra_roots=()):
    pat = re.compile(r'(?<![\w.])v?' + re.escape(previous) + r'(?!\w|\.\d)')
    hits = []
    _scan_previous(repo, '', pat, cfg['history'], hits, cfg.get('independent_version_files', ()))
    for er in extra_roots:
        erp = Path(er)
        if not erp.is_dir():
            results.append(('FAIL', 'extra root not found (clone it or drop the flag): %s' % er))
            continue
        _scan_previous(erp, erp.name + '/', pat, None, hits)
    if hits:
        results.append(('FAIL', '%d mention(s) of previous version %s outside history files; '
                                'fix each or add the file to "history":' % (len(hits), previous)))
        results.extend(('    ', h) for h in hits)
    else:
        results.append(('PASS', 'no mentions of previous version %s outside history files' % previous))


def previous_from_changelog(repo, version):
    headings = re.findall(r'^## (\d+\.\d+\.\d+)(?:\s|$)', (repo / 'CHANGELOG.md').read_text(encoding='utf-8'), re.M)
    if not headings or headings[0] != version or len(headings) != len(set(headings)):
        raise ValueError('CHANGELOG must start with the requested version and have unique version headings')
    return headings[1] if len(headings) > 1 else None



def workflow_scripts(text):
    """Read literal run blocks supported by these templates, without parsing YAML."""
    scripts, active, indent = [], None, 0
    for line in text.splitlines():
        if active is not None:
            if not line.strip() or len(line) - len(line.lstrip()) > indent:
                active.append(line.strip())
                continue
            scripts.append('\n'.join(active))
            active = None
        match = re.match(r'^(\s*)(?:-\s*)?run:\s*(.*)$', line)
        if match:
            value = match.group(2).strip()
            if value in ('|', '|-', '|+'):
                active, indent = [], len(match.group(1))
            elif value.startswith('>'):
                raise ValueError('folded run blocks are outside the supported workflow lint syntax')
            else:
                scripts.append(value)
    if active is not None:
        scripts.append('\n'.join(active))
    # Shell-only fixtures are supported for callers checking an individual script.
    return scripts or [text]


def shell_words(script):
    """shlex preserves quoted #; shell comments start only at a word boundary."""
    script = re.sub(r'\\\r?\n', ' ', script)
    words = []
    for line in script.splitlines():
        # shlex's comment character applies inside unquoted words too, unlike Bash.
        # Disable it and strip boundary comments with quote/escape awareness first.
        quote, escaped, end = None, False, len(line)
        for i, char in enumerate(line):
            if escaped:
                escaped = False
                continue
            if char == '\\' and quote != "'":
                escaped = True
                continue
            if quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char == '#' and (i == 0 or line[i - 1].isspace() or line[i - 1] in ';|&('):
                end = i
                break
        lexer = shlex.shlex(line[:end], posix=True, punctuation_chars=';&|()')
        lexer.whitespace_split = True
        lexer.commenters = ''
        words.extend(list(lexer) + [';'])
    return words


def check_workflow_boundaries(text, results):
    """Check the supported workflow shape. Full event/integration review is separate."""
    jobs_start = re.search(r'^jobs:[ \t]*$', text, re.M)
    if not jobs_start:
        results.append(('FAIL', 'workflow jobs mapping unavailable; review the draft gate'))
        return
    preamble = text[:jobs_start.start()]
    rest = text[jobs_start.end():]
    jobs = list(re.finditer(r'^  ([\w-]+):[ \t]*$', rest, re.M))
    blocks = [rest[j.start():jobs[i + 1].start() if i + 1 < len(jobs) else len(rest)]
              for i, j in enumerate(jobs)]
    release_jobs = [block for block in blocks if re.search(r'\bgh\s+release\s+create\b', block)]
    push_guard = re.compile(
        r"^    if: (?:\$\{\{\s*)?github\.event_name == 'push' && "
        r"startsWith\(github\.ref, 'refs/tags/[^']+'\)(?:\s*\}\})?\s*$", re.M)
    permission = re.compile(r'^    permissions:\s*\n      contents: write[ \t]*(?:#.*)?$', re.M)
    write_scope = re.compile(r'^\s*(?:[\w-]+): write(?:-all)?(?:\s|$)', re.M)
    event_ok = len(release_jobs) == 1 and bool(push_guard.search(release_jobs[0]))
    results.append(('PASS' if event_ok else 'FAIL',
                    'workflow draft job requires explicit push event and tag-ref guard (manual branch/tag dispatch excluded)'))
    if (len(release_jobs) != 1 or not permission.search(release_jobs[0])
            or write_scope.search(preamble) or 'write-all' in preamble
            or any(write_scope.search(block) or 'write-all' in block
                   for block in blocks if block not in release_jobs)):
        results.append(('FAIL', 'workflow write permissions must be confined to the draft job'))
    if len(release_jobs) == 1 and not re.search(
            r'^    concurrency:\s*\n      group: release-\$\{\{ github\.ref \}\}\s*\n'
            r'      cancel-in-progress: false\s*$', release_jobs[0], re.M):
        results.append(('FAIL', 'workflow draft job needs per-tag concurrency without cancelling the active writer'))


def check_matrix_fail_fast(text, results, label=''):
    """Require strategy.fail-fast: false on every matrix job; single-job workflows are clean."""
    prefix = (label + ': ') if label else ''
    jobs_start = re.search(r'^jobs:[ \t]*(?:#.*)?$', text, re.M)
    if not jobs_start:
        return
    rest = text[jobs_start.end():]
    top_end = re.search(r'(?m)^(?![ \t#])\S+:', rest)
    if top_end:
        rest = rest[:top_end.start()]
    jobs = list(re.finditer(r'^  ([\w-]+):[ \t]*(?:#.*)?$', rest, re.M))
    matrix_jobs = 0
    for i, j in enumerate(jobs):
        job_name = j.group(1)
        block = rest[j.start():jobs[i + 1].start() if i + 1 < len(jobs) else len(rest)]
        strat_match = re.search(r'^([ \t]+)strategy:[ \t]*(?:#.*)?$', block, re.M)
        if not strat_match:
            continue
        strat_indent = len(strat_match.group(1))
        strat_lines = []
        for line in block[strat_match.end():].splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            indent = len(line) - len(line.lstrip())
            if indent <= strat_indent:
                break
            strat_lines.append(line)
        strat_text = '\n'.join(strat_lines)
        if not re.search(r'^[ \t]+matrix:(?:[ \t]*\{.*|[ \t]*)(?:#.*)?$', strat_text, re.M):
            continue
        matrix_jobs += 1
        ff_match = re.search(r'^[ \t]+fail-fast:[ \t]*([^\s#]+)', strat_text, re.M)
        if ff_match and ff_match.group(1).strip('\'"').lower() == 'false':
            results.append(('PASS', '%sworkflow matrix job %s sets strategy.fail-fast: false' % (prefix, job_name)))
        else:
            results.append(('FAIL', '%sworkflow matrix job %s is missing strategy.fail-fast: false' % (prefix, job_name)))
    if matrix_jobs == 0:
        results.append(('PASS', '%sworkflow has no matrix jobs requiring fail-fast: false' % prefix))


def check_workflow(path, results, boundaries=False, preflight=False):
    p = Path(path)
    if not p.is_file():
        results.append(('FAIL', 'workflow not found: %s' % path))
        return
    text = p.read_text(encoding='utf-8', errors='replace')
    try:
        words = [word for script in workflow_scripts(text) for word in shell_words(script)]
    except ValueError as e:
        results.append(('FAIL', 'workflow unsupported shell/run syntax: %s' % e))
        return
    creates, commands, api = [], [], False
    for i, word in enumerate(words):
        if word != 'gh' or i + 1 >= len(words):
            continue
        if words[i + 1] == 'api':
            api = True
        if words[i + 1] != 'release' or i + 2 >= len(words):
            continue
        command = words[i + 2]
        commands.append(command)
        args = []
        for token in words[i + 3:]:
            if token in (';', '&&', '||', '|', ')'):
                break
            args.append(token)
        if command == 'create':
            creates.append(args)
    drafts_ok = bool(creates) and all(any(flag in args for flag in ('--draft', '--draft=true', '-d')) for args in creates)
    no_undraft = not any(word in ('--draft=false', '-d=false') or (word in ('--draft', '-d') and words[i + 1:i + 2] == ['false'])
                         for i, word in enumerate(words))
    supported = not api and all(cmd in ('create', 'view', 'list') for cmd in commands)
    release_lookup = re.search(r'python3? packaging/release_checks\.py release-absent\b', text)
    parity = re.search(r'python3? packaging/release_checks\.py parity\b', text)
    creates_at = re.search(r'\bgh release create\b', text)
    guarded = (release_lookup and parity and creates_at
               and parity.start() < release_lookup.start() < creates_at.start()
               and re.search(r'^  draft:\s*\n    needs: \[build, parity\]\s*$', text, re.M))
    rules = [
        (drafts_ok, 'every `gh release create` uses --draft (%d found)' % len(creates)),
        (no_undraft, 'never publishes from the workflow (no --draft=false)'),
        (not any(w == '--clobber' or w.startswith('--clobber=') for w in words) and supported, 'never replaces existing assets (no --clobber; only create/view/list, no gh api)'),
        (not any(w == '--generate-notes' or w.startswith('--generate-notes=') for w in words), 'uses the reviewed notes file (no --generate-notes)'),
        (guarded or (not preflight and 'view' in commands),
         'requires an authenticated absence lookup before draft creation (review the step)'),
    ]
    if preflight:
        rules.append((guarded, 'draft depends on annotated-tag and exact-commit parity preflight'))
    else:
        results.append(('NOT CHECKED', 'annotated-tag and exact-commit parity wiring (preflight disabled)'))
    for ok, label in rules:
        results.append(('PASS' if ok else 'FAIL', 'workflow ' + label))
    if boundaries:
        if 'view' in commands and not release_lookup:
            results.append(('FAIL', 'workflow uses a legacy gh release view lookup; migrate to authenticated paginated release-absent'))
        check_workflow_boundaries(text, results)
    check_matrix_fail_fast(text, results, Path(path).name)
    results.append(('INFO', 'workflow lint checks literal gh commands in supported run syntax; it is not a sandbox or proof against dynamic shell code'))


def main(argv=None):
    safe_stdout()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--repo', default='.')
    ap.add_argument('--version', dest='new_version')
    ap.add_argument('--previous')
    ap.add_argument('--previous-from-changelog', action='store_true',
                    help='infer the preceding release from CHANGELOG; enabled in CI/release templates')
    ap.add_argument('--extra-root', action='append', default=[],
                    help='also scan this directory (e.g. a wiki clone) for previous-version mentions; repeatable')
    ap.add_argument('--config')
    ap.add_argument('--workflow')
    ap.add_argument('--drift-against', metavar='SKILL_DIR',
                    help='compare repository copies of helpers, workflows and the install-log header with this skill folder (gate G14)')
    ap.add_argument('--install-version', action='append', default=[], metavar='VERSION',
                    help='warn about a missing canonical install row for an in-scope rollout; repeat per version')
    ap.add_argument('--no-records', action='store_true', help='skip the record-file encoding lint')
    ap.add_argument('--tag-target', metavar='SHA',
                    help='commit about to be tagged; requires --pr-json (gate G1c)')
    ap.add_argument('--tag-target-only', action='store_true',
                    help='run only the G1c tag-target check without repository version or workflow lints')
    ap.add_argument('--pr-json', metavar='FILE',
                    help='saved `gh pr view <n> --json number,state,mergeCommit` or REST pulls/<n> object')
    ap.add_argument('--main-sha', metavar='SHA',
                    help='origin/main after git fetch; must equal the merge commit')
    ap.add_argument('-V', '--tool-version', action='store_true', help='print helper version')
    if argv is None:
        argv = sys.argv[1:]
    if argv == ['--version']:
        print('check_versions ' + __version__)
        return 0
    args = ap.parse_args(argv)
    if args.tool_version:
        print('check_versions ' + __version__)
        return 0
    if bool(args.tag_target) != bool(args.pr_json) or (args.main_sha and not args.tag_target):
        print('--tag-target and --pr-json go together; --main-sha needs both')
        return 2
    if args.tag_target_only and not args.tag_target:
        print('--tag-target-only requires --tag-target and --pr-json')
        return 2
    tag_only_scope = args.tag_target_only or (
        bool(args.tag_target) and not any((
            args.config, args.workflow, args.previous, args.previous_from_changelog,
            args.drift_against, args.install_version, args.extra_root
        ))
    )
    if tag_only_scope:
        if args.new_version and not SEMVER.match(args.new_version):
            print('--version must be X.Y.Z')
            return 2
        results = [('NOT CHECKED', 'repository version and workflow lints (tag-target mode; run full candidate gate separately)')]
        check_tag_target(args.pr_json, args.tag_target, args.main_sha, results)
        failed = sum(1 for status, _ in results if status == 'FAIL')
        for status, msg in results:
            print('%-4s %s' % (status, msg))
        print('RESULT %s  (%d check(s) failed)' % ('FAIL' if failed else 'PASS', failed))
        return 1 if failed else 0
    if not args.new_version or not SEMVER.match(args.new_version):
        print('need --version X.Y.Z')
        return 2
    if args.previous and not SEMVER.match(args.previous):
        print('--previous must be X.Y.Z')
        return 2
    repo = Path(args.repo).resolve()
    try:
        cfg = load_config(repo, args.config)
    except (OSError, ValueError) as exc:
        print('FAIL version configuration: %s' % exc)
        return 1
    results = []
    if args.previous_from_changelog:
        try:
            inferred = previous_from_changelog(repo, args.new_version)
            if args.previous and args.previous != inferred:
                raise ValueError('--previous disagrees with CHANGELOG')
            args.previous = inferred
            results.append(('INFO', 'previous version from CHANGELOG: %s' % (inferred or 'first release')))
        except (OSError, UnicodeError, ValueError) as e:
            results.append(('FAIL', 'previous-version inference: %s' % e))
    if not cfg['files']:
        results.append(('FAIL', 'no touch points configured (packaging/version_files.json)'))
    check_touch_points(repo, cfg, args.new_version, results)
    check_notes(repo, args.new_version, results, cfg.get('notes_package_inventory', False))
    check_notes_history(repo, cfg, results)
    if cfg.get('cowork_wrapper_consistency'):
        check_cowork_wrapper(repo, args.new_version, results)
    for rel in cfg.get('independent_version_files', []):
        if not (repo / rel).is_file() or any(item['path'] == rel for item in cfg['files']):
            results.append(('FAIL', 'independent helper entry is missing or also release-versioned: ' + rel))
        else:
            results.append(('INFO', 'independently versioned file excluded from previous-version scan: ' + rel))
    if args.previous:
        check_previous(repo, cfg, args.previous, results, args.extra_root)
    else:
        results.append(('NOT CHECKED', 'previous-version scan (no previous release supplied or found)'))
    if not args.no_records:
        check_records(repo, cfg.get('records', DEFAULT_RECORDS), results)
    else:
        results.append(('NOT CHECKED', 'record encoding (--no-records)'))
    if args.install_version:
        install_log = repo / 'HOST_INSTALL_LOG.md'
        rows = install_log.read_text(encoding='utf-8', errors='replace').splitlines() if install_log.is_file() else []
        installed, dispositions = rollout_versions(rows)
        for version in args.install_version:
            if not SEMVER.fullmatch(version):
                results.append(('FAIL', 'invalid rollout version: %s' % version))
            elif version in installed:
                results.append(('PASS', 'rollout %s has a canonical install-log row' % version))
            elif version in dispositions:
                results.append(('INFO', 'rollout %s has a recorded no-install disposition' % version))
            else:
                results.append(('WARN', 'rollout %s has no canonical install-log row; reconcile the receipts' % version))
    else:
        results.append(('NOT CHECKED', 'install-log rollout coverage (no requested versions)'))
    if args.drift_against:
        check_drift(repo, args.drift_against, results)
    else:
        results.append(('NOT CHECKED', 'template drift (no skill directory supplied)'))
    if args.workflow:
        check_workflow(repo / args.workflow if not Path(args.workflow).is_absolute() else args.workflow, results, boundaries=True,
                       preflight=cfg.get('release_preflight', False))
        ci_wf = repo / '.github/workflows/ci.yml'
        if ci_wf.is_file() and ci_wf.resolve() != (repo / args.workflow if not Path(args.workflow).is_absolute() else Path(args.workflow)).resolve():
            check_matrix_fail_fast(ci_wf.read_text(encoding='utf-8'), results, 'ci.yml')
    else:
        results.append(('NOT CHECKED', 'workflow lint (no workflow supplied)'))
    if cfg.get('release_preflight') and args.workflow:
        ci = repo / '.github/workflows/ci.yml'
        if ci.is_file():
            ci_text = ci.read_text(encoding='utf-8')
            has_syntax = bool(re.search(
                r'^\s*run: python3? packaging/release_checks\.py package-syntax\s',
                ci_text, re.M))
        else:
            has_syntax = False
        results.append(('PASS' if has_syntax else 'FAIL', 'CI invokes the built-package script parsers'))
    else:
        results.append(('NOT CHECKED', 'CI package syntax wiring (release preflight or workflow absent)'))
    if cfg.get('package_markdown') and args.workflow:
        release = repo / args.workflow
        command = r'^\s*run: python3? packaging/release_checks\.py package-markdown\s'
        for location, workflow in (('CI', repo / '.github/workflows/ci.yml'), ('tag', release)):
            wired = workflow.is_file() and re.search(command, workflow.read_text(encoding='utf-8'), re.M)
            results.append(('PASS' if wired else 'FAIL', location + ' workflow checks Markdown in built packages'))
    if args.tag_target:
        check_tag_target(args.pr_json, args.tag_target, args.main_sha, results)
    else:
        results.append(('NOT CHECKED', 'tag target (no merged PR supplied)'))
    failed = sum(1 for status, _ in results if status == 'FAIL')
    for status, msg in results:
        print('%-4s %s' % (status, msg))
    print('RESULT %s  (%d check(s) failed)' % ('FAIL' if failed else 'PASS', failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
