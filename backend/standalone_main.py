"""Entry point for the standalone smart-edit backend (desktop sidecar)."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.standalone.bootstrap import DEFAULT_PORT, configure_environment  # noqa: E402


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ZLY 智能剪辑本机后端")
    parser.add_argument("--data-dir", default=os.environ.get("ZLY_SMART_EDIT_DATA_DIR"))
    parser.add_argument("--web-dir", default=os.environ.get("ZLY_SMART_EDIT_WEB_DIR"))
    parser.add_argument("--ffmpeg-dir", default=os.environ.get("ZLY_SMART_EDIT_FFMPEG_DIR"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ZLY_SMART_EDIT_PORT", DEFAULT_PORT)))
    parser.add_argument("--idle-timeout", type=float, default=float(os.environ.get("ZLY_SMART_EDIT_IDLE_TIMEOUT", "0")),
                        help="无请求且无任务时自动退出前等待的秒数；0 表示常驻。")
    return parser.parse_args()


def _configure_logging(data_dir: Path) -> None:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "backend.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handlers: list[logging.Handler] = [handler]
    if sys.stderr is not None:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        handlers.append(stream)
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)


def main() -> None:
    args = _arguments()
    data_dir = configure_environment(args.data_dir, args.ffmpeg_dir)
    _configure_logging(data_dir)
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    if args.web_dir:
        os.environ["ZLY_SMART_EDIT_WEB_DIR"] = str(Path(args.web_dir).expanduser().resolve())

    from app.standalone.api import create_app

    app = create_app(data_dir=data_dir, web_dir=args.web_dir, idle_timeout=args.idle_timeout)
    import uvicorn

    if sys.stdout is not None:
        print(f"ZLY Smart Edit backend: http://127.0.0.1:{args.port} (data: {data_dir})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
