#!/usr/bin/env python3
"""Read-only verification of downloaded release assets.

Compares a folder of downloaded release assets with its SHA256SUMS.txt,
optionally with the GitHub release metadata (JSON from `gh api`, or from
`gh release view --json`, whose field names are mapped) and with a local
candidate build. Never downloads, uploads or changes anything.

Usage:
  python verify_release.py --assets DIR [--version X.Y.Z]
                           [--release-json FILE] [--candidate DIR]
                           [--notes packaging/RELEASE_NOTES_vX.Y.Z.md]
                           [--expected-author github-actions[bot]]
                           [--expect-channel stable|preview] [--plugin-contracts FILE]
  python verify_release.py --release-list-json FILE --channel stable|preview
                           [--list-complete] [--tag vX.Y.Z]

Release JSON from `gh release view` must name every field the checks read:
  gh release view vX.Y.Z --json tagName,name,author,body,isDraft,isPrerelease,isImmutable,publishedAt,assets
A field left out of --json is reported as missing, not as false. The REST
record (`gh api repos/<owner>/<repo>/releases/tags/vX.Y.Z`) has them all.

Exit 0 when every requested check passed, 1 when any failed, 2 on usage errors.
Snapshot mode: 0 FOUND, 1 no published match/channel mismatch, 2 INCOMPLETE.
"""
import argparse
import datetime
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile

__version__ = '1.11.0'
SUMS = 'SHA256SUMS.txt'
WORKFLOW_AUTHOR = 'github-actions[bot]'
LOCAL_EVIDENCE = 'BUILD_EVIDENCE.json'
KNOWN_ISSUES = re.compile(r'^#{2,3} Known issues \(added \d{4}-\d{2}-\d{2}', re.I)


def release_status(data, channel, complete=False, tag=None, tag_prefix=None):
    """Inspect a captured release-list snapshot, never fetch or upgrade anything.

    Selection means most recently published in the requested channel, not GitHub's
    manually designated latest or highest semantic version. Exact tags never fall
    back. Absence applies only to a complete snapshot visible to its source account.
    """
    try:
        if channel not in ('stable', 'preview'):
            raise ValueError('explicit stable or preview channel required')
        if tag is not None and (not isinstance(tag, str) or not tag.strip() or tag != tag.strip()):
            raise ValueError('exact tag must be nonempty and have no surrounding whitespace')
        if tag_prefix is not None and (tag is not None or
                                       not re.fullmatch(r'[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*-v', tag_prefix)):
            raise ValueError('use a component prefix such as software-v with no exact tag')
        if not isinstance(data, list):
            raise ValueError('expected release-list array, not an API error/latest response')
        if any(isinstance(page, list) for page in data) and not all(isinstance(page, list) for page in data):
            raise ValueError('mixed pages and release entries')
        rows = []
        for page in data:
            if isinstance(page, list):
                rows.extend(page)
            else:
                rows.append(page)
        seen, published, drafts = set(), [], []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('invalid release-list entry')
            name = row.get('tag_name')
            if not isinstance(name, str) or not name.strip() or name in seen:
                raise ValueError('missing or duplicate release tag')
            seen.add(name)
            if type(row.get('draft')) is not bool or type(row.get('prerelease')) is not bool:
                raise ValueError('draft/prerelease state must be explicit booleans')
            if row['draft']:
                drafts.append(row)
                continue
            stamp = row.get('published_at')
            if not isinstance(stamp, str):
                raise ValueError('published release missing published_at')
            date = datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if date.utcoffset() is None:
                raise ValueError('published_at needs timezone')
            published.append((date, row))
        counts = {'published_stable': sum(not r['prerelease'] for _, r in published),
                  'published_preview': sum(r['prerelease'] for _, r in published),
                  'drafts': len(drafts)}
        result = dict(channel=channel, requested_tag=tag, selected=None, **counts)
        if not complete:
            return dict(result, status='INCOMPLETE', reason='pagination completeness unconfirmed')
        if tag is not None:
            found = [r for _, r in published if r['tag_name'] == tag]
            if not found:
                status = 'DRAFT_ONLY' if any(r['tag_name'] == tag for r in drafts) else 'NO_TAG_MATCH'
                return dict(result, status=status)
            if found[0]['prerelease'] != (channel == 'preview'):
                return dict(result, status='CHANNEL_MISMATCH')
            selected = found[0]
        else:
            def component(name):
                match = re.match(r'^([A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*-v)(?=\d+\.)', name)
                return match.group(1) if match else ''

            prefixes = {component(r['tag_name']) for _, r in published}
            if tag_prefix is None and len(prefixes) > 1:
                labels = sorted(prefix or '(unprefixed)' for prefix in prefixes)
                return dict(result, status='INCOMPLETE', component_prefixes=labels,
                            reason='mixed component releases; select --tag-prefix or an exact tag')
            matches = [(dt, r) for dt, r in published
                       if r['prerelease'] == (channel == 'preview')
                       and (tag_prefix is None or component(r['tag_name']) == tag_prefix)]
            if tag_prefix and not matches:
                return dict(result, status='NO_COMPONENT_RELEASE', tag_prefix=tag_prefix)
            if not matches:
                status = 'NO_PUBLISHED_RELEASE' if not published else 'NO_' + channel.upper() + '_RELEASE'
                return dict(result, status=status)
            latest = max(dt for dt, _ in matches)
            candidates = [r for dt, r in matches if dt == latest]
            if len(candidates) != 1:
                return dict(result, status='INCOMPLETE', reason='publication-time tie; select an exact tag')
            selected = candidates[0]
        return dict(result, status='FOUND', selected={k: selected[k] for k in
                    ('tag_name', 'draft', 'prerelease', 'published_at')})
    except (ValueError, TypeError, OverflowError) as exc:
        return {'status': 'INCOMPLETE', 'channel': channel, 'requested_tag': tag,
                'selected': None, 'reason': str(exc)}


def safe_stdout():
    if hasattr(sys.stdout, 'buffer'):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', newline='\n')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def read_sums(path):
    rows = {}
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        if not line.strip():
            continue
        match = re.fullmatch(r'([0-9a-fA-F]{64})\s+\*?([^\s/\\:]+)', line.strip())
        if not match:
            raise ValueError('malformed checksum line %d' % number)
        digest, name = match.groups()
        if name in ('.', '..', SUMS, LOCAL_EVIDENCE) or name in rows:
            raise ValueError('duplicate or reserved checksum filename: %s' % name)
        rows[name] = digest.lower()
    if not rows:
        raise ValueError('empty checksum manifest')
    if not any(name.endswith('.zip') for name in rows):
        raise ValueError('checksum manifest contains no release archives')
    return rows


def check_sums(assets, out):
    sums_path = assets / SUMS
    if not sums_path.is_file():
        out.append(('FAIL', 'no %s in %s; use a reviewed release manifest (individual sidecars are not supported)' % (SUMS, assets)))
        return {}
    try:
        listed = read_sums(sums_path)
    except (OSError, UnicodeError, ValueError) as e:
        out.append(('FAIL', '%s: %s' % (SUMS, e)))
        return {}
    entries = list(assets.iterdir())
    unexpected = [p.name for p in entries if p.is_symlink() or not p.is_file() or
                  getattr(p.lstat(), 'st_file_attributes', 0) & 0x400]
    if unexpected:
        out.append(('FAIL', 'asset folder may contain only ordinary files: %s' % unexpected))
        return {}
    present = {p.name: p for p in entries if p.name != SUMS}
    actual = {}
    for name, want in sorted(listed.items()):
        if name not in present:
            out.append(('FAIL', 'listed but not downloaded: %s' % name))
            continue
        got = sha256(present[name])
        actual[name] = got
        out.append(('PASS' if got == want else 'FAIL',
                    '%s sha256 %s %s' % (name, got[:12], 'matches SHA256SUMS' if got == want else '!= ' + want[:12])))
    for name in sorted(set(present) - set(listed)):
        if name != LOCAL_EVIDENCE:
            out.append(('FAIL', 'file not listed in SHA256SUMS: %s' % name))
    evidence = assets / LOCAL_EVIDENCE
    if evidence.exists():
        check_evidence(evidence, listed, out)
    return actual


def check_evidence(path, listed, out):
    """Local evidence is not published; if supplied it must describe these ZIPs."""
    try:
        evidence = json.loads(path.read_text(encoding='utf-8'))
        packages = evidence['packages']
        expected = {n: d for n, d in listed.items() if n.endswith('.zip')}
        got = {n: item['sha256'] for n, item in packages.items()}
        if got != expected:
            raise ValueError('package set or hashes differ from SHA256SUMS')
        out.append(('PASS', '%s agrees with checksum manifest' % path.name))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError) as e:
        out.append(('FAIL', '%s: invalid build evidence: %s' % (path.name, e)))


def check_zips(assets, actual, version, out, bundle_zip=None):
    for name in sorted(actual):
        if not name.endswith('.zip'):
            continue
        if version and name != bundle_zip and ('-%s-' % version) not in name:
            out.append(('FAIL', '%s does not carry version %s' % (name, version)))
        try:
            with zipfile.ZipFile(assets / name) as z:
                bad = z.testzip()
                names = z.namelist()
            ok = bad is None and len(names) == len(set(names))
            out.append(('PASS' if ok else 'FAIL', '%s zip integrity (%d members)' % (name, len(names))))
        except zipfile.BadZipFile as e:
            out.append(('FAIL', '%s is not a valid zip: %s' % (name, e)))


def contract_paths(values):
    """Validate a nonempty list of unique, relative ZIP file paths."""
    if not isinstance(values, list) or not values:
        raise ValueError('expected a nonempty path list')
    seen = set()
    for value in values:
        if (not isinstance(value, str) or '\\' in value or ':' in value or
                '\0' in value or any(part in ('', '.', '..') for part in value.split('/'))):
            raise ValueError('invalid archive path: %r' % value)
        if value in seen:
            raise ValueError('duplicate archive path: %s' % value)
        seen.add(value)
    return seen


def check_skill_identity(archive, path, name, version):
    lines = archive.read(path).decode('utf-8-sig').splitlines()
    if not lines or lines[0] != '---' or '---' not in lines[1:]:
        raise ValueError('%s: missing frontmatter' % path)
    header = lines[1:lines.index('---', 1)]
    names = re.findall(r'^name: *([a-z0-9-]+) *$', '\n'.join(header), re.M)
    metadata_headers = [i for i, line in enumerate(header) if re.fullmatch(r'metadata: *', line)]
    versions = []
    if len(metadata_headers) == 1:
        for line in header[metadata_headers[0] + 1:]:
            if line and not line.startswith((' ', '\t')):
                break
            if re.match(r'^  version\s*:', line):
                match = re.fullmatch(r'  version: *(["\x27])(\d+\.\d+\.\d+)\1 *', line)
                versions.append(match[2] if match else '<invalid>')
    if names != [name] or versions != [version]:
        raise ValueError('%s: expected %s v%s; found names %r and versions %r' %
                         (path, name, version, names, versions))


def check_plugin_layout(archive, contract):
    """Check one host ZIP against an independently declared file and skill set."""
    if not isinstance(contract, dict) or set(contract) != {'manifest', 'files', 'skills'}:
        raise ValueError('expected manifest, files and skills')
    expected_files = contract_paths(contract['files'])
    manifest = contract['manifest']
    if not isinstance(manifest, str) or manifest not in expected_files or not manifest.endswith('.json'):
        raise ValueError('manifest must be a declared JSON file path')
    skills = contract['skills']
    expected_entrypoints = {path for path in expected_files if path.split('/')[-1] == 'SKILL.md'}
    if not isinstance(skills, dict) or not skills or set(skills) != expected_entrypoints:
        raise ValueError('declare every SKILL.md and its expected identity')
    seen_names = set()
    with zipfile.ZipFile(archive) as plugin:
        paths = contract_paths([item.filename for item in plugin.infolist() if not item.is_dir()])
        if paths != expected_files:
            raise ValueError('file set differs (missing: %s; extra: %s)' %
                             (', '.join(sorted(expected_files - paths)),
                              ', '.join(sorted(paths - expected_files))))
        if not isinstance(json.loads(plugin.read(manifest).decode('utf-8')), dict):
            raise ValueError('manifest must contain a JSON object')
        for path, expected in sorted(skills.items()):
            if not isinstance(expected, dict) or set(expected) != {'name', 'version'}:
                raise ValueError('%s: expected name and version' % path)
            name, version = expected['name'], expected['version']
            if (not isinstance(name, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or
                    not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+', version)):
                raise ValueError('%s: invalid expected name or version' % path)
            if name in seen_names:
                raise ValueError('duplicate declared skill name: %s' % name)
            seen_names.add(name)
            check_skill_identity(plugin, path, name, version)
    return len(skills)


def archive_hashes(archive):
    """Hash file members without extracting them or accepting ZIP path aliases."""
    files = [entry for entry in archive.infolist() if not entry.is_dir()]
    names = contract_paths([entry.filename for entry in files])
    dirs = [entry.filename.rstrip('/') for entry in archive.infolist() if entry.is_dir()]
    if dirs:
        contract_paths(dirs)
        parents = {str(parent) for name in names for parent in PurePosixPath(name).parents}
        if set(dirs) - parents or set(dirs) & names:
            raise ValueError('unexpected or conflicting ZIP directory entries')
    hashes = {}
    for entry in files:
        if (entry.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError('linked ZIP member: ' + entry.filename)
        with archive.open(entry) as source:
            digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(1 << 20), b''):
                digest.update(chunk)
        hashes[entry.filename] = digest.hexdigest()
    return hashes


def check_bundle_lock(archive_path, lock_path, version, component_dirs, out):
    """Verify the reviewed wrapper lock against independent component downloads."""
    try:
        lock = json.loads(lock_path.read_text(encoding='utf-8-sig'))
        if lock['bundleVersion'] != version:
            raise ValueError('bundle lock wrapper version does not match requested version')
        files = lock['files']
        paths = contract_paths([entry['path'] for entry in files])
        expected = {entry['path']: entry['sha256'] for entry in files}
        if any(not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
               for digest in expected.values()):
            raise ValueError('invalid member SHA-256 in bundle lock')
        components = lock['components']
        names = [item['name'] for item in components]
        if not names or len(set(names)) != len(names) or set(names) != set(component_dirs):
            raise ValueError('supply one independently downloaded release directory for each locked component')

        with zipfile.ZipFile(archive_path) as wrapper:
            members = archive_hashes(wrapper)
            if members.keys() != paths:
                raise ValueError('bundle member set differs (missing: %s; extra: %s)' %
                                 (sorted(paths - members.keys()), sorted(members.keys() - paths)))
            for path, digest in expected.items():
                if members[path] != digest:
                    raise ValueError('bundle member hash differs: ' + path)
            manifests = paths & {'plugin.json', '.claude-plugin/plugin.json', '.codex-plugin/plugin.json'}
            if not manifests:
                raise ValueError('bundle lock has no supported wrapper manifest')
            for path in sorted(manifests):
                if json.loads(wrapper.read(path).decode('utf-8-sig'))['version'] != version:
                    raise ValueError('wrapper manifest version differs: ' + path)

            child_paths = {}
            for pin in components:
                name, child_version = pin['name'], pin['version']
                if (not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or
                        not re.fullmatch(r'\d+\.\d+\.\d+', child_version)):
                    raise ValueError('invalid component name or version')
                filename = '%s-%s-UNIVERSAL-skill.zip' % (name, child_version)
                directory = component_dirs[name]
                component_checks = []
                actual = check_sums(directory, component_checks)
                failures = [message for status, message in component_checks if status == 'FAIL']
                if failures:
                    raise ValueError('%s release manifest: %s' % (name, '; '.join(failures)))
                if filename not in actual or actual[filename] != pin['archiveSha256']:
                    raise ValueError('%s UNIVERSAL release archive does not match component pin' % name)
                with zipfile.ZipFile(directory / filename) as universal:
                    prefix = name + '/'
                    payload = archive_hashes(universal)
                    if (type(pin['fileCount']) is not int or len(payload) != pin['fileCount'] or
                            any(not path.startswith(prefix) for path in payload)):
                        raise ValueError('%s UNIVERSAL file count or root differs' % name)
                    entrypoint = prefix + 'SKILL.md'
                    check_skill_identity(universal, entrypoint, name, child_version)
                    child_paths.update(('skills/' + path, digest) for path, digest in payload.items())

            payload = {path: digest for path, digest in members.items() if path.startswith('skills/')}
            if child_paths != payload:
                differences = sorted(path for path in payload.keys() | child_paths.keys()
                                     if payload.get(path) != child_paths.get(path))
                raise ValueError('bundle component payload differs from UNIVERSAL: %s' % differences)
        out.append(('PASS', 'bundle wrapper %s, %d component release manifests and %d locked members' %
                    (version, len(names), len(members))))
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError,
            RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
        out.append(('FAIL', 'bundle verification: %s' % exc))


def check_plugin_contracts(path, assets, actual, out):
    try:
        contracts = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(contracts, dict) or not contracts:
            raise ValueError('expected a nonempty object keyed by asset filename')
    except (OSError, UnicodeError, ValueError) as exc:
        out.append(('FAIL', 'invalid plugin contract file: %s' % exc))
        return
    for name, contract in sorted(contracts.items()):
        try:
            if name not in actual or not name.endswith('.zip'):
                raise ValueError('asset is missing from the verified ZIP inventory')
            count = check_plugin_layout(assets / name, contract)
            out.append(('PASS', '%s plugin manifest, file set and %d skill identities' % (name, count)))
        except (OSError, UnicodeError, ValueError, zipfile.BadZipFile) as exc:
            out.append(('FAIL', '%s plugin contract: %s' % (name, exc)))


# `gh release view --json` names -> REST names (gh 2.103.3, observed 2026-11-03).
GH_FIELDS = {'tagName': 'tag_name', 'isDraft': 'draft', 'isPrerelease': 'prerelease',
             'isImmutable': 'immutable', 'publishedAt': 'published_at'}


def map_gh_fields(data, out):
    """Return data with gh field names mapped to REST, or None on a conflict."""
    found = [k for k in GH_FIELDS if k in data]
    if not found:
        return data
    data = dict(data)
    for gh_key in found:
        rest_key = GH_FIELDS[gh_key]
        value = data.pop(gh_key)
        if rest_key in data and data[rest_key] != value:
            out.append(('FAIL', 'release JSON has conflicting %s and %s' % (gh_key, rest_key)))
            return None
        data[rest_key] = value
    out.append(('INFO', 'gh release view field names mapped to REST: %s' % ', '.join(found)))
    return data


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


def load_release(path, out):
    try:
        data = json.loads(read_json_text(path))
    except (OSError, UnicodeError, ValueError) as e:
        out.append(('FAIL', 'invalid release JSON: %s' % e))
        return None
    if not isinstance(data, dict):
        out.append(('FAIL', 'release JSON must be ONE release object, not a %s; select it with '
                            "--jq '.[] | select(.tag_name==\"vX.Y.Z\")'" % type(data).__name__))
        return None
    data = map_gh_fields(data, out)
    if data is None:
        return None
    entries = data.get('assets')
    if not isinstance(data.get('author') or {}, dict) or not isinstance(data.get('name') or '', str):
        out.append(('FAIL', 'invalid release author/title metadata'))
        return None
    if not isinstance(entries, list) or not entries:
        out.append(('FAIL', 'release JSON has no asset list'))
        return None
    names = set()
    for entry in entries:
        name = entry.get('name') if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not re.fullmatch(r'[^\s/\\:]+', name)
                or name in ('.', '..') or name in names
                or not isinstance(entry.get('digest') or '', str)):
            out.append(('FAIL', 'invalid or duplicate release asset metadata'))
            return None
        names.add(name)
    return data


def count_downloads(assets, data, out):
    """Report first, so an incomplete download is visible before any per-file FAIL."""
    listed = [a.get('name') for a in data.get('assets', [])]
    got = sum(1 for n in listed if (assets / n).is_file())
    out.append(('INFO' if got == len(listed) else 'FAIL',
                'downloaded %d of %d listed assets' % (got, len(listed))))


def check_identity(data, version, expected_author, out):
    author = (data.get('author') or {}).get('login')
    title = data.get('name')
    out.append(('INFO', 'release author=%s title=%r' % (author, title)))
    if author != expected_author:
        out.append(('FAIL', 'release created by %s, not %s: hand-created releases are not allowed '
                            '(publish.md Never)' % (author, expected_author)))
    if version and not (title or '').endswith(' v' + version):
        out.append(('FAIL', 'release title %r does not end with " v%s" (workflow title is "<skill> v<version>")' % (title, version)))


def _norm(text):
    return '\n'.join(l.rstrip() for l in text.replace('\r\n', '\n').strip().split('\n'))


def check_body(data, notes_path, out):
    if 'body' not in data:
        out.append(('FAIL', 'release JSON has no body field: add body to the gh release view --json '
                            'field list, or use the REST record (gh api .../releases/tags/<tag>)'))
        return
    body = _norm(data.get('body') or '')
    notes = _norm(Path(notes_path).read_text(encoding='utf-8-sig'))
    if body == notes:
        out.append(('PASS', 'release body == %s' % Path(notes_path).name))
        return
    if body.startswith(notes):
        extra = body[len(notes):].lstrip('\n')
        if KNOWN_ISSUES.match(extra):
            out.append(('PASS', 'release body == notes file + appended dated Known issues section (publish.md section 5)'))
            return
    out.append(('FAIL', 'release body differs from %s (only an appended "## Known issues (added YYYY-MM-DD)" '
                        'section is allowed after publish)' % Path(notes_path).name))


def check_release_json(data, assets, version, out, expect_published=False, expect_immutable=False,
                       allow_missing_digest=False, expect_channel=None, expected_tag=None, expect_draft=False):
    tag = data.get('tag_name')
    expected_tag = expected_tag or ('v' + version if version else None)
    if expected_tag and tag != expected_tag:
        out.append(('FAIL', 'release tag %r is not %s' % (tag, expected_tag)))
    out.append(('INFO', 'release %s draft=%s prerelease=%s immutable=%s' % (
        tag, data.get('draft'), data.get('prerelease'), data.get('immutable'))))
    if expect_channel:
        known = type(data.get('prerelease')) is bool
        matches = known and data['prerelease'] == (expect_channel == 'preview')
        out.append(('PASS' if matches else 'FAIL', 'expected %s channel; prerelease=%r' %
                    (expect_channel, data.get('prerelease'))))
    if expect_published and data.get('draft') is not False:
        out.append(('FAIL', 'release is still a draft (or draft state unknown)'))
    if expect_draft:
        matches = data.get('draft') is True
        out.append(('PASS' if matches else 'FAIL', 'expected an explicit draft; draft=%r' % data.get('draft')))
    if expect_immutable and 'immutable' not in data:
        out.append(('FAIL', 'release JSON has no immutable field: add isImmutable to the gh release view --json '
                            'field list, or use the REST record (gh api .../releases/tags/<tag>)'))
    elif expect_immutable and data.get('immutable') is not True:
        out.append(('FAIL', 'release is not immutable'))
    gh = {a['name']: a for a in data.get('assets', [])}
    local = {p.name for p in assets.iterdir() if p.is_file() and p.name != LOCAL_EVIDENCE}
    for name in sorted(set(gh) - local):
        out.append(('FAIL', 'on GitHub but not downloaded: %s' % name))
    for name in sorted(set(gh) & local):
        a = gh[name]
        d = (a.get('digest') or '')
        if a.get('state') not in (None, 'uploaded'):
            out.append(('FAIL', '%s state is %s' % (name, a.get('state'))))
        if not d.startswith('sha256:'):
            if not allow_missing_digest:
                out.append(('FAIL', '%s: GitHub returned no sha256 digest' % name))
                continue
            out.append(('WARN', '%s: GitHub returned no sha256 digest; size-only check' % name))
            ok = a.get('size') == (assets / name).stat().st_size
            out.append(('PASS' if ok else 'FAIL', '%s size %s' % (name, a.get('size'))))
            continue
        got = sha256(assets / name)
        ok = d[7:].lower() == got
        out.append(('PASS' if ok else 'FAIL', '%s GitHub digest %s local' % (name, '==' if ok else '!=')))
    for name in sorted(local - set(gh)):
        out.append(('FAIL', 'downloaded file not on the GitHub release: %s' % name))


def check_candidate(candidate, assets, actual, out):
    cand = Path(candidate)
    if not cand.is_dir():
        out.append(('FAIL', 'candidate folder not found: %s' % cand))
        return
    candidate_out = []
    check_sums(cand, candidate_out)
    if not (cand / LOCAL_EVIDENCE).is_file():
        candidate_out.append(('FAIL', 'missing candidate %s' % LOCAL_EVIDENCE))
    out.extend((status, 'candidate: ' + msg) for status, msg in candidate_out)
    try:
        released = read_sums(assets / SUMS)
        expected = read_sums(cand / SUMS)
        out.append(('PASS' if released == expected else 'FAIL', 'candidate checksum manifest matches release'))
    except (OSError, UnicodeError, ValueError) as e:
        out.append(('FAIL', 'candidate checksum comparison: %s' % e))
    names = sorted(n for n in actual if n.endswith('.zip'))
    cand_zips = {p.name for p in cand.glob('*.zip')}
    for name in names:
        if name not in cand_zips:
            out.append(('FAIL', 'no candidate archive named %s' % name))
            continue
        same = sha256(cand / name) == actual[name]
        out.append(('PASS' if same else 'FAIL', '%s %s local candidate' % (name, 'byte-identical to' if same else 'DIFFERS from')))
    for name in sorted(cand_zips - set(names)):
        out.append(('FAIL', 'candidate archive missing from release: %s' % name))


def main(argv=None):
    safe_stdout()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--assets')
    ap.add_argument('--version', dest='release_version')
    ap.add_argument('--release-json')
    ap.add_argument('--expect-channel', choices=['stable', 'preview'],
                    help='exact-tag asset verification channel (requires --version and --release-json)')
    ap.add_argument('--release-list-json', help='read-only release-list snapshot mode; no asset verification')
    ap.add_argument('--channel', choices=['stable', 'preview'], help='snapshot channel; never falls back')
    ap.add_argument('--tag', help='exact snapshot tag, including v prefix; never falls back')
    ap.add_argument('--tag-prefix', help='component prefix such as software-v in snapshot mode')
    ap.add_argument('--list-complete', action='store_true', help='all pages captured; not proof of live freshness/access')
    ap.add_argument('--expected-tag', help='exact release tag for asset verification, e.g. software-v1.3.3')
    ap.add_argument('--candidate')
    ap.add_argument('--bundle-zip', help='exact wrapper ZIP filename in --assets')
    ap.add_argument('--bundle-lock', type=Path, help='reviewed external bundle lock JSON')
    ap.add_argument('--component-assets', action='append', default=[], metavar='NAME=DIR',
                    help='independently downloaded component assets with SHA256SUMS.txt; repeat per component')
    ap.add_argument('--plugin-contracts', help='JSON layout and skill identities keyed by ZIP filename')
    ap.add_argument('--allow-missing-github-digest', action='store_true',
                    help='explicitly accept size-only GitHub checks; local checksums still required')
    release_state = ap.add_mutually_exclusive_group()
    release_state.add_argument('--expect-published', action='store_true', help='require explicit published state')
    release_state.add_argument('--expect-draft', action='store_true', help='require explicit draft state')
    ap.add_argument('--expect-immutable', action='store_true', help='FAIL if the release is not immutable')
    ap.add_argument('--notes', help='release notes file the body must equal (needs --release-json)')
    ap.add_argument('--expected-author', default=WORKFLOW_AUTHOR,
                    help='login that must have created the release (default %s)' % WORKFLOW_AUTHOR)
    if argv is None:
        argv = sys.argv[1:]
    if argv == ['--version']:
        print('verify_release ' + __version__)
        return 0
    args = ap.parse_args(argv)
    bundle = args.bundle_zip or args.bundle_lock or args.component_assets
    if args.release_list_json:
        if (bundle or not args.channel or args.assets or args.release_json or args.release_version or
                args.expect_channel or args.expected_tag or args.candidate or args.plugin_contracts or args.notes or args.expect_published or
                args.expect_draft or args.expect_immutable or args.allow_missing_github_digest or
                args.expected_author != WORKFLOW_AUTHOR):
            print('snapshot mode needs --channel and cannot be mixed with asset verification')
            return 2
        try:
            data = json.loads(read_json_text(args.release_list_json))
            result = release_status(data, args.channel, args.list_complete, args.tag, args.tag_prefix)
        except (OSError, UnicodeError, ValueError) as exc:
            result = {'status': 'INCOMPLETE', 'reason': str(exc)}
        print(json.dumps(result, indent=2))
        return 0 if result['status'] == 'FOUND' else (2 if result['status'] == 'INCOMPLETE' else 1)
    if args.channel or args.tag or args.tag_prefix or args.list_complete:
        print('snapshot options need --release-list-json')
        return 2
    if args.expect_channel and (not args.release_json or not args.release_version):
        print('--expect-channel needs --release-json and --version for exact-tag verification')
        return 2
    if args.expected_tag and (not args.release_json or not args.release_version or
                              not re.fullmatch(r'(?:[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*-)?v' +
                                               re.escape(args.release_version), args.expected_tag)):
        print('--expected-tag needs --release-json and --version matching the vVERSION suffix')
        return 2
    if not args.assets:
        print('need --assets DIR')
        return 2
    component_dirs = {}
    if bundle:
        if not (args.bundle_zip and args.bundle_lock and args.component_assets and
                args.release_version and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*\.zip', args.bundle_zip)):
            print('bundle verification needs --version, --bundle-zip, --bundle-lock and --component-assets NAME=DIR')
            return 2
        for spec in args.component_assets:
            name, separator, directory = spec.partition('=')
            if not separator or not name or not directory or name in component_dirs:
                print('expected a unique NAME=DIR for each component')
                return 2
            component_dirs[name] = Path(directory)
    assets = Path(args.assets)
    if not assets.is_dir():
        print('assets folder not found: %s' % assets)
        return 2
    out = []
    data = None
    if args.release_json:
        data = load_release(args.release_json, out)
        if data is not None:
            count_downloads(assets, data, out)
    if args.notes and not args.release_json:
        print('--notes needs --release-json')
        return 2
    if (args.expect_published or args.expect_draft or args.expect_immutable or args.allow_missing_github_digest) and not args.release_json:
        print('release state/digest options need --release-json')
        return 2
    actual = check_sums(assets, out)
    check_zips(assets, actual, args.release_version, out, args.bundle_zip)
    ran = ['checksums', 'zip integrity']
    if bundle:
        if args.bundle_zip not in actual:
            out.append(('FAIL', 'bundle wrapper ZIP is missing from the verified asset inventory'))
        else:
            check_bundle_lock(assets / args.bundle_zip, args.bundle_lock, args.release_version, component_dirs, out)
            ran.append('bundle lock and component assets')
    if args.plugin_contracts:
        check_plugin_contracts(Path(args.plugin_contracts), assets, actual, out)
        ran.append('plugin layout and child identities')
    if data is not None:
        check_release_json(data, assets, args.release_version, out,
                           args.expect_published, args.expect_immutable, args.allow_missing_github_digest,
                           args.expect_channel, args.expected_tag, args.expect_draft)
        check_identity(data, args.release_version, args.expected_author, out)
        ran.append('GitHub metadata')
        ran.append('author/title')
        if args.notes:
            check_body(data, args.notes, out)
            ran.append('notes body')
    if args.candidate:
        check_candidate(args.candidate, assets, actual, out)
        ran.append('local candidate')
    failed = sum(1 for s, _ in out if s == 'FAIL')
    for s, m in out:
        print('%-4s %s' % (s, m))
    print('CHECKS RUN: ' + ', '.join(ran))
    print('RESULT %s  (%d failed)' % ('FAIL' if failed else 'PASS', failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
