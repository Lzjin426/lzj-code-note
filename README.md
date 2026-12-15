# lzj-code-note

An agent skill for maintaining a **Quiet.md** database-backed development roadmap and visual before/after acceptance archive (inspired by Linear, built natively on local Quiet `.sqlite` + `.xml` notes).

## Features
- **Clean 8-column schema** with semantic colors, 3-star `优先级` rating (`stars=3`), and 4-level auto-sort (`状态 → 我已验收 → 优先级倒序 → 开始时间倒序`).
- **6 canonical views**: 总览表格 / 开发看板 (Kanban) / `<version> 待发版` / 待我验收 / 正在开发 / 还没开发.
- **Safe, atomic `note` linking (`scripts/quiet_roadmap.py`)**: validates files on disk, saves timestamped backups, writes Quiet's documented `_meta.readme` relative path atomically, runs `PRAGMA integrity_check`, and verifies via `quiet table` readback.
- **Anti-duplication & strict human sign-off**: follow-up fixes merge into the original row and doc; agents never auto-check `我已验收`.
- **Version & update check**: mirrors `lzj-push-code` (`VERSION`, `scripts/check_update.py`, `scripts/check_push_version.py`).

## Quick Start
```bash
# Check roadmap health
python scripts/quiet_roadmap.py check

# Upsert a feature with before/after screenshots
python scripts/quiet_roadmap.py upsert \
  --title "看图与触控板手感重做" \
  --status "已完成（待发版）" \
  --category "UI&UX" \
  --version "v0.1.2" \
  --doc-mode replace \
  --summary "滚轮只管缩放、拖拽平移不粘手" \
  --after "快看实拍=/path/to/shot.png"
```
