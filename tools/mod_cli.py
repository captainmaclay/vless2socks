#!/usr/bin/env python3
"""Universal CLI for vless2socks / vless2socksLite mod packages (``.v2smod``) and portable settings backups (``.v2smodbak`` / ``.v2sprof``).

Subcommands:
    list      [--app-dir <dir>] [--json]
    pack      <chains|apps|profiles|all> [--app-dir <dir>] [--out <dir|file>] [--version <ver>] [--verify] [--json]
    verify    <pkg.v2smod> [--json]
    install   <pkg.v2smod|chains|apps|profiles|all> [--app-dir <dir>] [--pkg-dir <dir>] [--host-app <host>] [--force | --no-force] [--json]
    uninstall <chains|apps|profiles|all> [--app-dir <dir>] [--keep-data | --purge-data] [--json]
    backup    <chains|apps|profiles|all> --out <file> [--app-dir <dir>] [--password <str> | --password-env <ENV>] [--source-app <name>] [--json]
    import    <file> [--mod <chains|apps|profiles|all>] [--app-dir <dir>] [--mode merge|replace] [--password <str> | --password-env <ENV>] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

# Ensure repository root is importable when run directly as `python tools/mod_cli.py`
if not getattr(sys, "frozen", False):
    _REPO_ROOT = Path(__file__).resolve().parent.parent
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

from vless2socks.mod_package import (  # noqa: E402
    DEFAULT_PKG_DIR,
    SUPPORTED_MODS,
    ModPackageError,
    backup_mod_settings,
    import_mod_settings,
    install_mod_package,
    list_mods,
    pack_mod,
    resolve_package_path,
    uninstall_mod,
    verify_mod_package,
)
from vless2socks.paths import APP_DIR  # noqa: E402

__all__ = ["build_parser", "main"]


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _resolve_password(args: argparse.Namespace) -> str:
    pwd = getattr(args, "password", None)
    pwd_env = getattr(args, "password_env", None)
    if pwd_env:
        val = os.environ.get(str(pwd_env))
        if val is None:
            raise ModPackageError(f"Переменная окружения пароля не задана: {pwd_env}", code="password_required")
        return val
    return str(pwd or "")


def _emit(payload: dict[str, Any], *, as_json: bool, text_lines: list[str], stream=None) -> None:
    out = stream or sys.stdout
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
    else:
        for line in text_lines:
            print(line, file=out)


def _cmd_list(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    res = list_mods(app_dir, check_running=not getattr(args, "no_ping", False))
    lines = [f"Host: {res['host_app']} ({res['app_dir']})"]
    for m in res["mods"]:
        status = "installed" if m["installed"] else "not-installed"
        run_s = "running" if m["running"] else "stopped"
        ver = m["version"] or "-"
        compat = "ok" if m["compatible"] else "incompatible"
        lines.append(f"  {m['id']:<10} {status:<14} ver={ver:<8} {run_s:<8} compat={compat}  {m['path']}")
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def _cmd_pack(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    out_target = Path(args.out).resolve() if args.out else DEFAULT_PKG_DIR
    res = pack_mod(args.mod, app_dir, out_target, version=args.version)

    if args.verify:
        if args.mod == "all":
            verified: dict[str, Any] = {}
            for mid, pkg_info in res["packages"].items():
                verified[mid] = verify_mod_package(pkg_info["output"])
            res["verified"] = verified
        else:
            res["verified"] = verify_mod_package(res["output"])

    lines: list[str] = []
    if args.mod == "all":
        lines.append(f"Packed all mods into {res['out_dir']}:")
        for mid, info in res["packages"].items():
            v_tag = " [VERIFIED]" if args.verify else ""
            lines.append(f"  {mid:<10} v{info['version']} ({info['files_count']} files, {info['size_bytes']} B) -> {info['output']}{v_tag}")
    else:
        v_tag = " [VERIFIED]" if args.verify else ""
        lines.append(
            f"Packed {res['id']} v{res['version']} ({res['files_count']} files, {res['size_bytes']} B) -> {res['output']}{v_tag}"
        )
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def _cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    res = verify_mod_package(args.package)
    lines = [
        f"OK: {res['id']} v{res['version']} ({res['files_verified']} files, {res['size_bytes']} B) "
        f"hosts={','.join(res['compatible_hosts'])}"
    ]
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def _cmd_install(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    pkg_dir = Path(args.pkg_dir).resolve() if args.pkg_dir else None
    target = str(args.target).strip()

    if target.lower() == "all":
        results: dict[str, Any] = {}
        for mid in SUPPORTED_MODS:
            pkg_file = resolve_package_path(mid, pkg_dir=pkg_dir, app_dir=app_dir)
            results[mid] = install_mod_package(pkg_file, app_dir, host_app=args.host_app, force=args.force)
        res = {"ok": True, "id": "all", "app_dir": str(app_dir), "results": results}
        lines = [f"Installed all mods into {app_dir}:"]
        for mid, info in results.items():
            lines.append(f"  {mid:<10} v{info['version']} ({info['files']} files, host={info['host_app']}) -> {info['path']}")
        _emit(res, as_json=args.json, text_lines=lines)
        return res

    pkg_file = resolve_package_path(target, pkg_dir=pkg_dir, app_dir=app_dir)
    res = install_mod_package(pkg_file, app_dir, host_app=args.host_app, force=args.force)
    lines = [
        f"Installed {res['id']} v{res['version']} ({res['files']} files, host={res['host_app']}) -> {res['path']}"
    ]
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def _cmd_uninstall(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    res = uninstall_mod(args.mod, app_dir, keep_data=args.keep_data)
    lines: list[str] = []
    if args.mod == "all":
        lines.append(f"Uninstalled all mods from {app_dir} (keep_data={args.keep_data}):")
        for mid, info in res["results"].items():
            bak = f" backup={info['backup_path']}" if info.get("backup_path") else ""
            lines.append(f"  {mid:<10} removed={info['removed']}{bak}")
    else:
        bak = f" backup={res['backup_path']}" if res.get("backup_path") else ""
        lines.append(f"Uninstalled {res['id']} (removed={res['removed']}, keep_data={res['keep_data']}){bak}")
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def _cmd_backup(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    pwd = _resolve_password(args)
    res = backup_mod_settings(
        args.mod,
        app_dir,
        out_path=args.out,
        password=pwd,
        source_app=args.source_app,
    )
    # Omit bulky data_b64 from CLI JSON output when written to file
    cli_res = {k: v for k, v in res.items() if k != "data_b64"}
    enc = "V2SBAK1 encrypted" if cli_res["encrypted"] else "plain JSON"
    lines = [
        f"Backed up {cli_res['mod']} ({enc}, {cli_res['size_bytes']} B, source={cli_res['source_app']}) -> {cli_res['out_path']}",
        f"  counts={cli_res['counts']}",
    ]
    _emit(cli_res, as_json=args.json, text_lines=lines)
    return cli_res


def _cmd_import(args: argparse.Namespace) -> dict[str, Any]:
    app_dir = Path(args.app_dir).resolve()
    pwd = _resolve_password(args)
    res = import_mod_settings(
        args.file,
        app_dir,
        mod_id=args.mod,
        mode=args.mode,
        password=pwd,
    )
    lines = [
        f"Imported {', '.join(res['applied_mods'])} from {res['source_app']} -> {res['target_app']} "
        f"(mode={res['mode']}, encrypted={res['encrypted']}, imported={res['imported']}, "
        f"skipped={res['skipped']}, replaced={res['replaced']})"
    ]
    if res["pre_import_backups"]:
        lines.append(f"  pre_import_backups: {', '.join(res['pre_import_backups'])}")
    if res["unbound_proxies"]:
        lines.append(f"  unbound_proxies: {res['unbound_proxies']}")
    for w in res["warnings"]:
        lines.append(f"  [warn] {w}")
    _emit(res, as_json=args.json, text_lines=lines)
    return res


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output machine-readable JSON")

    app_dir_parent = argparse.ArgumentParser(add_help=False)
    app_dir_parent.add_argument(
        "--app-dir",
        default=argparse.SUPPRESS,
        help="Target vless2socks / vless2socksLite application directory (defaults to current APP_DIR)",
    )

    parser = argparse.ArgumentParser(
        prog="mod_cli",
        description="Manage vless2socks / vless2socksLite mod packages (.v2smod) and portable backups (.v2smodbak/.v2sprof)",
    )
    parser.add_argument("--json", action="store_true", default=False, help="Output machine-readable JSON")
    parser.add_argument("--app-dir", default=str(APP_DIR), help="Target application directory")

    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", parents=[common, app_dir_parent], help="List installed/available mods")
    p_list.add_argument("--no-ping", action="store_true", help="Skip control-port running check")
    p_list.set_defaults(func=_cmd_list)

    # pack
    p_pack = sub.add_parser("pack", parents=[common, app_dir_parent], help="Pack mod(s) into .v2smod archive(s)")
    p_pack.add_argument("mod", choices=("chains", "apps", "profiles", "all"), help="Mod id or 'all'")
    p_pack.add_argument("--out", default=None, help=f"Output file or directory (default: {DEFAULT_PKG_DIR})")
    p_pack.add_argument("--version", default=None, help="Override package version")
    p_pack.add_argument("--verify", action="store_true", help="Verify generated package(s) after packing")
    p_pack.set_defaults(func=_cmd_pack)

    # verify
    p_verify = sub.add_parser("verify", parents=[common], help="Verify .v2smod package integrity and security")
    p_verify.add_argument("package", help="Path to .v2smod archive")
    p_verify.set_defaults(func=_cmd_verify)

    # install
    p_install = sub.add_parser("install", parents=[common, app_dir_parent], help="Install mod(s) from .v2smod package")
    p_install.add_argument("target", help="Path to .v2smod file, mod id (chains|apps|profiles), or 'all'")
    p_install.add_argument("--pkg-dir", default=None, help="Directory to search for .v2smod packages by mod id")
    p_install.add_argument("--host-app", default=None, choices=("vless2socks", "vless2socksLite"), help="Explicit host app override")
    p_install.add_argument("--force", action="store_true", default=True, help="Overwrite already installed mod (default)")
    p_install.add_argument("--no-force", dest="force", action="store_false", help="Fail if mod is already installed")
    p_install.set_defaults(func=_cmd_install)

    # uninstall
    p_uninst = sub.add_parser("uninstall", parents=[common, app_dir_parent], help="Uninstall mod(s)")
    p_uninst.add_argument("mod", choices=("chains", "apps", "profiles", "all"), help="Mod id or 'all'")
    data_grp = p_uninst.add_mutually_exclusive_group()
    data_grp.add_argument("--keep-data", dest="keep_data", action="store_true", default=True, help="Preserve user settings and save backup (default)")
    data_grp.add_argument("--purge-data", dest="keep_data", action="store_false", help="Remove mod-specific user data")
    p_uninst.set_defaults(func=_cmd_uninstall)

    # backup
    p_bkp = sub.add_parser("backup", parents=[common, app_dir_parent], help="Export portable Zero-Export mod settings (.v2smodbak)")
    p_bkp.add_argument("mod", choices=("chains", "apps", "profiles", "all"), help="Mod id or 'all'")
    p_bkp.add_argument("--out", required=True, help="Output .v2smodbak file path (or directory)")
    bkp_pwd = p_bkp.add_mutually_exclusive_group()
    bkp_pwd.add_argument("--password", default="", help="Encrypt backup with V2SBAK1 using this password")
    bkp_pwd.add_argument("--password-env", default=None, help="Read encryption password from environment variable")
    p_bkp.add_argument("--source-app", default=None, help="Override sourceApp tag (vless2socks / vless2socksLite)")
    p_bkp.set_defaults(func=_cmd_backup)

    # import
    p_imp = sub.add_parser("import", parents=[common, app_dir_parent], help="Import portable .v2smodbak or .v2sprof settings")
    p_imp.add_argument("file", help="Path to .v2smodbak or .v2sprof file")
    p_imp.add_argument("--mod", default="all", choices=("chains", "apps", "profiles", "all"), help="Which mod section to import (default: all)")
    p_imp.add_argument("--mode", default="merge", choices=("merge", "replace"), help="Import mode (default: merge)")
    imp_pwd = p_imp.add_mutually_exclusive_group()
    imp_pwd.add_argument("--password", default="", help="Decryption password for encrypted V2SBAK1 backups")
    imp_pwd.add_argument("--password-env", default=None, help="Read decryption password from environment variable")
    p_imp.set_defaults(func=_cmd_import)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except ModPackageError as exc:
        err_doc = {"ok": False, "error": str(exc), "code": exc.code}
        if getattr(args, "json", False):
            print(json.dumps(err_doc, ensure_ascii=False, indent=2), file=sys.stderr)
        else:
            print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        err_doc = {"ok": False, "error": str(exc), "code": "internal_error"}
        if getattr(args, "json", False):
            print(json.dumps(err_doc, ensure_ascii=False, indent=2), file=sys.stderr)
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
