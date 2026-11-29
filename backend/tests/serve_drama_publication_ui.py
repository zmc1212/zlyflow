"""Vite UI fixture with a real stdio queue; never contacts a model or platform."""
from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=7881)
    parser.add_argument('--manual-publication', action='store_true', help='Pause the first simulated publication for manual confirmation')
    parser.add_argument('--writer-conflict', action='store_true', help='Recover a simulated idle writer, then pause for the in-app resume check')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    folder = root / 'tmp/publication-queue-ui' / uuid.uuid4().hex[:8]
    data = configure_environment(folder / 'data')
    from app.drama.api import register
    from app.drama.codex_client import CodexClient
    from app.drama import runner as module, model_catalog
    from app.standalone.api import create_app
    import uvicorn

    for name in ['并行制作甲剧（本地夹具）', '并行制作乙剧（本地夹具）']:
        for episode in ['S01E01', 'S01E02', 'S01E03']:
            path = folder / f'workspace/01_剧集项目/{name}/02_分集制作/{episode}/01_剧本/{episode}_剧本_v001.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# 本地发布队列验证\n\n仅连接模拟协议，不访问模型、浏览器发布或生产数据。', encoding='utf-8')
    app = create_app(data_dir=data, configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    projects = library.set_workspace(str(folder / 'workspace'))['projects']
    skill = folder / 'skills/local-drama-workflow/SKILL.md'
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text('Local queue UI fixture only.', encoding='utf-8')
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(skill)})
    fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
    if args.writer_conflict:
        module.SESSION_RECOVERY_DELAYS = (.1, .1)
    module.CodexClient = lambda argv, cwd, stderr, on_event, on_request: CodexClient(
        [sys.executable, str(fixture), '--publish-stages', '--publish-wait', '--models',
         *(['--writer-busy'] if args.writer_conflict else [])], cwd, stderr, on_event, on_request)
    model_catalog.CodexClient = module.CodexClient
    first = runner.start(projects[0]['id'], 'S01E01', 'v001', 'publish', '本地队列界面验证，不执行真实发布')
    for _ in range(200):
        if runner.get(first['id'])['status'] == 'waiting_for_input':
            break
        time.sleep(.01)
    if args.manual_publication or args.writer_conflict:
        runner.stop(first['id'])
        for _ in range(300):
            if not runner.has_active_work():
                break
            time.sleep(.01)
        if runner.has_active_work():
            raise RuntimeError('模拟发布连接尚未停止，不能开始人工确认夹具')
        paused = runner.get(first['id'])
        paused.update(status='blocked' if args.writer_conflict else 'needs_user',
                      stage='发布连接待恢复' if args.writer_conflict else 'publication_evidence',
                      message='本地模拟：发布连接已恢复，点击“继续发布”即可在本程序继续；不访问模型或抖音。' if args.writer_conflict else
                              '本地模拟：已在浏览器完成发布，自动截图核验未完成；请使用手动标记入口。')
        runner._save(paused)
    runner.start(projects[0]['id'], 'S01E02', 'v001', 'publish', '本地排队验证')
    runner.start(projects[1]['id'], 'S01E03', 'v001', 'review', '跨剧并行制作到待发布')
    print(f'Fixture only: http://127.0.0.1:{args.port}; independent data: {data}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
