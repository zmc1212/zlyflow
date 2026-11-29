"""Isolated Vite review fixture; never connects to a model or publication platform."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=7886)
    parser.add_argument('--recommended-covers', action='store_true')
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[2]
    folder = repository / 'tmp/manual-final-review-ui' / uuid.uuid4().hex[:8]
    data = configure_environment(folder / 'data')
    from app.drama.api import register
    from app.drama.library import atomic_json, digest
    from app.standalone.api import create_app
    import uvicorn

    project = folder / 'workspace/01_剧集项目/人工放行验证（本地夹具）'
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('UI fixture requires ffmpeg on PATH')
    sample = folder / 'sample.mp4'
    sample.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'color=c=steelblue:s=640x360:d=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(sample)],
                   check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    for episode in ['S01E17', 'S01E18'] + (['S01E19'] if args.recommended_covers else []):
        final = project / f'03_交付成片/{episode}/{episode}_成片_v016.mp4'
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sample, final)
        state = {'project': project.name, 'episode': episode, 'version': 'v016', 'status': 'needs_revision',
                 'options': {'stopBeforePublish': True},
                 'qualityHold': {'active': True, 'reason': '成片约16.85秒和40.85秒画面下缘出现坐姿前景膝腿，待用户裁决。'},
                 'finalVideo': {'path': final.relative_to(project).as_posix(), 'sha256': digest(final)},
                 'publishing': {'account': 'fixture-account'}, 'covers': {}}
        if episode == 'S01E18':
            state['publication'] = {'status': 'submitted'}
        if episode == 'S01E19':
            state.update(status='edited', publishing={'account': 'fixture-account', 'title': '推荐首图验证'})
            state.pop('qualityHold')
        atomic_json(project / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_v016.json', state)
    app = create_app(data_dir=data, configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    pid = library.set_workspace(str(folder / 'workspace'))['projects'][0]['id']
    skill = folder / 'skills/local-drama-workflow/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('Offline human review fixture only.', encoding='utf-8')
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(skill)})

    def record_launch(task, resume=False, extra=''):
        task.update(status='blocked', stage='本地界面验证', message='已记录人工发布授权；夹具未连接模型或发布平台。')
        if args.recommended_covers:
            task['sessionId'] = task.get('sessionId') or 'fixture-original-session'
        runner._save(task)

    runner._launch = record_launch
    print(f'Fixture API: http://127.0.0.1:{args.port}; project={pid}; data={data}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
