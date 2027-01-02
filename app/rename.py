"""Season rename/remap workflow: rename a season and fix every pointer.

Season ids embed into artifact filenames (`<season>-<episode>.txt`,
`<account>-<season>-song.mp3`) and into config/manifest JSON values, so
renaming the directory alone leaves the pipeline claiming missing prompts/
captions. This workflow:

- moves `<root>/<account>/<old>` to `<root>/<account>/<new>` (unless --moved,
  for directories the user already renamed by hand);
- renames every file whose name embeds the old id;
- rewrites season + song_file in the season config;
- rewrites the season-name string values inside video/manifest.json.

File *contents* (prompt headers, transcripts, ...) are left untouched on
purpose: rewriting them would invalidate the manifest's prompt sha256 entries
and force needless regenerations.

Run standalone: `python -m app.rename` or `socials rename`.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from app import config
from app.config import ConfigError, season_dirs
from app.logger import log


def _rename_files(base: Path, old: str, new: str) -> list[Path]:
    """Rename every file under *base* whose name embeds '{old}-' to '{new}-'.

    Matches the copy-season remap so both paths behave identically: the
    account-prefixed song (`acc-s01-song.mp3`) contains 's01-' and remaps in
    the same pass. Only the FIRST token is rewritten, so a name that already
    carries the new id elsewhere is never prefixed twice.
    """
    renamed: list[Path] = []
    src_tok = f"{old}-"
    dst_tok = f"{new}-"
    for path in sorted(base.rglob("*"), reverse=True):
        if not path.is_file() or src_tok not in path.name:
            continue
        target = path.with_name(path.name.replace(src_tok, dst_tok, 1))
        if target.exists():
            log.warning("Rename: skipped target exists src='%s' dst='%s'", path.name, target.name)
            continue
        path.rename(target)
        renamed.append(target)
    return renamed


def _remap_json_strings(value: object, old: str, new: str) -> tuple[object, bool]:
    """Replace the first '{old}-' token in strings inside a JSON subtree; return
    the new value + whether anything changed.

    First occurrence only: a value that legitimately mentions both ids (a
    manifest path referencing another season, an account named after the new
    id) keeps its other tokens instead of being skipped wholesale.
    """
    if isinstance(value, str):
        if f"{old}-" not in value:
            return value, False
        return value.replace(f"{old}-", f"{new}-", 1), True
    if isinstance(value, list):
        out, changed = [], False
        for item in value:
            mapped, item_changed = _remap_json_strings(item, old, new)
            out.append(mapped)
            changed = changed or item_changed
        return out, changed
    if isinstance(value, dict):
        out, changed = {}, False
        for key, item in value.items():
            mapped, item_changed = _remap_json_strings(item, old, new)
            out[key] = mapped
            changed = changed or item_changed
        return out, changed
    return value, False


def remap_season(root: Path, account: str, old: str, new: str, moved: bool = False) -> Path:
    """Rename season *old* to *new* for *account*, remapping every pointer.

    With *moved*, the directory was already renamed by hand and only the
    files/config/manifest inside it are remapped. Returns the season dir.
    """
    account = config.validate_name(account, "account")
    old = config.validate_name(old, "season")
    new = config.validate_name(new, "season")
    base = root / account
    src = base / old
    dst = base / new
    if moved:
        if not dst.is_dir():
            msg = f"season dir not found: {dst} (use --moved only after the manual rename)"
            raise ConfigError(msg)
    else:
        if not src.is_dir():
            msg = f"season not found: {src}"
            raise ConfigError(msg)
        if dst.exists():
            msg = f"season {account}/{new} already exists: {dst}"
            raise ConfigError(msg)
        shutil.move(str(src), str(dst))
        log.info("Rename: moved season dir src='%s' dst='%s'", src, dst)

    renamed = _rename_files(dst, old, new)
    for path in renamed:
        log.info("Rename: renamed file='%s'", path.name)

    # season config: identity + song_file embed the old id
    cfg_path = dst / "config.json"
    data = config.load_json(cfg_path)
    if data.get("season") == old:
        data["season"] = new
    song_file = data.get("song_file")
    changed = False
    if isinstance(song_file, str) and f"{old}-" in song_file:
        data["song_file"] = song_file.replace(f"{old}-", f"{new}-", 1)
        changed = True
    if data.get("season") == new or changed:
        config.save_config(cfg_path, data)
        log.info("Rename: season config remapped season='%s' song_file='%s'", new, data.get("song_file"))
    # validate against the real on-disk layout the workflows will resolve
    season_dirs(root, account, new)

    # video manifest: file/prompt_file/wire_* values embed the season id
    manifest_path = season_dirs(root, account, new)["video"] / "manifest.json"
    if manifest_path.is_file():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        remapped, changed = _remap_json_strings(raw, old, new)
        if changed and isinstance(remapped, dict):
            config.save_json(manifest_path, remapped)
            log.info("Rename: video manifest remapped='%s'", manifest_path.name)

    log.info("Rename: season renamed account='%s' from='%s' to='%s'", account, old, new)
    return dst


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials rename", description="Rename a season and remap its artifact pointers")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True, help="account name [a-z0-9_-]+")
    parser.add_argument("--from", dest="old", required=True, help="current season id")
    parser.add_argument("--to", dest="new", required=True, help="new season id")
    parser.add_argument(
        "--moved",
        action="store_true",
        help="the season directory was already renamed by hand; only remap inside it",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from app.logger import init as log_init

    log_init()
    args = build_parser().parse_args(argv)
    try:
        remap_season(Path(args.project_root), args.account, args.old, args.new, moved=args.moved)
    except ConfigError as exc:
        log.error("Rename: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
