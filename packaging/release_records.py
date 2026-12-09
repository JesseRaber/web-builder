"""Read-only release record checks for the private release preflight."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

TEST = r'T-GHR-[A-Z0-9-]+'
TRACKER = r'R-\d+\b'
IDENTITY = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
RECEIPT = re.compile(r'\[candidate receipt\]\(([^)#]+)\)', re.I)
PLAN_HEADER = ('Tip', 'Change for the next build', 'Candidate check', 'Pre-build result')
QUEUE_HEADER = ('Test', 'Tracker / build', 'Candidate check', 'Status')


def markdown_tables(text):
    for line_number, line in enumerate(text.splitlines(), 1):
        if line.startswith('|') and line.endswith('|'):
            yield line_number, tuple(cell.strip() for cell in line[1:-1].split('|'))


def stale_shipped_rows(tracker, shipped):
    """Return receipt-listed roadmap IDs whose current status is Proposed or Requested."""
    listed = {item['id'] for item in json.loads(shipped.read_text(encoding='utf-8-sig'))['changes']}
    stale = []
    header = None
    for _, cells in markdown_tables(tracker.read_text(encoding='utf-8-sig')):
        if 'ID' in cells and 'Status' in cells:
            header = cells.index('ID'), cells.index('Status')
        elif header and len(cells) > max(header):
            item_id, status = header
            if cells[item_id] in listed and re.match(r'(?:Proposed|Requested)\b', cells[status], re.I):
                stale.append(cells[item_id])
    return stale


def private_names_in_outgoing(repo, base, head, names_path, notes=None):
    """Return (path, line) hits, or None when no owner list was designated."""
    if names_path is None:
        return None
    names = tuple(line.strip().casefold() for line in
                  names_path.read_text(encoding='utf-8-sig').splitlines() if line.strip())
    if not names:
        raise ValueError('the designated private-names list is empty')

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=repo)

    start, stop = (git('rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
                   .decode('ascii').strip() for ref in (base, head))
    diff_args = ('diff', '--no-ext-diff', '--no-textconv', '--no-color', '--no-renames')
    paths = git(*diff_args, '--name-only', '-z', '--diff-filter=AMT', start, stop, '--')
    hits = set()
    for raw_path in paths.split(b'\x00'):
        if not raw_path:
            continue
        path = raw_path.decode('utf-8')
        diff = git('--literal-pathspecs', *diff_args, '--unified=0', start, stop, '--', path)
        number = None
        for line in diff.decode('utf-8', errors='replace').splitlines():
            hunk = re.match(r'^@@ .* \+(\d+)(?:,\d+)? @@', line)
            if hunk:
                number = int(hunk[1])
            elif number is not None and line.startswith(('+', ' ')):
                if line.startswith('+') and any(name in line[1:].casefold() for name in names):
                    hits.add((path, number))
                number += 1
    if notes is not None:
        for number, line in enumerate(notes.read_text(encoding='utf-8-sig').splitlines(), 1):
            if any(name in line.casefold() for name in names):
                hits.add((str(notes), number))
    return sorted(hits)


def rows_with_lines(text, header):
    rows = []
    lines = text.splitlines()
    table = '| ' + ' | '.join(header) + ' |'
    if lines.count(table) != 1:
        raise ValueError('expected one active table with header: ' + table)
    start_idx = lines.index(table) + 2
    for offset, line in enumerate(lines[start_idx:], start_idx + 1):
        if not line.startswith('|'):
            break
        cells = next(markdown_tables(line))[1]
        if len(cells) != len(header):
            raise ValueError('wrong number of cells: ' + line)
        rows.append((offset, cells))
    if not rows:
        raise ValueError('empty active table')
    return rows


def rows_for(text, header):
    return [cells for _, cells in rows_with_lines(text, header)]


def candidate_state(text):
    found = {word.lower() for word in re.findall(r'\bcandidate (pass|fail|pending)\b', text, re.I)}
    if re.search(r'repeat on (the )?candidate|candidate retest pending', text, re.I):
        found.add('pending')
    if len(found) != 1:
        raise ValueError('missing or ambiguous candidate status: ' + text)
    return found.pop()


def passing_receipt(record, status, test, candidate):
    matches = RECEIPT.findall(status)
    if len(matches) != 1:
        return False
    url = matches[0]
    path = Path(unquote(url))
    if path.is_absolute() or re.match(r'^[a-z][a-z0-9+.-]*:', url, re.I):
        return False
    try:
        data = json.loads((record.parent / path).read_text(encoding='utf-8-sig'))
        return (data['scope'] == 'candidate' and data['candidate'] == candidate and
                sum(entry['test'] == test for entry in data['results']) == 1 and
                any(entry['test'] == test and entry['result'] == 'PASS' for entry in data['results']))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def queue_test_rows(text, heading, test_id=None):
    """Count exact Test-column IDs and validate anchors separately from evidence links."""
    if text.splitlines().count(heading) != 1:
        raise ValueError('expected one active queue heading: ' + heading)
    level = len(heading.split(' ', 1)[0])
    before, after = text.split(heading, 1)
    base_line = before.count('\n') + 1
    section = re.split(r'(?m)^#{1,' + str(level) + '} ', after, maxsplit=1)[0]
    raw_rows = rows_with_lines(section, QUEUE_HEADER)
    parsed = []
    by_id = {}
    for rel_line, (label, second, third, status) in raw_rows:
        line_no = base_line + rel_line - 1
        match = re.fullmatch(r'<a id="([^"]+)"></a>(' + TEST + ')', label)
        if not match:
            raise ValueError('invalid Test column cell at line %d: %s' % (line_no, label))
        anchor, tid = match.groups()
        row = {'line': line_no, 'test': tid, 'anchor': anchor, 'tracker': second, 'status': status}
        parsed.append(row)
        by_id.setdefault(tid, []).append(row)
    anchor_counts = Counter(re.findall(r'<a id="([^"]+)"', text))
    duplicate_ids = [
        {'test': tid, 'rows': [{'line': r['line'], 'anchor': r['anchor']} for r in group]}
        for tid, group in sorted(by_id.items()) if len(group) > 1
    ]
    duplicate_anchors = sorted(a for a, count in anchor_counts.items() if count > 1)
    matches = by_id.get(test_id, []) if test_id else parsed
    return {
        'rows': parsed,
        'matches': matches,
        'duplicate_ids': duplicate_ids,
        'duplicate_anchors': duplicate_anchors,
    }


def _split_clauses(text):
    """Split note text into clauses without splitting inside inline backtick spans."""
    clauses = []
    buf = []
    in_code = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '`':
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if not in_code:
            if ch in '.;' and i + 1 < n and text[i + 1].isspace():
                buf.append(ch)
                piece = ''.join(buf).strip()
                if piece:
                    clauses.append(piece)
                buf = []
                i += 1
                while i < n and text[i].isspace():
                    i += 1
                continue
            if text[i:i + 3] == ' · ':
                piece = ''.join(buf).strip()
                if piece:
                    clauses.append(piece)
                buf = []
                i += 3
                continue
        buf.append(ch)
        i += 1
    piece = ''.join(buf).strip()
    if piece:
        clauses.append(piece)
    return clauses


def stale_shipped_notes(tracker, shipped, queue, candidate_receipt):
    """Report already-shipped tracker rows whose active Notes/Evidence still call a passed test pending."""
    listed = {item['id'] for item in json.loads(shipped.read_text(encoding='utf-8-sig'))['changes']}
    receipt_data = json.loads(candidate_receipt.read_text(encoding='utf-8-sig'))
    if receipt_data.get('scope') != 'candidate' or not IDENTITY.fullmatch(str(receipt_data.get('candidate', ''))):
        raise ValueError('candidate receipt must have scope=candidate and a full commit or SHA-256 identity')
    candidate_id = receipt_data['candidate']
    passed_in_receipt = {
        entry['test'] for entry in receipt_data.get('results', [])
        if isinstance(entry, dict) and entry.get('result') == 'PASS' and isinstance(entry.get('test'), str)
    }
    queue_text = queue.read_text(encoding='utf-8-sig')
    passed_in_queue = set()
    for _, cells in markdown_tables(queue_text):
        if len(cells) >= 4:
            m = re.fullmatch(r'<a id="[^"]+"></a>(' + TEST + ')', cells[0])
            if m and re.search(r'\bcandidate pass\b', cells[3], re.I):
                tid = m.group(1)
                if passing_receipt(queue, cells[3], tid, candidate_id):
                    url_matches = RECEIPT.findall(cells[3])
                    if len(url_matches) == 1:
                        target_path = (queue.parent / Path(unquote(url_matches[0]))).resolve()
                        if target_path == candidate_receipt.resolve():
                            passed_in_queue.add(tid)
    passed_both = passed_in_receipt & passed_in_queue
    dated_past = re.compile(
        r'^(?:on\s+\d{4}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b|'
        r'historical\b|earlier\b|as of\s+\d{4}-\d{2}-\d{2})', re.I)
    active_pending = re.compile(
        r'\bcandidate retest pending\b|\brequested,\s*unrun\b|\bis unrun\b|\bremains?\s+(?:unrun|pending)\b|'
        r'\bpending on (?:the )?candidate\b|\bnot yet run\b', re.I)
    explicit_retest = re.compile(
        r'\bcandidate retest pending\b|\brepeat on (?:the )?candidate\b|'
        r'\bretest on (?:the )?candidate\b|\bpending on (?:the )?candidate\b', re.I)
    passed_word = re.compile(r'\b(?:pass(?:ed)?|green|verified)\b', re.I)
    disposable_word = re.compile(r'\bdisposable\b', re.I)
    findings = []
    header = None
    notes_name = None
    for _, cells in markdown_tables(tracker.read_text(encoding='utf-8-sig')):
        if 'ID' in cells and 'Status' in cells:
            id_idx = cells.index('ID')
            status_idx = cells.index('Status')
            notes_idx = next((i for i, c in enumerate(cells)
                              if 'notes' in c.lower() or 'evidence' in c.lower()), None)
            if notes_idx is not None:
                header = (id_idx, status_idx, notes_idx)
                notes_name = cells[notes_idx]
            else:
                header = None
        elif header and len(cells) > max(header):
            id_idx, status_idx, notes_idx = header
            row_id, status_val, notes_val = cells[id_idx], cells[status_idx], cells[notes_idx]
            if row_id not in listed or not re.match(r'Shipped\b', status_val, re.I):
                continue
            clauses = _split_clauses(notes_val)
            prev_tests = []
            prev_passed_clean = False
            seen_for_row = set()
            for clause in clauses:
                found_tests = re.findall(r'\b' + TEST + r'\b', clause)
                clause_passed_clean = bool(
                    found_tests and passed_word.search(clause)
                    and not disposable_word.search(clause)
                    and not active_pending.search(clause)
                )
                if dated_past.match(clause) and not active_pending.search(clause):
                    prev_tests = found_tests
                    prev_passed_clean = clause_passed_clean
                    continue
                if dated_past.match(clause) and re.search(r'\b(?:was|were|had)\b', clause, re.I):
                    prev_tests = found_tests
                    prev_passed_clean = False
                    continue
                if active_pending.search(clause):
                    if found_tests:
                        targets = found_tests
                    elif explicit_retest.search(clause) or not prev_passed_clean:
                        targets = prev_tests
                    else:
                        targets = []
                    for tid in targets:
                        if tid in passed_both and tid not in seen_for_row:
                            seen_for_row.add(tid)
                            findings.append({'id': row_id, 'field': notes_name, 'test': tid, 'clause': clause})
                if found_tests:
                    prev_tests = found_tests
                    prev_passed_clean = clause_passed_clean
    return findings


HISTORICAL_EVIDENCE_CUTOFF = '2026-11-04'
BARE_ENTRYPOINT_NAMES = {'skill.md', 'plugin.json', 'readme.md'}


def _has_valid_evidence_pointer(ev_val):
    """Return True if the Evidence cell contains a concrete evidence link, path, URL, or session ID."""
    for target in re.findall(r'\[[^\]]+\]\(([^)\s]+)\)', ev_val):
        base = target.split('#', 1)[0].split('?', 1)[0].rstrip('/').rsplit('/', 1)[-1].lower()
        if base and base not in BARE_ENTRYPOINT_NAMES:
            return True
    if re.search(r'https?://\S+', ev_val, re.I):
        return True
    for match in re.finditer(
        r'(?<![A-Za-z0-9_./\\-])(?:[A-Za-z0-9_.-]+[\\/])+[A-Za-z0-9_.-]+\.(?:md|json|png|jpg|jpeg|txt|log)\b',
        ev_val, re.I,
    ):
        base = re.split(r'[\\/]', match.group(0))[-1].lower()
        if base not in BARE_ENTRYPOINT_NAMES:
            return True
    if re.search(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', ev_val, re.I):
        return True
    if re.search(
        r'\b(?:session|chat|task|conversation|thread)\s+(?:id[:\s]+)?(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{6,}\b',
        ev_val, re.I,
    ):
        return True
    return False


def check_install_log_evidence(log_path, since=HISTORICAL_EVIDENCE_CUTOFF, from_line=None):
    """Reject loaded-smoke-pass or confirmed-in-host rows lacking an evidence pointer in Evidence.

    Rows earlier than `since` (default 2026-11-04, before the linked-evidence convention) or
    earlier than `from_line` are preserved append-only without failing. Pass `since=''` or
    `since='0000-01-01'` to audit historical rows as well.
    """
    text = log_path.read_text(encoding='utf-8-sig')
    header = None
    issues = []
    for line_no, cells in markdown_tables(text):
        lowered = [c.lower() for c in cells]
        if 'result' in lowered and 'evidence' in lowered and 'host load' in lowered:
            date_idx = next((i for i, c in enumerate(lowered) if c.startswith('date')), None)
            header = (date_idx, lowered.index('result'), lowered.index('evidence'), lowered.index('host load'))
            continue
        if header is None:
            continue
        date_idx, res_idx, ev_idx, load_idx = header
        needed = [idx for idx in header if idx is not None]
        if len(cells) <= max(needed):
            continue
        if all(re.fullmatch(r':?-+:?', c) for c in cells):
            continue
        if from_line is not None and line_no < from_line:
            continue
        if since and date_idx is not None:
            dm = re.match(r'\s*(\d{4}-\d{2}-\d{2})(?!\d)', cells[date_idx])
            if dm and dm.group(1) < since:
                continue
        result_val, ev_val, load_val = cells[res_idx], cells[ev_idx], cells[load_idx]
        needs_link = bool(
            re.search(r'\bloaded-smoke-pass\b', result_val, re.I) or
            re.search(r'\bconfirmed in host\b', load_val, re.I)
        )
        if not needs_link:
            continue
        if not _has_valid_evidence_pointer(ev_val):
            issues.append({
                'line': line_no,
                'result': result_val,
                'host_load': load_val,
                'evidence': ev_val,
                'reason': 'loaded-smoke-pass or confirmed-load row requires a saved evidence file or fresh-session ID/link in Evidence',
            })
    return issues


def parse_records(rows, queue):
    records, duplicates, seen_rows = {}, [], {}
    for item in rows:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], int):
            line_no, (label, second, third, status) = item
        else:
            line_no, (label, second, third, status) = None, item
        if queue:
            anchor, test = re.fullmatch(r'<a id="([^"]+)"></a>(' + TEST + ')', label).groups()
            link = anchor
            tracker = second
        else:
            test, link = re.fullmatch(r'\[(' + TEST + r')\]\(([^)]+)\)', third).groups()
            tracker = label
        if test in records:
            if queue and line_no is not None:
                prev_line, prev_anchor = seen_rows[test]
                duplicates.append([test, 'duplicate queue row (lines %d #%s and %d #%s)'
                                   % (prev_line, prev_anchor, line_no, link)])
            else:
                duplicates.append([test, 'duplicate queue row' if queue else 'duplicate plan row'])
        else:
            seen_rows[test] = (line_no, link)
        records[test] = (re.match(TRACKER, tracker)[0], candidate_state(status), link, status)
    return records, duplicates


def compare_candidate_records(plan, queue, heading, candidate):
    if not IDENTITY.fullmatch(candidate):
        raise ValueError('expected full candidate commit SHA or SHA-256 artifact digest')
    text = queue.read_text(encoding='utf-8-sig')
    if text.splitlines().count(heading) != 1:
        raise ValueError('expected one active queue heading: ' + heading)
    level = len(heading.split(' ', 1)[0])
    before, after = text.split(heading, 1)
    base_line = before.count('\n') + 1
    section = re.split(r'(?m)^#{1,' + str(level) + '} ', after, maxsplit=1)[0]
    anchors = Counter(re.findall(r'<a id="([^"]+)"', text))
    planned, issues = parse_records(rows_for(plan.read_text(encoding='utf-8-sig'), PLAN_HEADER), False)
    queue_rows = [(base_line + rel - 1, cells) for rel, cells in rows_with_lines(section, QUEUE_HEADER)]
    queued, duplicates = parse_records(queue_rows, True)
    issues.extend(duplicates)
    for test in sorted(planned.keys() | queued.keys()):
        if test not in planned or test not in queued:
            issues.append([test, 'missing plan row' if test not in planned else 'missing queue row'])
            continue
        plan_id, plan_state, url, plan_status = planned[test]
        queue_id, queue_state, anchor, queue_status = queued[test]
        target, _, fragment = url.partition('#')
        if ((plan.parent / unquote(target)).resolve() != queue.resolve()
                or fragment != anchor or anchors[anchor] != 1):
            issues.append([test, 'queue link'])
        if plan_id != queue_id:
            issues.append([test, 'roadmap ID'])
        if plan_state != queue_state:
            issues.append([test, 'candidate status'])
        elif plan_state == 'pass' and not (
                passing_receipt(plan, plan_status, test, candidate)
                and passing_receipt(queue, queue_status, test, candidate)):
            issues.append([test, 'candidate PASS receipt'])
    return issues


STALE_CONTEXT = re.compile(
    r'\bready to carry forward\b|\bpending\b|\bnext-build prep\b|\bawaits? the next\b|\bunrun\b', re.I)
CANDIDATE_FRAGMENT = re.compile(r'\]\(([^)#\s]*)#(after-v[0-9]+-+next-candidate)\)', re.I)


def heading_slugs(text):
    """GitHub-style anchors for the Markdown headings in text, plus explicit <a id> anchors."""
    slugs = {anchor.lower() for anchor in re.findall(r'<a id="([^"]+)"', text)}
    for line in text.splitlines():
        match = re.match(r'#{1,6}[ \t]+(.*?)[ \t]*#*$', line)
        if match:
            title = re.sub(r'[^\w\- ]', '', match.group(1).strip().lower())
            slugs.add(title.replace(' ', '-'))
    return slugs


def stale_quick_context(quick_context, shipped, queue):
    """Report quick-context prose that still treats a shipped item as open, or links a retired candidate heading.

    Read-only. A candidate-heading link is stale when its fragment no longer resolves to a heading in the queue.
    """
    listed = {item['id'] for item in json.loads(shipped.read_text(encoding='utf-8-sig'))['changes']}
    slugs = heading_slugs(queue.read_text(encoding='utf-8-sig'))
    # Match the shipped IDs themselves, whole: IDs are not all R-<number>, and R-290-followup is not R-290.
    shipped_id = re.compile(r'(?<![A-Za-z0-9_-])(?:%s)(?![A-Za-z0-9_-])' % '|'.join(
        re.escape(item) for item in sorted(listed, key=len, reverse=True))) if listed else None
    findings = []
    for number, line in enumerate(quick_context.read_text(encoding='utf-8-sig').splitlines(), 1):
        for clause in _split_clauses(line):
            if STALE_CONTEXT.search(clause):
                for row_id in sorted(set(shipped_id.findall(clause))) if shipped_id else ():
                    findings.append({'line': number, 'kind': 'shipped-id', 'id': row_id, 'clause': clause})
        for target, fragment in CANDIDATE_FRAGMENT.findall(line):
            if Path(unquote(target)).name == queue.name and fragment.lower() not in slugs:
                findings.append({'line': number, 'kind': 'retired-heading', 'id': '#' + fragment,
                                 'clause': 'link to a candidate heading that is no longer in ' + queue.name})
    return findings


def read_sums_file(path):
    """{name: sha256} from a sha256sum file in text (two spaces) or binary (space and asterisk) format."""
    raw = path.read_bytes()
    text = raw.decode('utf-16') if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else raw.decode('utf-8-sig')
    entries = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        match = re.fullmatch(r'([0-9A-Fa-f]{64})[ \t]+\*?(\S.*?)[ \t]*', line)
        if not match:
            raise ValueError('%s:%d: not a sha256sum line' % (path.name, number))
        name = match.group(2)
        if name in entries:
            raise ValueError('%s:%d: duplicate entry %s' % (path.name, number, name))
        entries[name] = match.group(1).lower()
    if not entries:
        raise ValueError('%s: no checksum entries' % path.name)
    return entries


def compare_sums(first, second):
    """Differences between two checksum manifests by file name. Order, line endings and the * marker are ignored."""
    left, right = read_sums_file(first), read_sums_file(second)
    same_name = first.name == second.name
    issues = []
    for name in sorted(set(left) | set(right)):
        if name not in right:
            issues.append('%s: only in %s' % (name, 'the first file' if same_name else first.name))
        elif name not in left:
            issues.append('%s: only in %s' % (name, 'the second file' if same_name else second.name))
        elif left[name] != right[name]:
            issues.append('%s: hash differs (%s vs %s)' % (name, left[name][:12], right[name][:12]))
    return len(left), len(right), issues
