"""`globalwits-web`: run the web app + report scheduler, set its password, publish it with Tailscale Funnel.

    globalwits-web set-password [--generate]   choose the login password (20+ characters)
    globalwits-web serve                       run the web app and scheduler (keep it running)
    globalwits-web funnel on|off|status        publish it on the internet through Tailscale Funnel
    globalwits-web autostart on|off            start it automatically when you log in
    globalwits-web test-email [address]        check the Gmail settings
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys

from globalwits_mcp.config import ENV_FILE, get_settings
from globalwits_mcp.web import auth

TASK_NAME = "GlobalWits Web"
SYSTEMD_UNIT = "globalwits-web.service"
LAUNCHD_LABEL = "com.globalwits.web"


def _setup_logging() -> None:
    log_file = get_settings().state_dir / "web.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_file, encoding="utf-8")]
    if sys.stderr is not None:  # pythonw (Windows autostart) has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from globalwits_mcp.web.app import create_app

    _setup_logging()
    if not auth.password_is_set():
        logging.error("No web password yet. Run: globalwits-web set-password")
        return 1
    cfg = get_settings()
    host, port = args.host or cfg.web_host, args.port or cfg.web_port
    logging.info("GlobalWits web app on http://%s:%s (scheduler running)", host, port)
    uvicorn.run(
        create_app(),
        host=host,
        port=port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        server_header=False,
    )
    return 0


def cmd_set_password(args: argparse.Namespace) -> int:
    if args.generate:
        password = auth.generate_password()
    else:
        password = getpass.getpass(f"New web password ({auth.MIN_PASSWORD_LENGTH}+ characters): ")
        if getpass.getpass("Repeat it: ") != password:
            print("The two entries differ. Nothing changed.")
            return 1
    try:
        auth.set_password(password)
    except ValueError as exc:
        print(exc)
        return 1
    if args.generate:
        print("Your web password (store it in a password manager; it is not shown again):\n")
        print(f"    {password}\n")
    print("Password saved. Everyone signed in before has been signed out.")
    return 0


def _tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def cmd_funnel(args: argparse.Namespace) -> int:
    ts = _tailscale()
    if not ts:
        print("Tailscale is not installed. Get it from https://tailscale.com/download and sign in, then try again.")
        return 1
    port = str(get_settings().web_port)
    if args.action == "on":
        if not auth.password_is_set():
            print("Set a web password first (globalwits-web set-password): Funnel makes the app public.")
            return 1
        rc = subprocess.call([ts, "funnel", "--bg", port])
        if rc != 0:
            print(
                "\nFunnel did not start. In the Tailscale admin console, turn on HTTPS certificates and allow "
                "Funnel for this device (https://tailscale.com/kb/1223/funnel), then try again."
            )
            return rc
    elif args.action == "off":
        rc = subprocess.call([ts, "funnel", "--https=443", "off"])
        if rc != 0:
            rc = subprocess.call([ts, "funnel", "reset"])
        return rc
    rc = subprocess.call([ts, "funnel", "status"])
    if args.action == "on":
        print(
            f"\nOpen the https://... address above on any device. Put it in {ENV_FILE} as\n"
            "GLOBALWITS_PUBLIC_URL=https://... so report emails link to it, then restart the service."
        )
    return rc


def _service_python() -> str:
    exe = Path(sys.executable)
    if sys.platform == "win32":
        pythonw = exe.with_name("pythonw.exe")  # no console window
        return str(pythonw if pythonw.exists() else exe)
    return str(exe)


def cmd_autostart(args: argparse.Namespace) -> int:
    python = _service_python()
    root = get_settings().project_root
    if sys.platform == "win32":
        if args.action == "off":
            subprocess.call(["schtasks", "/End", "/TN", TASK_NAME])
            return subprocess.call(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
        rc = subprocess.call(
            ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", f'"{python}" -m globalwits_mcp.web serve', "/SC", "ONLOGON", "/F"]
        )
        if rc == 0:
            subprocess.call(["schtasks", "/Run", "/TN", TASK_NAME])
            print("The web app now starts when you log in to Windows, and is running now.")
        return rc

    if sys.platform == "darwin":
        plist = Path.home() / "Library/LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        if args.action == "off":
            subprocess.call(["launchctl", "unload", "-w", str(plist)])
            plist.unlink(missing_ok=True)
            return 0
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>{python}</string><string>-m</string><string>globalwits_mcp.web</string><string>serve</string>
  </array>
  <key>WorkingDirectory</key><string>{root}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
""",
            encoding="utf-8",
        )
        rc = subprocess.call(["launchctl", "load", "-w", str(plist)])
        if rc == 0:
            print("The web app now starts when you log in, and is running now.")
        return rc

    unit = Path.home() / ".config/systemd/user" / SYSTEMD_UNIT
    if args.action == "off":
        subprocess.call(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT])
        unit.unlink(missing_ok=True)
        return subprocess.call(["systemctl", "--user", "daemon-reload"])
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(
        f"""[Unit]
Description=GlobalWits web app and report scheduler
After=network-online.target

[Service]
WorkingDirectory={root}
ExecStart={python} -m globalwits_mcp.web serve
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
""",
        encoding="utf-8",
    )
    subprocess.call(["systemctl", "--user", "daemon-reload"])
    rc = subprocess.call(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT])
    if rc == 0:
        user = os.environ.get("USER", "$USER")
        print(
            "The web app now runs as a systemd user service and is running now.\n"
            f"To keep it running while you are logged out, run once: sudo loginctl enable-linger {user}"
        )
    return rc


def cmd_test_email(args: argparse.Namespace) -> int:
    from globalwits_mcp import mailer

    cfg = get_settings()
    to = args.address or cfg.smtp_user
    try:
        mailer.send_email(
            to=mailer.parse_recipients(to or ""),
            subject="GlobalWits Reports: test email",
            text="Email from the GlobalWits report service works.",
        )
    except (ValueError, mailer.MailError) as exc:
        print(exc)
        return 1
    print(f"Test email sent to {to}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="globalwits-web", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("serve", help="run the web app and scheduler")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("set-password", help="choose the web login password")
    p.add_argument("--generate", action="store_true", help="make a strong random password and print it")
    p.set_defaults(fn=cmd_set_password)

    p = sub.add_parser("funnel", help="publish the web app with Tailscale Funnel")
    p.add_argument("action", choices=["on", "off", "status"], nargs="?", default="status")
    p.set_defaults(fn=cmd_funnel)

    p = sub.add_parser("autostart", help="start the web app automatically at login")
    p.add_argument("action", choices=["on", "off"])
    p.set_defaults(fn=cmd_autostart)

    p = sub.add_parser("test-email", help="send a test email")
    p.add_argument("address", nargs="?")
    p.set_defaults(fn=cmd_test_email)

    args = parser.parse_args(argv)
    if not getattr(args, "fn", None):
        parser.print_help()
        return 0
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
