#!/usr/bin/env python3
"""Deterministic multi-skill package builder for Web Builder (MIT public starter edition)."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import zipfile

__version__ = "1.0.0"
STAMP = (2026, 1, 1, 0, 0, 0)
REPO = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".txt"}


def check(cond, *detail):
    if not cond:
        raise SystemExit("package check failed: %r" % (detail or ("",),))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def repo_path(rel):
    check(isinstance(rel, str) and rel and "\\" not in rel and ":" not in rel and not rel.startswith("/"), rel)
    parts = PurePosixPath(rel).parts
    check(not any(p in ("", ".", "..") for p in parts), rel)
    cur = REPO / Path(*parts)
    cur.resolve().relative_to(REPO.resolve())
    return cur


def read_normalized(rel):
    p = repo_path(rel)
    raw = p.read_bytes()
    if p.suffix.lower() in TEXT_SUFFIXES:
        raw = raw.replace(b"\r\n", b"\n")
    return raw


def read_skill_version(skill_id):
    text = read_normalized("skills/%s/SKILL.md" % skill_id).decode("utf-8")
    check(text.startswith("---\n"), "missing frontmatter", skill_id)
    fm = text.split("\n---\n", 1)[0]
    m_name = re.findall(r"^name:[ \t]*(\S+)[ \t]*$", fm, re.M)
    check(m_name == [skill_id], "name mismatch", skill_id, m_name)
    m_ver = re.findall(r'^  version: "(\d+\.\d+\.\d+)"[ \t]*$', fm, re.M)
    check(len(m_ver) == 1, "version missing", skill_id)
    m_desc = re.search(r'^description:[ \t]*"v(\d+\.\d+\.\d+) ', fm, re.M)
    check(m_desc and m_desc.group(1) == m_ver[0], "description version mismatch", skill_id)
    return m_ver[0]


def collect_skill_members(skill_id):
    sdir = repo_path("skills/%s" % skill_id)
    out = {}
    for p in sorted(sdir.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix in {".pyc", ".pyo"}:
            continue
        rel = p.relative_to(REPO).as_posix()
        sub = p.relative_to(sdir).as_posix()
        out[sub] = read_normalized(rel)
    check("SKILL.md" in out, "missing SKILL.md", skill_id)
    return out


def write_deterministic_zip(out_path, members):
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(members):
            check(not arcname.startswith("/") and ".." not in arcname.split("/"), arcname)
            zi = zipfile.ZipInfo(arcname, date_time=STAMP)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3
            zi.external_attr = (0o100644 << 16)
            zf.writestr(zi, members[arcname])
    with zipfile.ZipFile(out_path, "r") as zf:
        check(zf.testzip() is None, "corrupt zip", str(out_path))
        check(zf.namelist() == sorted(members), "member list mismatch", str(out_path))


def load_spec():
    cfg = json.loads(read_normalized("packaging/packages.json").decode("utf-8"))
    plugin = cfg["plugin"]
    skills = list(cfg["skills"])
    versions = {s: read_skill_version(s) for s in skills}
    ver_set = set(versions.values())
    check(len(ver_set) == 1, "skill versions disagree", versions)
    version = next(iter(ver_set))
    packages = sorted(
        ["%s-%s-%s.zip" % (plugin, version, b) for b in cfg["bundles"]]
        + ["%s-%s-UNIVERSAL-skill.zip" % (s, version) for s in skills]
    )
    return {
        "plugin": plugin,
        "skill": cfg["skill"],
        "skills": skills,
        "version": version,
        "packages": packages,
    }


def assemble_bundle_Maps(spec):
    ver = spec["version"]
    plugin = spec["plugin"]
    skills = spec["skills"]
    skill_trees = {s: collect_skill_members(s) for s in skills}
    common_root = {
        "README.md": read_normalized("README.md"),
        "CHANGELOG.md": read_normalized("CHANGELOG.md"),
        "LICENSE": read_normalized("LICENSE"),
    }

    m_claude = dict(common_root)
    m_claude["INSTALL.md"] = read_normalized("packaging/INSTALL-claude-code.md")
    m_claude[".claude-plugin/plugin.json"] = read_normalized(".claude-plugin/plugin.json")
    m_claude[".claude-plugin/marketplace.json"] = read_normalized(".claude-plugin/marketplace.json")
    for s, tree in skill_trees.items():
        for sub, data in tree.items():
            m_claude["skills/%s/%s" % (s, sub)] = data

    m_codex = {}
    for k, v in common_root.items():
        m_codex["%s/%s" % (plugin, k)] = v
    m_codex["%s/INSTALL.md" % plugin] = read_normalized("packaging/INSTALL-codex-chatgpt.md")
    m_codex["%s/.codex-plugin/plugin.json" % plugin] = read_normalized(".codex-plugin/plugin.json")
    for s, tree in skill_trees.items():
        for sub, data in tree.items():
            m_codex["%s/skills/%s/%s" % (plugin, s, sub)] = data

    m_agy = dict(common_root)
    m_agy["INSTALL.md"] = read_normalized("packaging/INSTALL-antigravity.md")
    m_agy["plugin.json"] = read_normalized("plugin.json")
    m_agy[".claude-plugin/plugin.json"] = read_normalized(".claude-plugin/plugin.json")
    for s, tree in skill_trees.items():
        for sub, data in tree.items():
            m_agy["skills/%s/%s" % (s, sub)] = data

    return skill_trees, common_root, {
        "%s-%s-claude-code-plugin.zip" % (plugin, ver): (".claude-plugin/plugin.json", "", m_claude),
        "%s-%s-codex-chatgpt-plugin.zip" % (plugin, ver): ("%s/.codex-plugin/plugin.json" % plugin, "%s/" % plugin, m_codex),
        "%s-%s-antigravity-plugin.zip" % (plugin, ver): ("plugin.json", "", m_agy),
    }


def build_contracts_manifest(spec):
    ver = spec["version"]
    skills = spec["skills"]
    _, _, bundles = assemble_bundle_Maps(spec)
    contracts = {}
    for zname, (manifest_rel, root_prefix, members) in bundles.items():
        contracts[zname] = {
            "manifest": manifest_rel,
            "files": sorted(members.keys()),
            "skills": {
                "%sskills/%s/SKILL.md" % (root_prefix, s): {"name": s, "version": ver}
                for s in skills
            },
        }
    return contracts


def build_all(out_dir, status):
    spec = load_spec()
    ver = spec["version"]
    plugin = spec["plugin"]
    out_dir.mkdir(parents=True, exist_ok=True)

    skill_trees, common_root, bundles = assemble_bundle_Maps(spec)
    for zname, (_manifest_rel, _prefix, members) in bundles.items():
        write_deterministic_zip(out_dir / zname, members)

    u_install = read_normalized("packaging/INSTALL-universal.md")
    lic = common_root["LICENSE"]
    for s, tree in skill_trees.items():
        ms = {
            "%s/INSTALL.md" % s: u_install,
            "%s/LICENSE" % s: lic,
        }
        for sub, data in tree.items():
            ms["%s/%s" % (s, sub)] = data
        write_deterministic_zip(out_dir / ("%s-%s-UNIVERSAL-skill.zip" % (s, ver)), ms)

    sums_lines = []
    built = {}
    for zname in spec["packages"]:
        zp = out_dir / zname
        raw = zp.read_bytes()
        sha = digest(raw)
        sums_lines.append("%s  %s\n" % (sha, zname))
        built[zname] = {"sha256": sha, "bytes": len(raw)}
    (out_dir / "SHA256SUMS.txt").write_bytes("".join(sums_lines).encode("utf-8"))
    evidence = {"plugin": plugin, "version": ver, "status": status, "packages": built}
    (out_dir / "BUILD_EVIDENCE.json").write_bytes((json.dumps(evidence, indent=2) + "\n").encode("utf-8"))
    return spec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out_dir", nargs="?", type=Path)
    ap.add_argument("--version", action="version", version="build_packages.py %s" % __version__)
    ap.add_argument("--describe", action="store_true")
    ap.add_argument("--write-contracts", type=Path, default=None)
    ap.add_argument("--status", default="local build")
    args = ap.parse_args(argv)

    spec = load_spec()
    if args.write_contracts:
        c = build_contracts_manifest(spec)
        args.write_contracts.write_bytes((json.dumps(c, indent=2) + "\n").encode("utf-8"))
    if args.describe:
        print(json.dumps(spec, indent=2))
        return 0
    if not args.out_dir:
        ap.error("out_dir required unless --describe is set")
    build_all(args.out_dir, args.status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
