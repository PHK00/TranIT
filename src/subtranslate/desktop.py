"""Standalone desktop launcher for subtranslate (supports Portable & Installed Windows builds)."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from .web import WebSettings, create_app


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _app_base_dir() -> Path:
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return Path.cwd().resolve()


def resolve_runtime_settings(
    *,
    portable: bool = False,
    data_dir: Path | None = None,
) -> WebSettings:
    """Resolve storage paths cleanly for portable, installed, or workspace execution.

    - Portable mode (explicit ``--portable``, ``portable.marker`` beside the EXE, or
      single-file portable EXE name): stores everything in ``<exe_dir>/subtranslate_data``
      (or right beside ``portable.marker``) so moving the folder/EXE keeps all shows & keys.
    - Installed mode (frozen EXE without portable marker): stores config/shows/cache in
      ``%LOCALAPPDATA%/subtranslate`` and outputs in ``~/Documents/subtranslate/output`` so
      Program Files never triggers permission errors.
    - Workspace / dev mode (running from source): uses the current working directory.
    """
    if data_dir is not None:
        root = Path(data_dir).expanduser().resolve()
        return WebSettings(
            config_path=root / "api_config.env",
            shows_dir=root / "shows",
            output_dir=root / "output",
            cache_path=root / ".cache" / "translation_cache.json",
            mode="portable" if portable else "workspace",
        )

    if _is_frozen():
        exe_path = Path(sys.executable).resolve()
        exe_dir = exe_path.parent
        is_portable = (
            portable
            or (exe_dir / "portable.marker").exists()
            or "portable" in exe_path.stem.casefold()
        )
        if is_portable:
            root = exe_dir if (exe_dir / "portable.marker").exists() else (exe_dir / "subtranslate_data")
            root.mkdir(parents=True, exist_ok=True)
            return WebSettings(
                config_path=root / "api_config.env",
                shows_dir=root / "shows",
                output_dir=root / "output",
                cache_path=root / ".cache" / "translation_cache.json",
                mode="portable",
            )

        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "subtranslate"
        docs_out = Path.home() / "Documents" / "subtranslate" / "output"
        local_app.mkdir(parents=True, exist_ok=True)
        docs_out.mkdir(parents=True, exist_ok=True)
        return WebSettings(
            config_path=local_app / "api_config.env",
            shows_dir=local_app / "shows",
            output_dir=docs_out,
            cache_path=local_app / ".cache" / "translation_cache.json",
            mode="installed",
        )

    return WebSettings(
        config_path=Path("api_config.env").resolve(),
        shows_dir=Path("shows").resolve(),
        output_dir=Path("output").resolve(),
        cache_path=Path(".cache/translation_cache.json").resolve(),
        mode="portable" if portable else "workspace",
    )


def _find_free_port(host: str = "127.0.0.1", preferred: int = 0) -> int:
    if preferred:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, preferred))
                return preferred
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _wait_for_health(url: str, timeout_s: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_s
    health_url = f"{url.rstrip('/')}/api/health"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.12)
    return False


def _find_edge_or_chrome() -> str | None:
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    for exe in ("msedge", "chrome", "chromium"):
        found = shutil.which(exe)
        if found:
            return found
    return None


def _apply_windows_dark_titlebar() -> None:
    """Ask Windows 10/11 DWM to use a dark titlebar for our native pywebview window."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        hwnd = ctypes.windll.user32.FindWindowW(None, "subtranslate")
        if hwnd:
            dark = ctypes.c_int(1)
            # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win 10 2004+ & Win 11)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
    except Exception:
        pass


def _ensure_stdio(log_path: Path | None = None) -> None:
    """Prevent NoneType.isatty()/write() crashes in Windows console=False frozen EXEs."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            stream = log_path.open("a", encoding="utf-8", buffering=1)
        else:
            stream = open(os.devnull, "w", encoding="utf-8")
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = stream  # type: ignore[assignment]


def launch_desktop(
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    portable: bool = False,
    data_dir: Path | None = None,
    prefer_browser: bool = False,
) -> int:
    """Start embedded FastAPI backend and open a native standalone desktop window."""
    settings = resolve_runtime_settings(portable=portable, data_dir=data_dir)
    _ensure_stdio(settings.cache_path.parent / "desktop.log")

    import uvicorn

    chosen_port = _find_free_port(host, preferred=port)
    url = f"http://{host}:{chosen_port}"

    app = create_app(settings)
    config = uvicorn.Config(
        app,
        host=host,
        port=chosen_port,
        log_config=None,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, name="subtranslate-server", daemon=True)
    server_thread.start()

    if not _wait_for_health(url):
        server.should_exit = True
        return 1

    # 1. Preferred: Native pywebview desktop window (Edge WebView2 on Windows)
    if not prefer_browser:
        try:
            import webview  # type: ignore[import-untyped]

            window = webview.create_window(
                "subtranslate",
                url=url,
                width=1380,
                height=880,
                min_size=(960, 640),
                background_color="#141415",
            )
            window.events.shown += lambda: threading.Timer(0.15, _apply_windows_dark_titlebar).start()
            webview.start(gui="edgechromium" if sys.platform.startswith("win") else None, debug=False)
            server.should_exit = True
            server_thread.join(timeout=3.0)
            return 0
        except Exception:
            pass

    # 2. Fallback: Frameless Edge/Chrome App Mode window (dedicated desktop window, no URL bar)
    browser_exe = _find_edge_or_chrome()
    if browser_exe and not prefer_browser:
        profile_dir = settings.cache_path.parent / "app_window_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [
                browser_exe,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1380,880",
                "--no-first-run",
                "--disable-features=Translate",
            ]
        )
        try:
            proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            server_thread.join(timeout=3.0)
        return 0

    # 3. Final fallback: standard browser tab until Ctrl+C
    webbrowser.open(url)
    try:
        while server_thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        server_thread.join(timeout=3.0)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point for the standalone Windows desktop executable."""
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # If invoked with a CLI subcommand (e.g. `subtranslate.exe translate ...`), delegate to CLI
    cli_commands = {"translate", "batch", "setup", "show", "glossary", "verify", "migrate", "ui", "--version", "-h", "--help"}
    if raw_args and raw_args[0] in cli_commands:
        from .cli import main as cli_main

        return cli_main(raw_args)

    parser = argparse.ArgumentParser(prog="subtranslate", description="subtranslate desktop workbench")
    parser.add_argument("--portable", action="store_true", help="Store config, shows, cache, and outputs beside the executable")
    parser.add_argument("--data-dir", type=Path, help="Explicit directory for config, shows, cache, and outputs")
    parser.add_argument("--port", type=int, default=0, help="Localhost port (default: automatic free port)")
    parser.add_argument("--browser", action="store_true", help="Open in system browser instead of native desktop window")
    ns = parser.parse_args(raw_args)

    return launch_desktop(
        port=ns.port,
        portable=ns.portable,
        data_dir=ns.data_dir,
        prefer_browser=ns.browser,
    )


if __name__ == "__main__":
    raise SystemExit(main())
