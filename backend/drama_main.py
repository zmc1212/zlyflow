"""Independent local drama manager sidecar, based on the smart-edit engine."""
from __future__ import annotations

import os
from pathlib import Path

# Set before importing the shared engine: no old database or signing keys are read.
os.environ['ZLY_LOCAL_APP_TITLE'] = 'ZLY 漫剧管理'
os.environ['ZLY_SMART_EDIT_DATA_DIR'] = os.environ.get('ZLY_DRAMA_DATA_DIR') or str(Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local/share')) / 'com.zly.dramamanager')

from standalone_main import _arguments, _configure_logging
from app.standalone.bootstrap import configure_environment


def main():
    args = _arguments()
    data_dir = configure_environment(args.data_dir, args.ffmpeg_dir)
    _configure_logging(data_dir)
    from app.standalone.api import create_app
    from app.drama.api import register
    import uvicorn

    app = create_app(data_dir=data_dir, web_dir=args.web_dir, idle_timeout=args.idle_timeout, configure_app=register)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_config=None, access_log=False)


if __name__ == '__main__':
    main()
