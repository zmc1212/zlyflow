"""Real manager UI/API with simulated shot delivery; no model or platform access."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    root = Path(__file__).resolve().parents[2]
    folder = root / 'tmp/shot-revision-ui'
    data = configure_environment(folder / 'data')
    from app.drama.library import atomic_json, digest
    from app.drama.api import register
    from app.drama.codex_client import CodexClient
    from app.drama import runner as module
    from app.standalone.api import create_app
    import uvicorn

    project = folder / 'workspace/01_剧集项目/单镜头返修验证（本地夹具）'
    episode = 'S01E01'
    ep = project / '02_分集制作' / episode
    script = ep / f'01_剧本/{episode}_剧本_v001.md'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# 第1集：返修界面验证\n\n本地模拟视频与协议，不访问模型或发布平台。', encoding='utf-8')
    outputs = []
    for unit, color in [('U01', '0x31566b'), ('U02', '0x665344')]:
        video = ep / f'04_生成素材/视频/v001/{episode}_{unit}_视频_v001_take01.mp4'
        video.parent.mkdir(parents=True, exist_ok=True)
        if not video.exists():
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', f'color=c={color}:s=320x568:r=24',
                            '-t', '2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(video)], check=True)
        outputs.append({'unit': unit, 'path': video.relative_to(project).as_posix(), 'assetId': f'fixture-{unit}', 'take': 1, 'duration': 2})
    prompt = ep / f'03_生成方案/{episode}_提示词_v001.md'
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text('## U01\n人物进入房间，固定中景，保持自然表情。\n\n## U02\n另一镜保持原方案。', encoding='utf-8')
    atomic_json(ep / f'03_生成方案/生成记录/{episode}_原片交付记录_v001.json',
                {'promptFile': prompt.relative_to(project).as_posix(), 'outputs': outputs, 'fixture': True})
    app = create_app(data_dir=data, configure_app=register)
    library, runner = app.state.drama_library, app.state.drama_runner
    library.set_workspace(str(folder / 'workspace'))
    skill = folder / 'skills/local-drama-workflow/SKILL.md'
    shot_skill = folder / 'skills/workrally-shotlist-video/SKILL.md'
    for file in [skill, shot_skill]:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('Local UI fixture only. Never contact a model or platform.', encoding='utf-8')
    runner.save_settings({'codexExe': sys.executable, 'skillPath': str(skill)})

    def fixture_client(argv, cwd, stderr, on_event, on_request):
        task = next(task for task in runner.list_tasks() if task.get('status') in module.ACTIVE)

        def event(method, params):
            item = params.get('item') or {}
            if task.get('shot') and method == 'item/completed' and item.get('type') == 'agentMessage':
                # After the fixture's explicit user-input reply, deliver a labelled
                # simulation so the real scanner and return-to-shot flow can run.
                unit, version = task['shot']['unit'], task['version']
                output = ep / f'04_生成素材/视频/{version}/{episode}_{unit}_视频_{version}_take01.mp4'
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(project / task['shot']['path'], output)
                revised_prompt = ep / f'03_生成方案/{episode}_{unit}_视频提示词_{version}.md'
                revised_prompt.write_text(f"## {unit}\n本地夹具模拟返修：{task['instruction']}", encoding='utf-8')
                atomic_json(ep / f'03_生成方案/生成记录/{episode}_{unit}_原片交付记录_{version}.json', {
                    'fixture': True, 'promptFile': revised_prompt.relative_to(project).as_posix(), 'source': task['shot'],
                    'instruction': task['instruction'], 'outputs': [{'unit': unit, 'version': version, 'take': 1,
                    'path': output.relative_to(project).as_posix(), 'assetId': f'fixture-{unit}-{version}', 'sha256': digest(output)}]})
                result = {'status': 'completed', 'stage': '本地返修交付夹具', 'summary': '已交付模拟候选供界面检查；未访问模型、生成平台或发布网站。'}
                params = {**params, 'item': {**item, 'text': json.dumps(result, ensure_ascii=False)}}
            on_event(method, params)

        return CodexClient([sys.executable, str(Path(__file__).parent / 'fixtures/codex_app_server.py')],
                           cwd, stderr, event, on_request)

    module.CodexClient = fixture_client
    uvicorn.run(app, host='127.0.0.1', port=7868, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
