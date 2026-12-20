#!/usr/bin/env python3
"""Safe, atomic Quiet roadmap + visual acceptance-doc manager (lzj-code-note).

Follows Quiet's official _meta.readme specification:
- Uses `quiet` CLI for documents, image import into .assets/, schema & views.
- Uses atomic SQLite transactions (with pre-flight checks, timestamped backups,
  PRAGMA integrity_check, and `quiet table` readback) ONLY for the two things
  `quiet` CLI marks read-only: binding native `note` cells (`验收文档`) and
  setting exact semantic option colors/order in `_fields.options`.
- NEVER auto-checks `我已验收` on the user's behalf.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.parse

DEFAULT_DB_REL = "doc/03-开发/fullfold/Fullfold 开发排产.sqlite"
DEFAULT_DOCS_DIR = "doc/03-开发/fullfold/验收文档"
DEFAULT_TABLE = "开发排产"
DEFAULT_AGENT = "agent:lzj-code-note"


def resolve_db_path(db_rel: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    env_path = os.environ.get("QUIET_ROADMAP_DB_PATH", "").strip()
    if env_path:
        return env_path
    parts = db_rel.replace("\\", "/").strip("/").split("/")
    top_name = parts[0]
    rel_rest = parts[1:]
    _, out, _ = run_quiet(["ls"])
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith(top_name + "/"):
            continue
        # Format: "doc/  (480 documents)  C:\Users\...\Documents\doc"
        chunks = [c.strip() for c in line.split("  ") if c.strip()]
        if len(chunks) >= 2:
            root_dir = chunks[-1]
            return os.path.join(root_dir, *rel_rest)
    return os.path.join(os.path.expanduser("~"), "Documents", *parts)

STATUS_SPEC = [
    ("已完成（待发版）", 1),  # 绿
    ("开发中", 0),            # 蓝
    ("已计划", 2),            # 黄
    ("未规划", 6),            # 淡紫
    ("暂缓", 3),              # 橙
    ("已上线", 1),            # 绿
    ("已废弃", 7),            # 灰
]

CATEGORY_SPEC = [
    ("新功能", 0),  # 蓝
    ("UI&UX", 6),   # 紫
    ("Bug", 4),     # 红
    ("调整", 2),    # 黄
]

VALID_STATUSES = {name for name, _ in STATUS_SPEC}
VALID_CATEGORIES = {name for name, _ in CATEGORY_SPEC}


def run_quiet(args: list[str], stdin_text: str | None = None, allow_fail: bool = False) -> tuple[int, str, str]:
    res = subprocess.run(
        ["quiet"] + args,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if res.returncode != 0 and not allow_fail:
        raise RuntimeError(f"quiet {' '.join(args)} failed (exit {res.returncode}):\n{res.stderr or res.stdout}")
    return res.returncode, res.stdout, res.stderr


def sanitize_doc_title(title: str) -> str:
    bad = '<>:"/\\|?*「」()（）'
    out = title.strip()
    for ch in '<>:"/\\|?*':
        out = out.replace(ch, " ")
    out = " ".join(out.split())
    return out


def backup_db(db_path: str) -> str:
    bak_dir = os.path.join(tempfile.gettempdir(), "lzj-code-note-backups")
    os.makedirs(bak_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.basename(db_path).replace(".sqlite", "")
    bak_path = os.path.join(bak_dir, f"{base}-{ts}.sqlite")
    shutil.copy2(db_path, bak_path)
    return bak_path


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def local_now_minute() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def md_img_url(path: str) -> str:
    p = path.strip().replace("\\", "/")
    # Encode spaces and special characters cleanly while keeping drive colon (C:/)
    if len(p) >= 2 and p[1] == ":":
        return p[:2] + urllib.parse.quote(p[2:], safe="/-_.~")
    return urllib.parse.quote(p, safe="/-_.~:")


def parse_labeled_images(items: list[str]) -> list[tuple[str, str]]:
    out = []
    for raw in items:
        if "=" in raw:
            label, path = raw.split("=", 1)
            label = label.strip() or "实拍图"
            path = path.strip()
        else:
            path = raw.strip()
            label = os.path.splitext(os.path.basename(path))[0]
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Image file not found: {path}")
        out.append((label, path))
    return out


def build_doc_markdown(
    title: str,
    summary_lines: list[str],
    before_imgs: list[tuple[str, str]],
    after_imgs: list[tuple[str, str]],
    section_title: str | None = None,
) -> str:
    lines: list[str] = []
    if section_title:
        lines.append(f"\n## {section_title}\n")
    else:
        lines.append(f"# {title}\n")
        lines.append("## 简要说明\n")
    for s in summary_lines:
        s = s.strip()
        if not s:
            continue
        lines.append(s if s.startswith("-") else f"- {s}")
    if before_imgs:
        lines.append("\n### 改前\n" if section_title else "\n## 改前\n")
        for label, path in before_imgs:
            lines.append(f"![{label}]({md_img_url(path)})\n")
    if after_imgs:
        hdr = "### 改后\n" if (section_title and before_imgs) else ("## 改后\n" if before_imgs else ("### 实拍验收图\n" if section_title else "## 实拍验收图\n"))
        lines.append(f"\n{hdr}")
        for label, path in after_imgs:
            lines.append(f"![{label}]({md_img_url(path)})\n")
    return "\n".join(lines).strip() + "\n"


def enforce_select_specs(conn: sqlite3.Connection, table_name: str) -> None:
    cur = conn.cursor()
    for field_name, spec in [("状态", STATUS_SPEC), ("分类", CATEGORY_SPEC)]:
        row = cur.execute(
            "SELECT id, options FROM _fields WHERE table_name = ? AND name = ?",
            (table_name, field_name),
        ).fetchone()
        if not row:
            continue
        fid, opts_raw = row
        opts = json.loads(opts_raw or "{}")
        by_name = {o["name"]: o for o in opts.get("options", [])}
        reordered = []
        for name, color in spec:
            if name in by_name:
                o = by_name[name]
                o["color"] = color
                reordered.append(o)
        # Keep any extra user-added options at the end without destroying them
        known = {n for n, _ in spec}
        for o in opts.get("options", []):
            if o["name"] not in known:
                reordered.append(o)
        opts["options"] = reordered
        cur.execute(
            "UPDATE _fields SET options = ? WHERE id = ?",
            (json.dumps(opts, ensure_ascii=False), fid),
        )


def cmd_upsert(args: argparse.Namespace) -> None:
    if args.status and args.status not in VALID_STATUSES:
        raise ValueError(f"Invalid status {args.status!r}; allowed: {sorted(VALID_STATUSES)}")
    if args.category and args.category not in VALID_CATEGORIES:
        raise ValueError(f"Invalid category {args.category!r}; allowed: {sorted(VALID_CATEGORIES)}")

    before_imgs = parse_labeled_images(args.before or [])
    after_imgs = parse_labeled_images(args.after or [])
    db_dir = os.path.dirname(args.db_path)

    # Check if row already exists (by exact 需求名称)
    conn_ro = sqlite3.connect(f"file:{args.db_path}?mode=ro", uri=True)
    existing_rows = conn_ro.execute(
        f'SELECT id, "验收文档" FROM "{args.table}" WHERE "需求名称" = ?',
        (args.title,),
    ).fetchall()
    conn_ro.close()
    if len(existing_rows) > 1:
        raise RuntimeError(
            f"需求名称 {args.title!r} has {len(existing_rows)} matching rows. "
            "Resolve duplicates before writing."
        )
    existing = existing_rows[0] if existing_rows else None
    action = "复用已有条目" if existing else "新建条目"

    # Determine target doc path (relative to DB folder)
    docs_sub = os.path.basename(args.docs_dir.rstrip("/"))
    if existing and existing[1]:
        rel_doc = existing[1]
        doc_title = os.path.splitext(os.path.basename(rel_doc))[0]
    else:
        doc_title = sanitize_doc_title(args.doc_title or args.title)
        rel_doc = f"{docs_sub}/{doc_title}.xml"

    quiet_doc_path = f"{args.docs_dir.rstrip('/')}/{doc_title}.xml"
    full_doc_disk = os.path.join(db_dir, rel_doc.replace("/", os.sep))

    # Create or update the acceptance document via official `quiet` CLI
    has_doc_content = bool(args.summary or before_imgs or after_imgs)
    if not os.path.isfile(full_doc_disk):
        md = build_doc_markdown(
            args.title,
            args.summary or ["待补充验收说明与实拍图。"],
            before_imgs,
            after_imgs,
        )
        run_quiet(["new", doc_title, "--in", args.docs_dir, "--md", "-"], stdin_text=md)
    elif has_doc_content:
        if args.doc_mode == "replace":
            run_quiet(["rm", quiet_doc_path])
            md = build_doc_markdown(args.title, args.summary or [], before_imgs, after_imgs)
            run_quiet(["new", doc_title, "--in", args.docs_dir, "--md", "-"], stdin_text=md)
        else:
            md = build_doc_markdown(
                args.title,
                args.summary or [],
                before_imgs,
                after_imgs,
                section_title=args.section_title or "后续更新",
            )
            run_quiet(["insert", quiet_doc_path, "--end", "--md", md])

    # Pre-flight: verify the target .xml really exists on disk
    if not os.path.isfile(full_doc_disk):
        raise FileNotFoundError(f"Expected Quiet doc missing on disk: {full_doc_disk}")

    # Create or update the row via `quiet table` (NEVER touch 我已验收!)
    if not existing:
        if not args.status or not args.category or not args.version:
            raise ValueError("Creating a new row requires --status, --category, and --version")
        start_val = args.start or local_now_minute()
        add_args = [
            "table", "add", args.db_rel,
            "--set", f"需求名称={args.title}",
            "--set", f"状态={args.status}",
            "--set", f"分类={args.category}",
            "--set", f"版本目标={args.version}",
            "--set", f"开始时间={start_val}",
        ]
        if args.priority is not None:
            add_args += ["--set", f"优先级={args.priority}"]
        run_quiet(add_args)
    else:
        row_id = f"r{existing[0]}"
        set_args: list[str] = []
        if args.status:
            set_args += ["--set", f"状态={args.status}"]
        if args.priority is not None:
            set_args += ["--set", f"优先级={args.priority}"]
        if args.category:
            set_args += ["--set", f"分类={args.category}"]
        if args.version:
            set_args += ["--set", f"版本目标={args.version}"]
        if args.start:
            set_args += ["--set", f"开始时间={args.start}"]
        if set_args:
            run_quiet(["table", "update", args.db_rel, row_id] + set_args)

    # Atomic SQLite write to bind native `note` cell (and ensure checkbox=0 on newly added rows)
    bak = backup_db(args.db_path)
    conn = sqlite3.connect(args.db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        if not existing:
            cur.execute(
                f'UPDATE "{args.table}" SET "验收文档" = ?, "我已验收" = 0, "_updated_at" = ?, "_updated_by" = ? WHERE "需求名称" = ?',
                (rel_doc, utc_now_iso(), DEFAULT_AGENT, args.title),
            )
        else:
            cur.execute(
                f'UPDATE "{args.table}" SET "验收文档" = ?, "_updated_at" = ?, "_updated_by" = ? WHERE id = ?',
                (rel_doc, utc_now_iso(), DEFAULT_AGENT, existing[0]),
            )
        if cur.rowcount != 1:
            raise RuntimeError(f"Expected 1 row updated for {args.title!r}, got {cur.rowcount}")
        enforce_select_specs(conn, args.table)
        chk = cur.execute("PRAGMA integrity_check").fetchone()[0]
        if chk != "ok":
            raise RuntimeError(f"SQLite integrity_check failed: {chk}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # Official readback check via `quiet table`
    _, out, _ = run_quiet(["table", args.db_rel, "--where", f"需求名称 = {args.title}"])
    print(f"OK: {action} | title={args.title!r} | backup={bak}\n{out}")


def cmd_check(args: argparse.Namespace) -> None:
    db_dir = os.path.dirname(args.db_path)
    conn = sqlite3.connect(f"file:{args.db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    chk = cur.execute("PRAGMA integrity_check").fetchone()[0]
    rows = cur.execute(
        f'SELECT id, "需求名称", "状态", "我已验收", "分类", "版本目标", "验收文档" FROM "{args.table}"'
    ).fetchall()
    conn.close()

    issues: list[str] = []
    blank_ids: list[str] = []
    if chk != "ok":
        issues.append(f"SQLite integrity_check: {chk}")

    for rid, title, status, verified, cat, ver, note in rows:
        if not (title or "").strip() and not (status or "").strip():
            blank_ids.append(f"r{rid}")
            issues.append(f"Blank row r{rid}")
            continue
        if not (note or "").strip():
            issues.append(f"Missing 验收文档 link on r{rid} ({title})")
        else:
            full = os.path.join(db_dir, note.replace("/", os.sep))
            if not os.path.isfile(full):
                issues.append(f"Broken 验收文档 path on r{rid} ({title}): {note}")

    if args.fix:
        if blank_ids:
            run_quiet(["table", "delete", args.db_rel] + blank_ids)
        bak = backup_db(args.db_path)
        conn_w = sqlite3.connect(args.db_path, timeout=5.0)
        try:
            conn_w.execute("PRAGMA busy_timeout = 5000")
            conn_w.execute("BEGIN IMMEDIATE")
            enforce_select_specs(conn_w, args.table)
            assert conn_w.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            conn_w.commit()
        except Exception:
            conn_w.rollback()
            raise
        finally:
            conn_w.close()
        run_quiet(["table", "view", "set", args.db_rel, "总览表格", "--sort", "状态", "--sort", "我已验收", "--sort", "优先级:desc", "--sort", "开始时间:desc"])
        print(f"Applied --fix (backup: {bak})")

    if issues:
        print(f"Found {len(issues)} issue(s):")
        for it in issues:
            print(" -", it)
    else:
        print(f"PASS: {len(rows)} rows verified, 0 broken links, 0 blank rows, SQLite integrity OK.")


def cmd_init(args: argparse.Namespace) -> None:
    parent = os.path.dirname(args.db_rel.rstrip("/"))
    title = os.path.splitext(os.path.basename(args.db_rel))[0]
    docs_name = os.path.basename(args.docs_dir.rstrip("/"))
    docs_parent = os.path.dirname(args.docs_dir.rstrip("/"))
    run_quiet(["mkdir", docs_name, "--in", docs_parent], allow_fail=True)
    run_quiet(["new", title, "--in", parent, "--kind", "table", "--fields", "需求名称"])
    run_quiet(["table", "rename", args.db_rel, title, args.table], allow_fail=True)
    run_quiet(["table", "field", "add", args.db_rel, "状态", "--type", "single_select",
               "--options", ",".join(n for n, _ in STATUS_SPEC), "--after", "需求名称"])
    run_quiet(["table", "field", "add", args.db_rel, "优先级", "--type", "rating", "--format", "stars=3", "--after", "状态"])
    run_quiet(["table", "field", "add", args.db_rel, "我已验收", "--type", "checkbox", "--after", "优先级"])
    run_quiet(["table", "field", "add", args.db_rel, "分类", "--type", "single_select",
               "--options", ",".join(n for n, _ in CATEGORY_SPEC), "--after", "我已验收"])
    run_quiet(["table", "field", "add", args.db_rel, "版本目标", "--type", "text", "--after", "分类"])
    run_quiet(["table", "field", "add", args.db_rel, "开始时间", "--type", "date", "--format", "time", "--after", "版本目标"])

    # Note: Quiet CLI doesn't create `note` fields yet; add `验收文档` cleanly in SQLite per _meta.readme
    bak = backup_db(args.db_path)
    conn = sqlite3.connect(args.db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        tid = cur.execute("SELECT id FROM _tables WHERE name = ?", (args.table,)).fetchone()[0]
        cur.execute(f'ALTER TABLE "{args.table}" ADD COLUMN "验收文档" TEXT')
        fid = int.from_bytes(os.urandom(6), "big")
        cur.execute(
            "INSERT INTO _fields (id, table_id, table_name, name, position, type, options, description) VALUES (?, ?, ?, '验收文档', 6, 'note', '{}', '')",
            (fid, tid, args.table),
        )
        enforce_select_specs(conn, args.table)
        assert cur.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    run_quiet(["table", "view", "rename", args.db_rel, "表格视图", "总览表格"], allow_fail=True)
    run_quiet(["table", "view", "set", args.db_rel, "总览表格",
               "--sort", "状态", "--sort", "我已验收", "--sort", "优先级:desc", "--sort", "开始时间:desc",
               "--order", "需求名称,状态,优先级,我已验收,分类,版本目标,验收文档,开始时间"])
    run_quiet(["table", "view", "add", args.db_rel, "待我验收", "--kind", "grid"])
    run_quiet(["table", "view", "set", args.db_rel, "待我验收",
               "--where", "状态 = 已完成（待发版）", "--where", "我已验收 = false",
               "--sort", "优先级:desc", "--sort", "开始时间:desc",
               "--order", "需求名称,状态,优先级,我已验收,分类,版本目标,验收文档,开始时间"])
    run_quiet(["table", "view", "add", args.db_rel, "正在开发", "--kind", "grid"])
    run_quiet(["table", "view", "set", args.db_rel, "正在开发",
               "--where", "状态 = 开发中",
               "--sort", "优先级:desc", "--sort", "开始时间:desc",
               "--order", "需求名称,状态,优先级,分类,版本目标,验收文档,开始时间",
               "--hide", "我已验收"])
    run_quiet(["table", "view", "add", args.db_rel, "还没开发", "--kind", "grid"])
    run_quiet(["table", "view", "set", args.db_rel, "还没开发",
               "--where", "状态 ~ 已计划,未规划,暂缓",
               "--sort", "状态", "--sort", "优先级:desc", "--sort", "开始时间:desc",
               "--order", "需求名称,状态,优先级,分类,版本目标,验收文档,开始时间",
               "--hide", "我已验收"])
    run_quiet(["table", "view", "add", args.db_rel, "开发看板", "--kind", "kanban"])
    run_quiet(["table", "view", "set", args.db_rel, "开发看板",
               "--stack", "状态", "--sort", "优先级:desc", "--sort", "开始时间:desc", "--hide", "开始时间"])
    ver_view = f"{args.release_version} 待发版"
    run_quiet(["table", "view", "add", args.db_rel, ver_view, "--kind", "grid"])
    run_quiet(["table", "view", "set", args.db_rel, ver_view,
               "--where", f"版本目标 = {args.release_version}",
               "--sort", "状态", "--sort", "我已验收", "--sort", "优先级:desc", "--sort", "开始时间:desc",
               "--order", "需求名称,状态,优先级,我已验收,分类,验收文档,开始时间",
               "--hide", "版本目标"])
    print(f"Initialized {args.db_rel} cleanly (backup: {bak})")


def main() -> None:
    p = argparse.ArgumentParser(description="Quiet roadmap & visual acceptance-doc helper (lzj-code-note)")
    p.add_argument("--db-rel", default=DEFAULT_DB_REL)
    p.add_argument("--db-path", default=None, help="Override physical .sqlite path (auto-resolved via `quiet ls` by default)")
    p.add_argument("--docs-dir", default=DEFAULT_DOCS_DIR)
    p.add_argument("--table", default=DEFAULT_TABLE)
    sub = p.add_subparsers(dest="cmd", required=True)

    u = sub.add_parser("upsert", help="Create or update one roadmap row + acceptance doc + native note link")
    u.add_argument("--title", required=True, help="Exact 需求名称 (matches existing row to avoid duplicates)")
    u.add_argument("--status", help="已完成（待发版）/开发中/已计划/未规划/暂缓/已上线/已废弃")
    u.add_argument("--priority", type=int, choices=[1, 2, 3], help="星级优先级（1-3 颗星，3 最高；不传则保持原值）")
    u.add_argument("--category", help="新功能/UI&UX/Bug/调整")
    u.add_argument("--version", help="e.g. v0.1.2 / 官网与商店 / v0.1.3+")
    u.add_argument("--start", help="YYYY-MM-DD HH:mm (defaults to current minute on create)")
    u.add_argument("--doc-title", help="Optional override for new doc filename")
    u.add_argument("--doc-mode", choices=["append", "replace"], default="append")
    u.add_argument("--section-title", help="Heading when appending to existing doc")
    u.add_argument("--summary", action="append", help="Short human-readable bullet (repeatable)")
    u.add_argument("--before", action="append", help="Before screenshot: 'label=path' or 'path' (repeatable)")
    u.add_argument("--after", action="append", help="After screenshot: 'label=path' or 'path' (repeatable)")

    c = sub.add_parser("check", help="Validate DB integrity, note links, blank rows, and option colors")
    c.add_argument("--fix", action="store_true", help="Remove blank rows and re-apply canonical colors & sort")

    i = sub.add_parser("init", help="Initialize a new project's Quiet roadmap DB with canonical schema & 3 views")
    i.add_argument("--release-version", default="v0.1.0")

    args = p.parse_args()
    args.db_path = resolve_db_path(args.db_rel, args.db_path)
    if args.cmd == "upsert":
        cmd_upsert(args)
    elif args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "init":
        cmd_init(args)


if __name__ == "__main__":
    main()
