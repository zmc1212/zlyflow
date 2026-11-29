"""Serve the actual manager on 7868 with a local permission fixture, no model."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    root = Path(__file__).resolve().parents[2]
    folder = root / 'tmp/full-access-ui'
    data = configure_environment(folder / 'data')
    from app.drama.api import register
    from app.drama.codex_client import CodexClient
    from app.drama import runner as module
    from app.standalone.api import create_app
    import uvicorn

    workspace = folder / 'workspace'
    script = workspace / '01_剧集项目/完全访问验证（本地夹具）/02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# 完全访问本地验证\n\n只连接本机协议夹具，不运行模型、浏览器或生产发布。', encoding='utf-8')
    app = create_app(data_dir=data, web_dir=root / 'frontend/drama-dist', configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    projects = library.set_workspace(str(workspace))['projects']
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(script), 'fullAccess': True})
    module.CodexClient = lambda argv, cwd, stderr, on_event, on_request: CodexClient(
        [sys.executable, str(Path(__file__).parent / 'fixtures/codex_app_server.py'), '--permissions'],
        cwd, stderr, on_event, on_request)
    runner.start(projects[0]['id'], 'S01E01', 'v001', 'publish', '仅验证自动操作许可，不执行真实发布。')
    uvicorn.run(app, host='127.0.0.1', port=7868, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
