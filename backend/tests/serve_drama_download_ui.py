"""Isolated Vite UI fixture for existing-video downloads; never calls a platform."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=17872)
    parser.add_argument('--defer-download', action='store_true', help='Simulate an older busy backend until enable-download appears in the fixture directory')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    (root / 'tmp').mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='download-ui-', dir=root / 'tmp'))
    data = configure_environment(folder / 'data')
    from app.drama.library import atomic_json, digest
    from app.drama.api import register
    from app.standalone.api import create_app
    import uvicorn

    seed = folder / 'simulated-video.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'color=c=0x31566b:s=320x568:r=24', '-t', '2', '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', str(seed)], check=True)
    project = folder / 'workspace/01_剧集项目/下载界面验证（本地夹具）'
    episode = 'S01E01'
    ep = project / '02_分集制作' / episode
    script = ep / f'01_剧本/{episode}_剧本_v001.md'
    script.parent.mkdir(parents=True)
    script.write_text('# 本地下载界面验证\n\n只使用模拟文件，不访问模型或平台。', encoding='utf-8')
    outputs = []
    for unit, version in [('U01', 'v001'), ('U02', 'v001'), ('U03', 'v002')]:
        path = ep / f'04_生成素材/视频/{version}/{episode}_{unit}_视频_{version}_take01.mp4'
        if unit == 'U02':
            path.parent.mkdir(parents=True)
            shutil.copyfile(seed, path)
        outputs.append({'unit': unit, 'version': version, 'take': 1, 'path': path.relative_to(project).as_posix(),
                        'assetId': f'fixture-{unit}', 'sha256': digest(seed)})
    atomic_json(ep / '03_生成方案/生成记录/S01E01_原片交付记录_v001.json', {'fixture': True, 'outputs': outputs})
    atomic_json(project / '00_项目管理/发布后清理记录.json', {'items': [{'path': outputs[0]['path'], 'status': 'cleaned'}]})
    app = create_app(data_dir=data, configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    library.set_workspace(str(folder / 'workspace'))
    workflow = folder / 'skills/local-drama-workflow/SKILL.md'
    for skill in [workflow, folder / 'skills/workrally-shotlist-video/SKILL.md']:
        skill.parent.mkdir(parents=True)
        skill.write_text('Local UI fixture only. Never contact a model or platform.', encoding='utf-8')
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(workflow)})

    if args.defer_download:
        enable = folder / 'enable-download'
        route = next(route for route in app.routes if getattr(route, 'path', '').endswith('/episodes/{episode}/download'))
        index = app.routes.index(route)
        app.routes.remove(route)
        settings = runner.settings
        active_work = app.state.engine.has_active_work

        def legacy_settings():
            value = settings()
            if not enable.exists():
                value.pop('downloadSupported', None)
            return value

        runner.settings = legacy_settings
        app.state.engine.has_active_work = lambda: not enable.exists() or active_work()

        @app.middleware('http')
        async def finish_simulated_reload(request, call_next):
            if enable.exists() and route not in app.routes:
                app.routes.insert(index, route)
            return await call_next(request)

    def simulate_download(task, resume, extra):
        if task['target'] != 'download':
            task.update(status='blocked', message='本夹具仅允许模拟已有原片下载')
        else:
            runner._event(task['id'], '本地夹具：模拟下载已有视频，未连接外部平台。')
            delivered = []
            for item in task['download']['items']:
                path = project / item['path']
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(seed, path)
                delivered.append({**item, 'sha256': digest(path)})
            atomic_json(ep / f"03_生成方案/生成记录/S01E01_补下载_{task['id']}.json", {'fixture': True, 'outputs': delivered})
            task.update(status='completed', stage='本地模拟下载完成', message=f'已校验 {len(delivered)} 条模拟视频，可返回分镜选片播放。未连接外部平台。')
        runner._save(task)

    runner._run_turn = simulate_download
    print(f'FIXTURE_DIR={folder}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
