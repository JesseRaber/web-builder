"""Read-only release preflight and parser-only checks for built archives."""
import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote, urlencode
from zipfile import BadZipFile, ZipFile


def load_release_records():
    module_path = Path(__file__).resolve().with_name('release_records.py')
    spec = importlib.util.spec_from_file_location('release_records', module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError('adjacent release_records.py helper is unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def api(path):
    return json.loads(subprocess.check_output(
        ['gh', 'api', '--method', 'GET', '--paginate', '--slurp', path],
        encoding='utf-8', timeout=120))


def parity_state(repo, tag, sha, workflow, branch, job):
    spec = 'repos/' + repo
    ref, = api(spec + '/git/ref/tags/' + quote(tag, safe=''))
    obj = ref['object']
    if ref['ref'] != 'refs/tags/' + tag or obj['type'] != 'tag':
        raise ValueError('expected annotated tag ' + tag)
    metadata, = api(spec + '/git/tags/' + obj['sha'])
    target = metadata['object']
    if metadata['tag'] != tag or target['sha'] != sha or target['type'] != 'commit':
        raise ValueError('annotated tag does not point directly to the workflow commit')
    endpoint = spec + '/actions/workflows/' + quote(workflow, safe='')
    identity, = api(endpoint)
    workflow_id = identity['id']
    if type(workflow_id) is not int or identity['path'] != '.github/workflows/' + workflow:
        raise ValueError('parity workflow identity does not match')
    query = urlencode({'head_sha': sha, 'branch': branch, 'event': 'push', 'per_page': 100})
    pages = api(endpoint + '/runs?' + query)
    runs = [run for page in pages for run in page['workflow_runs']
            if run['workflow_id'] == workflow_id and run['head_sha'] == sha
            and run['head_branch'] == branch and run['event'] == 'push']
    if not runs:
        raise ValueError('no parity run for the exact commit, workflow, branch and push event')
    latest = max(runs, key=lambda run: (run['run_number'], run['run_attempt']))
    run_id, attempt = latest['id'], latest['run_attempt']
    if type(run_id) is not int or type(attempt) is not int or attempt < 1:
        raise ValueError('invalid parity run identity')
    if latest['status'] != 'completed' or latest['conclusion'] != 'success':
        raise ValueError('latest parity run %s attempt %s is %s/%s' %
                         (run_id, attempt, latest['status'], latest['conclusion']))
    jobs = api(spec + '/actions/runs/%d/attempts/%d/jobs?per_page=100' % (run_id, attempt))
    matches = [item for page in jobs for item in page['jobs'] if item['name'] == job]
    if len(matches) != 1 or any(item['run_id'] != run_id or item['head_sha'] != sha
                               or item['status'] != 'completed' or item['conclusion'] != 'success'
                               for item in matches):
        raise ValueError('required parity job %r did not succeed in run %s attempt %s' %
                         (job, run_id, attempt))
    print('PASS: annotated %s -> %s; %s run %s attempt %s, %s succeeded' %
          (tag, sha, workflow, run_id, attempt, job))


def require_release_absent(repo, tag):
    pages = api('repos/' + repo + '/releases?per_page=100')
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError('invalid release-list pages')
    for page in pages:
        for release in page:
            if not isinstance(release['tag_name'], str) or type(release['draft']) is not bool:
                raise ValueError('invalid release-list record')
            if release['tag_name'] == tag:
                raise ValueError('release already exists for ' + tag)
    print('PASS: authenticated release list contains no release for ' + tag)


SCRIPT_SUFFIXES = {'.py', '.ps1', '.psm1', '.psd1', '.sh', '.bash'}
MARKDOWN_SHELLS = {'bash': '.sh', 'sh': '.sh', 'shell': '.sh',
                   'pwsh': '.ps1', 'powershell': '.ps1'}
FENCE = re.compile(r'^[ \t]*(`{3,}|~{3,})(.*)$')
COPIED_PREFIX = re.compile(r'^[ \t]*\+(?:[0-9]{1,9}[.)](?:[ \t]+|$)|`{3,}|~{3,})')


class ParserUnavailable(RuntimeError):
    pass


def parser_binary(name):
    executable = shutil.which(name)
    if executable is None:
        raise ParserUnavailable('required parser unavailable: ' + name)
    return executable


def parse_script(suffix, source, label):
    if suffix == '.py':
        compile(source, label, 'exec')
    elif suffix in {'.sh', '.bash'}:
        env = {k: v for k, v in os.environ.items()
               if k not in {'BASH_ENV', 'ENV', 'SHELLOPTS', 'BASHOPTS'}}
        subprocess.run([parser_binary('bash'), '--noprofile', '--norc', '-n'], input=source,
                       env=env, check=True, timeout=30)
    else:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ('syntax' + suffix)
            path.write_bytes(source)
            command = (
                '$tokens=$null; $errors=$null; '
                '$null=[System.Management.Automation.Language.Parser]::ParseFile('
                '$env:PACKAGE_SYNTAX_PATH,[ref]$tokens,[ref]$errors); '
                'if ($errors) { $errors | ForEach-Object { $_.Message }; exit 1 }'
            )
            subprocess.run([parser_binary('pwsh'), '-NoProfile', '-NonInteractive', '-Command', command],
                           env=dict(os.environ, PACKAGE_SYNTAX_PATH=str(path)),
                           check=True, timeout=30)


def archive_paths(directory):
    archives = sorted(directory.glob('*.zip'))
    if not archives:
        raise ValueError('no ZIPs to check in ' + str(directory))
    return archives


def package_syntax(directory):
    archives = archive_paths(directory)
    checked = set()
    for archive in archives:
        with ZipFile(archive) as bundle:
            for member in bundle.infolist():
                if member.is_dir():
                    continue
                suffix = Path(member.filename).suffix.lower()
                if suffix not in SCRIPT_SUFFIXES:
                    continue
                source = bundle.read(member)
                key = (suffix, source)
                if key in checked:
                    continue
                label = archive.name + ':' + member.filename
                parse_script(suffix, source, label)
                checked.add(key)
                print('PASS: parsed ' + label)
    print('PASS: %d unique scripts parsed across %d ZIPs' % (len(checked), len(archives)))


def markdown_examples(text, label):
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if fence is None:
            if COPIED_PREFIX.match(line):
                raise ValueError('%s:%d: copied diff prefix' % (label, number))
            if match:
                marker, info = match.groups()
                if marker[0] == '`' and '`' in info:
                    continue
                words = info.split()
                language = words[0].lower() if words else ''
                fence, opened, body = marker, number, []
        elif match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
            if language in MARKDOWN_SHELLS:
                source = '\n'.join(body)
                # Match the release docs' literal placeholder convention.
                source = re.sub(r'<([A-Za-z0-9][A-Za-z0-9 _./:|()-]*)>', 'EXAMPLE', source)
                source = re.sub(r'\$\{\{[^\n]*?\}\}', 'EXPRESSION', source)
                yield MARKDOWN_SHELLS[language], source.encode('utf-8'), opened
            fence = None
        else:
            body.append(line)
    if fence is not None:
        raise ValueError('%s:%d: unclosed Markdown fence' % (label, opened))


def package_markdown(directory):
    archives = archive_paths(directory)
    parsed = set()
    members = 0
    for archive in archives:
        with archive.open('rb') as file:
            digest = sha256()
            for data in iter(lambda: file.read(1024 * 1024), b''):
                digest.update(data)
            file.seek(0)
            with ZipFile(file) as bundle:
                for member in bundle.infolist():
                    if member.is_dir() or Path(member.filename).suffix.lower() != '.md':
                        continue
                    label = '%s [sha256=%s]:%s' % (archive.name, digest.hexdigest(), member.filename)
                    try:
                        markdown = bundle.read(member).decode('utf-8-sig')
                    except UnicodeDecodeError as exc:
                        raise ValueError(label + ': invalid UTF-8 Markdown') from exc
                    for suffix, source, line in markdown_examples(markdown, label):
                        key = (suffix, source)
                        if key not in parsed:
                            try:
                                parse_script(suffix, source, label)
                            except (OSError, subprocess.SubprocessError) as exc:
                                raise ValueError('%s:%d: shell example failed syntax validation: %s' %
                                                 (label, line, exc)) from exc
                            parsed.add(key)
                    members += 1
                    print('PASS: Markdown ' + label)
    if not members:
        raise ValueError('no Markdown members in the candidate ZIPs')
    print('PASS: %d Markdown members across %d ZIPs; %d unique shell examples parsed' %
          (members, len(archives), len(parsed)))


def check_workflow_matrix(workflow_path):
    """Check that every matrix job in a workflow sets strategy.fail-fast: false."""
    text = workflow_path.read_text(encoding='utf-8-sig')
    jobs_start = re.search(r'^jobs:[ \t]*(?:#.*)?$', text, re.M)
    if not jobs_start:
        return []
    rest = text[jobs_start.end():]
    top_end = re.search(r'(?m)^(?![ \t#])\S+:', rest)
    if top_end:
        rest = rest[:top_end.start()]
    jobs = list(re.finditer(r'^  ([\w-]+):[ \t]*(?:#.*)?$', rest, re.M))
    missing = []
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
        ff_match = re.search(r'^[ \t]+fail-fast:[ \t]*([^\s#]+)', strat_text, re.M)
        if not (ff_match and ff_match.group(1).strip('\'"').lower() == 'false'):
            missing.append(job_name)
    return missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    parity = modes.add_parser('parity')
    for argument in ('repo', 'tag', 'sha', 'workflow', 'branch', 'job'):
        parity.add_argument('--' + argument, required=True)
    releases = modes.add_parser('release-absent')
    releases.add_argument('--repo', required=True)
    releases.add_argument('--tag', required=True)
    syntax = modes.add_parser('package-syntax')
    syntax.add_argument('directory', type=Path)
    markdown = modes.add_parser('package-markdown')
    markdown.add_argument('directory', type=Path)
    wmatrix = modes.add_parser('workflow-matrix')
    wmatrix.add_argument('workflow', type=Path)
    records = modes.add_parser('candidate-records')
    records.add_argument('--plan', type=Path, required=True)
    records.add_argument('--queue', type=Path, required=True)
    records.add_argument('--queue-heading', required=True)
    records.add_argument('--candidate', required=True)
    qtestid = modes.add_parser('queue-test-id')
    qtestid.add_argument('--queue', type=Path, required=True)
    qtestid.add_argument('--queue-heading', required=True)
    qtestid.add_argument('--test-id')
    shipped = modes.add_parser('shipped-status')
    shipped.add_argument('--tracker', type=Path, required=True)
    shipped.add_argument('--receipt', type=Path, required=True)
    snotes = modes.add_parser('shipped-notes')
    snotes.add_argument('--tracker', type=Path, required=True)
    snotes.add_argument('--receipt', type=Path, required=True)
    snotes.add_argument('--queue', type=Path, required=True)
    snotes.add_argument('--candidate-receipt', type=Path, required=True)
    snotes.add_argument('--quick-context', type=Path, default=None,
                        help='also flag shipped IDs still described as open, and links to retired candidate headings')
    sums = modes.add_parser('compare-sums')
    sums.add_argument('first', type=Path)
    sums.add_argument('second', type=Path)
    ilog = modes.add_parser('install-log-evidence')
    ilog.add_argument('--log', type=Path, required=True)
    ilog.add_argument('--since', default=None,
                      help='YYYY-MM-DD cutoff (default 2026-11-04; pass 0000-01-01 to audit historical rows)')
    ilog.add_argument('--from-line', type=int, default=None,
                      help='enforce only on table rows at or after this 1-based line number')
    names = modes.add_parser('private-names')
    names.add_argument('--repo', type=Path, default=Path('.'))
    names.add_argument('--base', required=True)
    names.add_argument('--head', required=True)
    names.add_argument('--names', type=Path)
    names.add_argument('--notes', type=Path)
    args = parser.parse_args()
    try:
        if args.mode == 'parity':
            if not re.fullmatch(r'[0-9a-f]{40}', args.sha):
                raise ValueError('expected exact 40-character commit SHA')
            parity_state(args.repo, args.tag, args.sha, args.workflow, args.branch, args.job)
        elif args.mode == 'release-absent':
            require_release_absent(args.repo, args.tag)
        elif args.mode == 'package-syntax':
            package_syntax(args.directory)
        elif args.mode == 'package-markdown':
            package_markdown(args.directory)
        elif args.mode == 'workflow-matrix':
            missing = check_workflow_matrix(args.workflow)
            for job_name in missing:
                print('FAIL: matrix job %s is missing strategy.fail-fast: false' % job_name)
            if missing:
                raise ValueError('matrix job(s) missing fail-fast: false: %s' % ', '.join(missing))
            print('PASS: workflow matrix fail-fast check clean (%s)' % args.workflow.name)
        elif args.mode == 'candidate-records':
            records_mod = load_release_records()
            issues = records_mod.compare_candidate_records(args.plan, args.queue, args.queue_heading, args.candidate)
            for test, reason in issues:
                print('%s: %s' % (test, reason))
            if issues:
                raise ValueError('candidate plan and queue reconciliation failed')
            print('PASS: candidate plan and queue agree')
        elif args.mode == 'queue-test-id':
            records_mod = load_release_records()
            report = records_mod.queue_test_rows(args.queue.read_text(encoding='utf-8-sig'), args.queue_heading, args.test_id)
            print(json.dumps(report, indent=2))
            if report['duplicate_ids'] or report['duplicate_anchors']:
                raise ValueError('duplicate Test-column IDs or anchors detected')
            if args.test_id and len(report['matches']) != 1:
                raise ValueError('expected 1 Test-column definition for %s, found %d' % (args.test_id, len(report['matches'])))
            print('PASS: exact Test-column IDs and anchors verified')
        elif args.mode == 'shipped-notes':
            records_mod = load_release_records()
            findings = records_mod.stale_shipped_notes(args.tracker, args.receipt, args.queue, args.candidate_receipt)
            for item in findings:
                print('%s [%s] %s: %s' % (item['id'], item['field'], item['test'], item['clause']))
            if findings:
                raise ValueError('stale pending test wording found in shipped tracker row(s): %d' % len(findings))
            print('PASS: no stale pending test wording in shipped tracker rows')
            if args.quick_context is not None:
                context = records_mod.stale_quick_context(args.quick_context, args.receipt, args.queue)
                for item in context:
                    print('%s:%d [%s] %s: %s' % (args.quick_context.name, item['line'], item['kind'],
                                                 item['id'], item['clause']))
                if context:
                    raise ValueError('stale quick-context wording or links: %d' % len(context))
                print('PASS: quick context has no stale shipped wording or retired candidate links')
        elif args.mode == 'compare-sums':
            records_mod = load_release_records()
            left, right, issues = records_mod.compare_sums(args.first, args.second)
            for issue in issues:
                print('MISMATCH: ' + issue)
            if issues:
                raise ValueError('checksum manifests differ: %d file(s)' % len(issues))
            print('MATCH: %d entries agree by file name and SHA-256' % left)
        elif args.mode == 'install-log-evidence':
            records_mod = load_release_records()
            kwargs = {}
            if args.since is not None:
                kwargs['since'] = args.since
            if args.from_line is not None:
                kwargs['from_line'] = args.from_line
            issues = records_mod.check_install_log_evidence(args.log, **kwargs)
            for item in issues:
                print('line %d: %s' % (item['line'], item['reason']))
            if issues:
                raise ValueError('install-log rows missing required load evidence: %d' % len(issues))
            print('PASS: install-log evidence checks clean')
        elif args.mode == 'private-names':
            records_mod = load_release_records()
            hits = records_mod.private_names_in_outgoing(args.repo, args.base, args.head, args.names, args.notes)
            if hits is None:
                parser.exit(2, 'NOT RUN: no owner-designated private-names list\n')
            for path, number in hits:
                print('%s:%d' % (path, number))
            if hits:
                raise ValueError('private names found in outgoing text')
            print('PASS: no listed names found in outgoing text')
        else:
            records_mod = load_release_records()
            stale = records_mod.stale_shipped_rows(args.tracker, args.receipt)
            for item in stale:
                print(item)
            if stale:
                raise ValueError('receipt-listed tracker IDs still open: %d' % len(stale))
            print('PASS: no receipt-listed Proposed or Requested rows')
    except ParserUnavailable as exc:
        parser.exit(2, 'BLOCKED: %s\n' % exc)
    except (ValueError, KeyError, TypeError, OSError, SyntaxError, BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(1, 'FAIL: %s\n' % exc)


if __name__ == '__main__':
    main()
