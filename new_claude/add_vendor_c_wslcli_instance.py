#!/usr/bin/env python3
"""Install "WSL CLI Claude N" for SystemProfile N (SYSTEM_PROFILE_SPEC.md 18, howToCreate.md 2.6).

Claude Code CLI running inside WSL with the same isolated home as WSL GUI Claude N
(/home/<wsl_user>/.claude-N) and strictly through the pinned SystemProxy of the profile:

  {L}_WSL_CLI.lnk -> C:\\MyFiles\\Proxy\\Vendor_C_WslCli_N.bat
      -> verify_and_notify.py --port P --app "Vendor C WSL CLI" --profile N   (IP check + toast, bottom right)
      -> wsl.exe -d <distro> -u <user> bash -l /usr/local/bin/claude-cli-N
          -> proxies 127.0.0.1:P / P+10000 only, exit-IP guard, native Claude Code from $HOME/.local/bin

Steps: WSL launcher, work folder, Claude Code (native build) installed into the profile's home through
the profile's own node, Windows bat, shortcuts in the three shortcut folders.

    python add_vendor_c_wslcli_instance.py --profile N [--skip-install] [--distro D]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mods", "profiles"))  # moved modules (stage 4)

import system_profiles  # noqa: E402

PROXY_DIR = r"C:\MyFiles\Proxy"
PROXYS_REPO = r"C:\proj\vless2socks\proxys"
VERIFY = r"C:\MyFiles\vless2socks\new_claude\verify_and_notify.py"
INSTALL_URL = "https://claude.ai/install.sh"


def wsl(distro: str, *args: str, user: str | None = None, check: bool = True, capture: bool = False):
    cmd = ["wsl.exe", "-d", distro] + (["-u", user] if user else []) + ["--", *args]
    if capture:
        return subprocess.run(cmd, check=check, capture_output=True, text=True, errors="replace")
    return subprocess.run(cmd, check=check)


def to_wsl_path(distro: str, win_path: str) -> str:
    return subprocess.check_output(["wsl.exe", "-d", distro, "wslpath", "-u", win_path.replace("\\", "/")],
                                   text=True).strip()


def render_launcher(instance_id: int, socks_port: int, http_port: int, wsl_user: str) -> str:
    with open(os.path.join(HERE, "template_claude_wslcli.sh"), "r", encoding="utf-8") as f:
        template = f.read()
    return (template.replace("{INSTANCE_ID}", str(instance_id)).replace("{SOCKS_PORT}", str(socks_port))
            .replace("{HTTP_PORT}", str(http_port)).replace("{WSL_USER}", wsl_user))


def deploy_wsl_launcher(distro: str, instance_id: int, socks_port: int, http_port: int, wsl_user: str) -> str:
    """/usr/local/bin/claude-cli-N (a new inode via `install`, so a running copy is never cut short)."""
    rendered = render_launcher(instance_id, socks_port, http_port, wsl_user)
    tmp = os.path.join(tempfile.gettempdir(), f"claude-cli-{instance_id}.sh")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(rendered)
    src = to_wsl_path(distro, tmp)
    target = f"/usr/local/bin/claude-cli-{instance_id}"
    home = f"/home/{wsl_user}/.claude-{instance_id}"
    work = f"/home/{wsl_user}/WslCli-Profile-{instance_id}"
    cmd = (f"tr -d '\\r' < '{src}' > /tmp/claude-cli-{instance_id}.new && "
           f"sudo install -m 755 -o root -g root /tmp/claude-cli-{instance_id}.new {target} && "
           f"rm -f /tmp/claude-cli-{instance_id}.new && "
           f"mkdir -m 700 -p '{home}' '{work}' && sudo chown {wsl_user}:{wsl_user} '{home}' '{work}'")
    wsl(distro, "bash", "-c", cmd)
    os.remove(tmp)
    print(f"[+] WSL launcher: {target}")
    print(f"[+] Work folder: {work}")
    return target


def install_claude_code(distro: str, instance_id: int, http_port: int, wsl_user: str) -> str:
    """Native Claude Code into the profile's home, downloaded through the profile's own node (I1).
    Returns its version ('' when the install failed - e.g. the node has no egress)."""
    home = f"/home/{wsl_user}/.claude-{instance_id}"
    proxy = f"http://127.0.0.1:{http_port}"
    # an explicit PATH: "$PATH" would arrive expanded to the Windows PATH ("Program Files (x86)" breaks bash)
    env = (f"export HOME='{home}' https_proxy='{proxy}' HTTPS_PROXY='{proxy}' http_proxy='{proxy}' "
           f"HTTP_PROXY='{proxy}' NO_PROXY=localhost,127.0.0.1 "
           f"PATH='{home}/.local/bin:/usr/local/bin:/usr/bin:/bin'; ")
    probe = wsl(distro, "bash", "-c", f"{env}command -v claude >/dev/null && claude --version",
                user=wsl_user, check=False, capture=True)
    if probe.returncode == 0 and probe.stdout.strip():
        print(f"[=] Claude Code already in {home}: {probe.stdout.strip()}")
        return probe.stdout.strip()
    print(f"[*] Installing Claude Code (native) into {home} through 127.0.0.1:{http_port}...")
    res = wsl(distro, "bash", "-c", f"{env}curl -fsSL --max-time 300 {INSTALL_URL} | bash",
              user=wsl_user, check=False)
    if res.returncode != 0:
        print(f"[!] Install failed (exit {res.returncode}): the node 127.0.0.1:{http_port} may have no egress")
        return ""
    ver = wsl(distro, "bash", "-c", f"{env}claude --version", user=wsl_user, check=False, capture=True)
    print(f"[+] Claude Code: {ver.stdout.strip()}")
    return ver.stdout.strip()


def write_windows_bat(distro: str, wsl_user: str, instance_id: int, socks_port: int) -> str:
    bat = str(system_profiles.wslcli_bat(instance_id))
    content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f"title WSL CLI Claude {instance_id} (SystemProfile {instance_id} - Socket {socks_port})\r\n"
        "\r\n"
        "REM 1. Pre-launch IP check of the pinned SystemProxy with the floating toast (bottom right)\r\n"
        f'python "{VERIFY}" --port {socks_port} --app "Vendor C WSL CLI" --profile {instance_id}\r\n'
        "if errorlevel 1 (\r\n"
        "    echo [BLOCKED] IP verification failed. Launch aborted to prevent leak!\r\n"
        "    timeout /t 3 >nul\r\n"
        "    exit /b 1\r\n"
        ")\r\n"
        "\r\n"
        f"REM 2. Claude Code CLI inside WSL, home /home/{wsl_user}/.claude-{instance_id}, only via 127.0.0.1:{socks_port}\r\n"
        f"wsl.exe -d {distro} -u {wsl_user} -- bash -l /usr/local/bin/claude-cli-{instance_id} %*\r\n"
    )
    os.makedirs(PROXY_DIR, exist_ok=True)
    with open(bat, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    os.makedirs(PROXYS_REPO, exist_ok=True)
    shutil.copy2(bat, os.path.join(PROXYS_REPO, os.path.basename(bat)))
    print(f"[+] Windows launcher: {bat}")
    return bat


def create_shortcuts(name: str, bat: str, icon: str) -> list:
    """{L}_WSL_CLI.lnk in the three shortcut folders (Desktop, C:\\MyFiles\\Proxy\\ink, proxys\\ink)."""
    made = []
    ps = ["$wsh = New-Object -ComObject WScript.Shell"]
    if not system_profiles.desktop_shortcuts_enabled():
        print(f"[*] Desktop shortcut {name}.lnk skipped: option \"Create Vendor instance shortcuts on the Desktop\" is off")
    for d in system_profiles.create_shortcut_dirs():   # Desktop only with the option on (vendor_desktop_shortcuts)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(str(d), f"{name}.lnk")
        made.append(path)
        ps += [f"$l = $wsh.CreateShortcut('{path}')", f"$l.TargetPath = '{bat}'",
               f"$l.WorkingDirectory = '{PROXY_DIR}'", f"$l.IconLocation = '{icon},0'",
               f"$l.Description = 'WSL CLI Claude ({name})'", "$l.Save()"]
    tmp = os.path.join(tempfile.gettempdir(), "wslcli_shortcuts.ps1")
    with open(tmp, "w", encoding="utf-8-sig") as f:
        f.write("\r\n".join(ps))
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp], check=True)
    os.remove(tmp)
    for p in made:
        print(f"[+] Shortcut: {p}")
    return made


def icon_for(socks_port: int) -> str:
    try:
        from add_vendor_c_gui_instance import PORT_THEMES, generate_colored_ico
    except Exception:
        PORT_THEMES, generate_colored_ico = {}, None
    color = PORT_THEMES.get(socks_port, ("cyan", ""))[0]
    base = r"C:\MyFiles\Proxy\ico\claude.ico"
    out = base if color in ("terracotta", "original") else rf"C:\MyFiles\Proxy\ico\claude_{color}.ico"
    if not os.path.exists(out) and generate_colored_ico and os.path.exists(base):
        generate_colored_ico(base, out, color)
    return out if os.path.exists(out) else base


def main() -> int:
    ap = argparse.ArgumentParser(description="Install WSL CLI Claude N for SystemProfile N.")
    ap.add_argument("--profile", type=int, required=True, help="SystemProfile N (must be pinned)")
    ap.add_argument("--distro", help="WSL distro (default: the one of WSL GUI Claude N, else Ubuntu-24.04)")
    ap.add_argument("--skip-install", action="store_true", help="do not install Claude Code into the home")
    args = ap.parse_args()

    params = system_profiles.set_params(args.profile)
    pid, socks_port = params["id"], params["port"]
    http_port = socks_port + 10000
    gui = system_profiles.gui_launcher_settings(pid)
    distro = args.distro or gui.get("DISTRO") or "Ubuntu-24.04"
    wsl_user = gui.get("WSL_USER") or "ubuntu"
    print(f"=== WSL CLI Claude {pid} (SystemProfile {pid}, socket {socks_port}, {distro}/{wsl_user}) ===")

    deploy_wsl_launcher(distro, pid, socks_port, http_port, wsl_user)
    version = "" if args.skip_install else install_claude_code(distro, pid, http_port, wsl_user)
    bat = write_windows_bat(distro, wsl_user, pid, socks_port)
    create_shortcuts(params["wslcli_shortcut"], bat, icon_for(socks_port))
    subprocess.run(["ie4uinit.exe", "-show"], check=False)
    print(f"\n[SUCCESS] WSL CLI Claude {pid}: {params['wslcli_shortcut']}.lnk"
          + (f", Claude Code {version}" if version else ("" if args.skip_install else " - Claude Code NOT installed")))
    return 0 if (version or args.skip_install) else 2


if __name__ == "__main__":
    sys.exit(main())
