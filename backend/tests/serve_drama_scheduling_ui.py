"""Independent Vite desktop fixture. All AI/publication calls use a local stdio fake."""
from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=17873)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    folder = root / 'tmp' / f'publish-scheduling-ui-{uuid.uuid4().hex[:8]}'
    data = configure_environment(folder / 'data')
    from PIL import Image
    from app.drama.api import register
    from app.drama.codex_client import CodexClient
    from app.drama import runner as module, model_catalog
    from app.drama.library import atomic_json, digest
    from app.standalone.api import create_app
    import uvicorn

    project = folder / 'workspace/01_剧集项目/定时发布演示（本地夹具）'
    for episode in ['S01E01', 'S01E02', 'S01E03', 'S01E04']:
        directory = project / f'02_分集制作/{episode}'
        script = directory / f'01_剧本/{episode}_剧本_v001.md'
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(f'# {episode} 定时发布验收\n\n独立测试资料，全部发布为本机模拟，不访问模型或抖音。', encoding='utf-8')
        if episode == 'S01E04':
            continue
        final = directory / f'06_后期工程/成片/{episode}_成片_v001.mp4'
        final.parent.mkdir(parents=True)
        final.write_bytes(b'local fixture final only')
        covers = {}
        for kind, label, size in [('landscape', '横版_4x3', (400, 300)), ('portrait', '竖版_3x4', (300, 400))]:
            if episode == 'S01E03' or episode == 'S01E02' and kind == 'portrait':
                continue
            image = directory / f'04_生成素材/图片/封面/v001/{episode}_抖音封面_{label}_v001.png'
            image.parent.mkdir(parents=True, exist_ok=True)
            Image.new('RGB', size, '#526779').save(image)
            covers[kind] = {'path': image.relative_to(project).as_posix(), 'sha256': digest(image)}
        atomic_json(directory / f'06_后期工程/工作流/{episode}_工作流_v001.json', {
            'project': project.name, 'episode': episode, 'version': 'v001', 'status': 'ready_for_review' if len(covers) == 2 else 'edited',
            'publishing': {'account': 'fixture-account', 'stopBeforePublish': True}, 'covers': covers,
            'finalVideo': {'path': final.relative_to(project).as_posix(), 'sha256': digest(final)}})
    app = create_app(data_dir=data, configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    library.set_workspace(str(folder / 'workspace'))
    skill = folder / 'skills/local-drama-workflow/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('Local scheduling fixture only.', encoding='utf-8')
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(skill)})
    fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
    module.CodexClient = lambda argv, cwd, stderr, on_event, on_request: CodexClient(
        [sys.executable, str(fixture), '--publish-stages', '--scheduled-covers', '--publish-wait', '--models'], cwd, stderr, on_event, on_request)
    model_catalog.CodexClient = module.CodexClient
    print(f'Fixture only: http://127.0.0.1:{args.port}; independent data: {data}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
