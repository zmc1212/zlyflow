"""Run the real manager UI with a local protocol fixture, never a real AI task."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    root = Path(__file__).resolve().parents[2]
    folder = root / 'tmp/approval-ui'
    data = configure_environment(folder / 'data')
    from app.drama.library import atomic_json
    from app.drama.api import register
    from app.drama.codex_client import CodexClient
    from app.drama import runner as module
    from app.standalone.api import create_app
    import uvicorn

    project = folder / 'workspace/01_剧集项目/授权链路验证（不发布）'
    script = project / '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# 本地授权界面验证\n\n只连接本机 JSON-RPC 夹具，不访问真实网站，不执行生成或发布。', encoding='utf-8')
    app = create_app(data_dir=data, web_dir=root / 'frontend/drama-dist', configure_app=register)
    library = app.state.drama_library
    workspace = library.set_workspace(str(folder / 'workspace'))
    task_runner = app.state.drama_runner
    module.CodexClient = lambda argv, cwd, stderr, on_event, on_request: CodexClient(
        [sys.executable, str(Path(__file__).parent / 'fixtures/codex_app_server.py')], cwd, stderr, on_event, on_request)
    task = task_runner.start(workspace['projects'][0]['id'], 'S01E01', 'v001', 'review', '界面协议验证，禁止真实生成与发布。')
    atomic_json(folder / 'fixture-task.json', {'taskId': task['id']})
    uvicorn.run(app, host='127.0.0.1', port=7871, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
