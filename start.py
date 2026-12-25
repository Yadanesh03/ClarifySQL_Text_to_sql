"""Set up whatever is missing, then start the app.

Usage:  python start.py            (safe to run again; later starts skip the finished steps)

Needs Python 3.12+, Node.js and a running Docker. Uses the standard library only.
"""

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tomllib
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND, FRONTEND = ROOT / "backend", ROOT / "frontend"
ENV = ROOT / ".env"
VENV = BACKEND / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(*command: str | Path, cwd: Path = ROOT) -> None:
    if subprocess.run([str(c) for c in command], cwd=cwd).returncode:
        sys.exit(f"\nThis step failed: {' '.join(str(c) for c in command)}")


def tool(name: str, hint: str) -> str:
    return shutil.which(name) or sys.exit(f"{name} was not found. {hint}")


def create_env() -> None:
    """.env from the example, with a random password for each database role."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    passwords: dict[str, str] = {}
    lines = [line if line.startswith("#") else re.sub(
        r"change-me(-\w+)?", lambda m: passwords.setdefault(m[0], secrets.token_hex(16)), line) for line in text.splitlines()]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def install_backend() -> None:
    if not PYTHON.exists():
        print("Creating the Python environment")
        venv.create(VENV, with_pip=True)
    requirements = BACKEND / "requirements.txt"
    wanted, stamp = hashlib.sha256(requirements.read_bytes()).hexdigest(), VENV / "installed.sha256"
    if not stamp.exists() or stamp.read_text() != wanted:
        print("Installing the Python packages")
        run(PYTHON, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", requirements)
        stamp.write_text(wanted)


def build_frontend(npm: str) -> None:
    lock, installed = FRONTEND / "package-lock.json", FRONTEND / "node_modules" / ".package-lock.json"
    if not installed.exists() or installed.stat().st_mtime < lock.stat().st_mtime:
        print("Installing the frontend packages")
        run(npm, "ci", "--no-fund", "--no-audit", cwd=FRONTEND)
    built = FRONTEND / "dist" / "index.html"
    sources = [lock, FRONTEND / "index.html", FRONTEND / "vite.config.js", *(FRONTEND / "src").rglob("*")]
    if not built.exists() or built.stat().st_mtime < max(s.stat().st_mtime for s in sources):
        print("Building the frontend")
        run(npm, "run", "build", cwd=FRONTEND)


def main() -> None:
    if sys.version_info < (3, 12):
        sys.exit("Python 3.12 or newer is needed.")
    docker = tool("docker", "Install Docker and start it.")
    npm = tool("npm", "Install Node.js.")
    if not ENV.exists():
        create_env()
        sys.exit("Created .env with random database passwords.\n"
                 "Put your Gemini API key (https://aistudio.google.com/apikey) after GEMINI_API_KEY= in it, then run this again.")
    if subprocess.run([docker, "info"], capture_output=True).returncode:
        sys.exit("Docker is installed but not running. Start it and try again.")
    install_backend()
    run(docker, "compose", "up", "-d", "--wait")
    run(PYTHON, "-m", "app.db.seed", "--if-missing", cwd=BACKEND)
    run(PYTHON, "-m", "app.db.app_schema", cwd=BACKEND)
    build_frontend(npm)
    port = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))["api"]["port"]
    print(f"\nOpen http://127.0.0.1:{port} (Ctrl+C stops the app; the database keeps running)\n", flush=True)
    try:
        subprocess.run([str(PYTHON), "-m", "app.serve"], cwd=BACKEND)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
