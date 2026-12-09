#!/usr/bin/env python3
"""Read-only post-install check: find every SKILL.md under host skill folders
and report skill names that appear more than once.

Hosts such as Codex search every subfolder of their skills folder for
SKILL.md, so a backup kept inside that folder loads as a second skill with
the same name and can shadow the new install (observed 2026-10-09).

Usage:
  python check_skill_duplicates.py ROOT [ROOT ...]
         [--name SKILL] [--expect-version X.Y.Z] [--json]

Without --name: exit 1 when any skill name appears in more than one SKILL.md.
With --name: exit 1 unless exactly one SKILL.md carries that name and, when
--expect-version is given, it reports that version.
Exit 2 on usage errors or incomplete coverage, unless inspected files prove a failure.

Matches files named SKILL.md case-insensitively (Windows file systems are
case-insensitive); a renamed backup such as SKILL.backup-not-loaded.md is not
matched. Does not follow directory symlinks or junctions.
Standard library only; no network; never writes anything.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import sys

__version__ = '1.11.0'
BACKUP_HINT = re.compile(r'backup|\.bak|\.old|pre-v\d|\.orig', re.I)
DESC_VERSION = re.compile(r'^v?(\d+\.\d+\.\d+)(?![\w.-])')
HOST_PRESETS = {
    'antigravity': (
        '.gemini/config/skills',
        '.gemini/config/plugins',
        '.gemini/antigravity/skills',
        '.agents/skills',
    ),
    'codex': (
        '.codex/skills',
    ),
    'claude': (
        '.claude/skills',
    ),
}


def _win_long_name(raw):
    if os.name != 'nt':
        return raw
    try:
        k32 = ctypes.windll.kernel32
        size = k32.GetLongPathNameW(raw, None, 0)
        if size:
            buf = ctypes.create_unicode_buffer(size)
            if k32.GetLongPathNameW(raw, buf, size):
                return buf.value
    except (AttributeError, OSError):
        pass
    return raw


def expand_short_path(path):
    """Expand Windows 8.3 short path segments without resolving symlinks or mapped drives."""
    raw = os.path.abspath(str(path))
    if os.name != 'nt':
        return Path(raw)
    expanded = _win_long_name(raw)
    if expanded != raw:
        return Path(expanded)
    cur = Path(raw)
    tail = []
    while True:
        try:
            if cur.exists() or cur.is_symlink():
                break
        except OSError:
            break
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name)
        cur = parent
    base = Path(_win_long_name(str(cur)))
    for part in reversed(tail):
        base = base / part
    return base


def resolve_physical_path(path):
    """Resolve symlinks and expand Windows 8.3 short path segments to the physical path."""
    exp = expand_short_path(path)
    try:
        return Path(_win_long_name(str(exp.resolve())))
    except OSError:
        return exp


normalize_long_path = expand_short_path


def parse_entrypoint_metadata(text):
    """Return dict with name, version (metadata/top-level), description, and description_version."""
    if text.startswith('\ufeff'):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {'name': None, 'version': None, 'description': None, 'description_version': None}
    name = version = description = None
    in_metadata = False
    in_desc_block = False
    desc_lines = []
    for line in lines[1:]:
        if line.strip() == '---':
            break
        if in_desc_block:
            if line and not line[0].isspace():
                in_desc_block = False
            else:
                if line.strip():
                    desc_lines.append(line.strip())
                continue
        m = re.match(r'^name:\s*(.*?)\s*$', line)
        if m:
            name = m.group(1).strip('\'"')
            in_metadata = False
            continue
        m = re.match(r'^description:\s*(.*?)\s*$', line)
        if m:
            in_metadata = False
            val = m.group(1).strip()
            if val in ('>', '>-', '|', '|-', '>+', '|+'):
                in_desc_block = True
            else:
                description = val.strip('\'"')
            continue
        if re.match(r'^metadata:\s*$', line):
            in_metadata = True
            continue
        if line and not line[0].isspace():
            in_metadata = False
        m = re.match(r'^(\s*)version:\s*(.*?)\s*$', line)
        if m and (in_metadata or not m.group(1)) and version is None:
            version = m.group(2).strip('\'"')
    if description is None and desc_lines:
        description = ' '.join(desc_lines)
    desc_version = None
    if isinstance(description, str) and description.strip():
        dm = DESC_VERSION.match(description.strip())
        if dm:
            desc_version = dm.group(1)
    return {'name': name, 'version': version, 'description': description,
            'description_version': desc_version}


def parse_frontmatter(text):
    """Return (name, version) from YAML frontmatter; None for missing fields."""
    info = parse_entrypoint_metadata(text)
    return info['name'], info['version']


def check_entry_version(entry, expect_version, declared_description_version=False):
    """Validate version fields on an entrypoint according to declared policy."""
    issues = []
    path = entry['path']
    meta_v = entry.get('version')
    desc_v = entry.get('description_version')
    if not declared_description_version:
        if expect_version and meta_v != expect_version:
            issues.append('%s reports version %s, expected %s' % (path, meta_v, expect_version))
        return issues
    if desc_v is None:
        issues.append('%s: missing declared description version in field description' % path)
    elif expect_version and desc_v != expect_version:
        issues.append('%s: field description reports version %s, expected %s' % (path, desc_v, expect_version))
    if meta_v is not None:
        if expect_version and meta_v != expect_version:
            issues.append('%s: field metadata.version reports version %s, expected %s' % (path, meta_v, expect_version))
        if desc_v is not None and meta_v != desc_v:
            issues.append('%s: conflicting versions between description (%s) and metadata.version (%s)'
                          % (path, desc_v, meta_v))
    return issues


def is_subpath(child, parent):
    try:
        Path(os.path.normcase(str(child))).relative_to(Path(os.path.normcase(str(parent))))
        return True
    except ValueError:
        return False


def detect_nested_roots(roots):
    """Return warnings for duplicate or nested roots after long-path normalization."""
    warnings = []
    normed = [(r, normalize_long_path(r)) for r in roots]
    for i, (raw_a, norm_a) in enumerate(normed):
        for j, (raw_b, norm_b) in enumerate(normed):
            if i == j:
                continue
            if os.path.normcase(str(norm_a)) == os.path.normcase(str(norm_b)):
                if i < j:
                    warnings.append('duplicate root after normalization: %s and %s -> %s'
                                    % (raw_a, raw_b, norm_a))
            elif is_subpath(norm_b, norm_a):
                warnings.append('nested root: %s is inside %s (physical files are deduplicated)'
                                % (raw_b, raw_a))
    return warnings


def is_linked_dir(path):
    return (path.is_symlink() or getattr(path, 'is_junction', lambda: False)() or
            bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400))


def find_skill_files(root, onerror=None):
    found = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=onerror):
        keep = []
        for child in sorted(dirnames):
            path = Path(dirpath) / child
            try:
                if not is_linked_dir(path):
                    keep.append(child)
            except OSError as exc:
                if onerror:
                    onerror(exc)
                else:
                    raise
        dirnames[:] = keep
        for f in sorted(filenames):
            if f.lower() == 'skill.md':
                found.append(Path(dirpath) / f)
    return found


def scan(roots, errors=None):
    errors = [] if errors is None else errors
    entries = []
    seen_keys = set()
    for root in roots:
        norm_root = expand_short_path(root)
        for p in find_skill_files(norm_root, lambda error: errors.append(str(error))):
            exp = expand_short_path(p)
            lexical_key = os.path.normcase(str(exp))
            if lexical_key in seen_keys:
                continue
            seen_keys.add(lexical_key)
            linked_file = False
            try:
                linked_file = p.is_symlink() or bool(getattr(p.lstat(), 'st_file_attributes', 0) & 0x400)
            except OSError:
                pass
            try:
                text = exp.read_text(encoding='utf-8', errors='replace')
            except OSError as e:
                entries.append({'path': str(exp), 'name': None, 'version': None,
                                'description_version': None, 'error': str(e)})
                continue
            info = parse_entrypoint_metadata(text)
            try:
                rel = os.path.relpath(str(exp), str(norm_root))
            except ValueError:
                rel = str(exp)
            entry = {'path': str(exp), 'name': info['name'], 'version': info['version'],
                     'description_version': info['description_version'],
                     'backup_like_path': bool(BACKUP_HINT.search(rel))}
            if linked_file:
                entry['linked_file'] = True
                entry['physical_path'] = str(resolve_physical_path(p))
            entries.append(entry)
    return entries



def channel_inventory(manifest, name, expect_version, loaded_path=None,
                      declared_description_version=False):
    """Read caller-observed channel roles. Never infer inactivity from a path."""
    channels = manifest.get('channels') if isinstance(manifest, dict) else None
    if not isinstance(channels, list) or not channels:
        raise ValueError('manifest needs a nonempty channels list')
    entries, errors, ignored, seen_channels = [], [], [], set()
    for channel in channels:
        if not isinstance(channel, dict):
            raise ValueError('each channel must be an object')
        label, role, roots = channel.get('name'), channel.get('role'), channel.get('roots')
        if not isinstance(label, str) or not label or label in seen_channels:
            raise ValueError('channel names must be nonempty and unique')
        seen_channels.add(label)
        if role not in ('active', 'history', 'disabled'):
            raise ValueError('channel role must be active, history or disabled')
        if not isinstance(roots, list) or not roots or any(not isinstance(r, str) or not Path(r).is_absolute() for r in roots):
            raise ValueError('channel roots must be nonempty absolute paths')
        if role != 'active':
            if not isinstance(channel.get('evidence'), str) or not channel['evidence'].strip():
                raise ValueError('history/disabled role needs observed evidence')
            ignored.append(channel)
            continue
        for root in roots:
            path = Path(root)
            try:
                root_ok = path.is_dir()
            except OSError as exc:
                errors.append('%s: root unavailable: %s (%s)' % (label, root, exc))
                continue
            if not root_ok:
                errors.append('%s: root unavailable: %s' % (label, root))
                continue
            # Explicit roots may be aliases. Nested links are coverage gaps unless
            # their targets are supplied as additional explicit roots.
            linked_targets = []
            explicit = {os.path.normcase(str(resolve_physical_path(r))) for r in roots}
            for directory, dirs, files in os.walk(path, followlinks=False, onerror=lambda e: errors.append(str(e))):
                keep = []
                for child in sorted(dirs):
                    p = Path(directory) / child
                    try:
                        linked = is_linked_dir(p)
                    except OSError as exc:
                        errors.append(str(exc))
                        continue
                    if linked:
                        linked_targets.append(p)
                    else:
                        keep.append(child)
                dirs[:] = keep
                for filename in sorted(files):
                    if filename.lower() != 'skill.md':
                        continue
                    p = Path(directory) / filename
                    try:
                        payload = p.read_bytes()
                        info = parse_entrypoint_metadata(payload.decode('utf-8-sig'))
                        skill, version = info['name'], info['version']
                        if not skill:
                            raise ValueError('missing skill name')
                        entries.append({'channel': label, 'path': str(expand_short_path(p)),
                                        'physical_path': str(resolve_physical_path(p)), 'name': skill,
                                        'version': version,
                                        'description_version': info['description_version'],
                                        'sha256': hashlib.sha256(payload).hexdigest()})
                    except (OSError, UnicodeError, ValueError) as e:
                        errors.append('%s: %s' % (p, e))
            for p in linked_targets:
                if os.path.normcase(str(resolve_physical_path(p))) not in explicit:
                    errors.append('nested linked root not inventoried explicitly: %s' % p)
    groups = {}
    for entry in entries:
        if entry['name'] != name:
            continue
        # samefile covers hard links as well as symlink aliases; equal content
        # alone never collapses two separately installed files.
        key = next((k for k, v in groups.items() if os.path.samefile(entry['path'], v[0]['path'])), None)
        groups.setdefault(key if key is not None else entry['physical_path'], []).append(entry)
    failures = []
    if len(groups) > 1 or (not groups and not errors):
        failures.append('expected one active physical %s entrypoint; found %d' % (name, len(groups)))
    if expect_version or declared_description_version:
        for group in groups.values():
            for entry in group:
                for issue in check_entry_version(entry, expect_version, declared_description_version):
                    if issue not in failures:
                        failures.append(issue)
    if loaded_path:
        try:
            Path(loaded_path).stat()
            if not errors and not any(os.path.samefile(loaded_path, v[0]['path']) for v in groups.values()):
                failures.append('reported loaded path is not an inventoried active entrypoint')
        except OSError as e:
            errors.append('reported loaded path unavailable: %s' % e)
    result = 'FAIL' if failures else ('INCOMPLETE' if errors else 'PASS')
    return {'tool': 'check_skill_duplicates', 'tool_version': __version__, 'result': result,
            'skill': name, 'entries': entries, 'active_physical_copies': len(groups),
            'aliases': list(groups.values()), 'ignored_channels': ignored, 'errors': errors,
            'failures': failures, 'reported_loaded_path': loaded_path,
            'host_load': 'not verified by this offline inventory; preserve the in-host reply separately'}



def copilot_version(value):
    """Compare stable component versions only."""
    if isinstance(value, str) and re.fullmatch(r'v?(0|[1-9][0-9]{0,8})(\.(0|[1-9][0-9]{0,8})){2}', value):
        return tuple(int(part) for part in value.lstrip('v').split('.'))
    return None


def copilot_candidates(manifest):
    """Classify a caller-verified Copilot Chat inventory without changing it."""
    entries = manifest.get('entries') if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries):
        raise ValueError('inventory needs an entries array of objects')

    def identity(row):
        values = tuple(row.get(field) for field in ('account', 'catalog_id'))
        return values if all(isinstance(value, str) and value and value == value.strip()
                             for value in values) else None

    chat_entries = [row for row in entries if row.get('channel') == 'copilot-chat']
    observations = {}
    for row in chat_entries:
        key = identity(row)
        if key is not None:
            observations[key] = observations.get(key, 0) + 1

    report = []
    newest = {}
    for row in entries:
        key = identity(row)
        skill_id = row.get('skill_id')
        version = copilot_version(row.get('component_version'))
        kind = row.get('kind')
        status = 'unverified'
        if row.get('channel') != 'copilot-chat':
            status = 'out-of-scope'
        elif (key and observations[key] == 1 and isinstance(skill_id, str) and
              skill_id and skill_id == skill_id.strip() and version is not None and
              kind in ('personal', 'bundle')):
            status = 'keep'
            if kind == 'personal':
                group = (key[0], skill_id)
                newest[group] = max(newest.get(group, version), version)
        report.append(dict(row, status=status))

    for row in report:
        if row['status'] != 'keep':
            continue
        version = copilot_version(row['component_version'])
        newer = newest.get((row['account'], row['skill_id']))
        if newer is not None and version < newer:
            # A bundle may contain other skills. Its age is evidence for
            # review, never a recommendation to remove the whole package.
            row['status'] = 'older-personal' if row['kind'] == 'personal' else 'older-bundle-review'
    return {'entries': report, 'removal_candidates': [
        row for row in report if row['status'] == 'older-personal']}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('roots', nargs='*', type=Path, help='host skill folders to search (all subfolders)')
    ap.add_argument('--host', choices=sorted(HOST_PRESETS),
                    help='scan active loose-skill/plugin roots for a known host (use --channel-manifest for versioned caches)')
    ap.add_argument('--profile', type=Path, default=Path.home(),
                    help='user profile directory for --host presets (default: home directory)')
    ap.add_argument('--name', help='the installed skill; exactly one SKILL.md may carry it')
    ap.add_argument('--expect-version', help='version the single --name copy must report')
    ap.add_argument('--declared-description-version', action='store_true',
                    help='require and reconcile a leading semantic version stamp in SKILL.md description')
    ap.add_argument('--channel-manifest', type=Path, help='JSON channel inventory; replaces positional roots')
    ap.add_argument('--copilot-inventory', type=Path, help='classify a verified Copilot Chat JSON inventory')
    ap.add_argument('--loaded-path', help='path reported by the host; inventory comparison only')
    ap.add_argument('--json', action='store_true', help='machine-readable output')
    ap.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    a = ap.parse_args(argv)
    if a.copilot_inventory:
        if (a.roots or a.host or a.name or a.expect_version or a.channel_manifest
                or a.loaded_path or a.declared_description_version):
            ap.error('--copilot-inventory cannot be combined with local inventory arguments')
        try:
            report = copilot_candidates(json.loads(a.copilot_inventory.read_text(encoding='utf-8')))
        except (OSError, ValueError) as e:
            print('ERROR: invalid or unreadable Copilot inventory: %s' % e, file=sys.stderr)
            return 2
        print(json.dumps(report, indent=2))
        return 0
    if a.channel_manifest:
        if a.roots or a.host or not a.name:
            ap.error('--channel-manifest requires --name and no positional roots or --host')
        try:
            manifest = json.loads(a.channel_manifest.read_text(encoding='utf-8'))
            result = channel_inventory(manifest, a.name, a.expect_version, a.loaded_path,
                                       declared_description_version=a.declared_description_version)
        except (OSError, ValueError, TypeError) as e:
            print('ERROR: invalid or unreadable channel inventory: %s' % e, file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2) if a.json else
              '\n'.join([result['result']] + result['errors'] + result['failures'] +
                        ['active physical copies: %d; host load not verified' % result['active_physical_copies']]))
        return 2 if result['result'] == 'INCOMPLETE' else (1 if result['result'] == 'FAIL' else 0)
    if a.loaded_path:
        ap.error('--loaded-path requires --channel-manifest')
    if a.host and a.roots:
        ap.error('--host cannot be combined with positional roots')
    if not a.roots and not a.host:
        ap.error('give at least one skills folder or --host')
    if a.expect_version and not a.name:
        ap.error('--expect-version needs --name')
    if a.declared_description_version and not a.name:
        ap.error('--declared-description-version needs --name')
    absent_preset_roots = []
    missing = []
    available = []
    root_errors = []
    if a.host:
        profile = expand_short_path(a.profile)
        preset_paths = [profile / rel for rel in HOST_PRESETS[a.host]]
        for r in preset_paths:
            try:
                if r.is_dir():
                    available.append(r)
                else:
                    absent_preset_roots.append(str(r))
            except OSError as exc:
                root_errors.append('root unavailable: %s (%s)' % (r, exc))
        if not available and not root_errors:
            missing = list(absent_preset_roots)
        roots_for_report = preset_paths
    else:
        roots_for_report = list(a.roots)
        for r in a.roots:
            try:
                if r.is_dir():
                    available.append(r)
                else:
                    missing.append(str(r))
            except OSError as exc:
                missing.append(str(r))
                root_errors.append('root unavailable: %s (%s)' % (r, exc))
    warnings = detect_nested_roots(available)
    errors = list(root_errors)
    for root in missing:
        prefix = 'root unavailable: %s' % root
        if not any(e == prefix or e.startswith(prefix + ' (') for e in errors):
            errors.append(prefix)
    entries = scan(available, errors)
    for entry in entries:
        if entry.get('linked_file'):
            warnings.append('linked SKILL.md file: %s -> %s' % (entry['path'], entry.get('physical_path', '')))
    errors.extend('%s: %s' % (entry['path'], entry['error'])
                  for entry in entries if 'error' in entry)
    by_name = {}
    for e in entries:
        by_name.setdefault(e['name'], []).append(e)
    duplicates = {n: v for n, v in by_name.items() if n and len(v) > 1}

    failures = []
    if a.name:
        copies = by_name.get(a.name, [])
        if len(copies) == 0 and not errors:
            failures.append('no SKILL.md carries name: %s' % a.name)
        elif len(copies) > 1:
            failures.append('%d SKILL.md files carry name: %s (failed install; one must remain)'
                            % (len(copies), a.name))
        if len(copies) == 1 and (a.expect_version or a.declared_description_version):
            failures.extend(check_entry_version(copies[0], a.expect_version,
                                                a.declared_description_version))
    else:
        for n, v in sorted(duplicates.items()):
            failures.append('duplicate name %s in %d SKILL.md files' % (n, len(v)))
    unnamed = [e['path'] for e in entries if not e['name']]

    result = {'tool': 'check_skill_duplicates', 'tool_version': __version__,
              'host': a.host,
              'roots': [str(r) for r in roots_for_report], 'skill_files': len(entries),
              'entries': entries, 'duplicates': duplicates,
              'unnamed': unnamed, 'warnings': warnings, 'failures': failures,
              'missing_roots': missing, 'absent_preset_roots': absent_preset_roots,
              'scanned_roots': [str(normalize_long_path(r)) for r in available], 'errors': errors,
              'result': 'FAIL' if failures else ('INCOMPLETE' if errors else 'PASS')}
    if a.json:
        print(json.dumps(result, indent=2))
    else:
        print('Searched %s: %d SKILL.md file(s)' % (', '.join(result['scanned_roots']) or '(none)', len(entries)))
        for e in entries:
            flag = '  [backup-like path]' if e.get('backup_like_path') else ''
            print('  %s | version %s | %s%s' % (e['name'], e['version'], e['path'], flag))
        for n, v in sorted(duplicates.items()):
            print('DUPLICATE %s:' % n)
            for e in v:
                print('  - %s (version %s)' % (e['path'], e['version']))
        for w in warnings:
            print('WARN ' + w)
        for p in unnamed:
            print('WARN no name: line: %s' % p)
        for error in errors:
            print('INCOMPLETE ' + error)
        for f in failures:
            print('FAIL ' + f)
        print(result['result'])
    return 1 if failures else (2 if errors else 0)


if __name__ == '__main__':
    sys.exit(main())
