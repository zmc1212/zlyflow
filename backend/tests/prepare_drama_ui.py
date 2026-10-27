"""Build isolated, visibly labelled UI fixtures; never touches production media."""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.drama.library import atomic_json, identity, stamp


def main():
    root = Path(__file__).resolve().parents[2] / 'tmp/ui-fixture'
    workspace = root / 'workspace'
    project = workspace / '01_剧集项目/界面验证夹具（不发布）'
    episode = project / '02_分集制作/S01E01'
    script = episode / '01_剧本/S01E01_剧本_v001.md'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# 界面验证夹具\n\n仅用于验证选片、剪辑和状态界面。视频为本机生成的测试信号，不属于生产剧目。', encoding='utf-8')
    project.joinpath('README.md').write_text('# 界面验证夹具（不发布）\n\n测试信号和模拟任务状态，不代表真实制作或平台发布结果。', encoding='utf-8')
    video = episode / '04_生成素材/视频/v002/S01E01_U01_视频_v002_take01.mp4'
    video.parent.mkdir(parents=True, exist_ok=True)
    if not video.exists():
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=24',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '2', '-c:v', 'libx264',
                        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-y', str(video)], check=True)
    old = episode / '04_生成素材/视频/v001/S01E01_U01_视频_v001_take01.mp4'
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(video.read_bytes())
    checksum = hashlib.sha256(old.read_bytes()).hexdigest()
    old.unlink()
    prompt = episode / '03_生成方案/S01E01_视频提示词_v002.md'
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text('# 界面验证\n\n<!-- animation_prompt:start U01 -->\n本机测试图像信号，没有调用 AI 视频生成。\n<!-- animation_prompt:end U01 -->', encoding='utf-8')
    atomic_json(episode / '03_生成方案/生成记录/S01E01_测试素材_v002.json', {
        'fixture': True, 'version': 'v002', 'promptFile': prompt.relative_to(project).as_posix(),
        'outputs': [{'unit': 'U01', 'path': p.relative_to(project).as_posix(), 'durationSeconds': 2, 'take': 1} for p in [old, video]]})
    atomic_json(project / '00_项目管理/发布后清理记录.json', {'fixture': True, 'files': [
        {'path': old.relative_to(project).as_posix(), 'sha256': checksum, 'status': 'deleted', 'reason': '仅清理本机测试夹具副本，非生产发布回执'}]})
    data = root / 'data'
    atomic_json(data / 'drama-library.json', {'workspace': str(workspace)})
    task_id = 'f' * 32
    atomic_json(data / 'ai-tasks' / task_id / 'task.json', {
        'id': task_id, 'fixture': True, 'projectId': identity(str(project.resolve())), 'projectName': project.name,
        'episode': 'S01E01', 'version': 'v002', 'target': 'review', 'status': 'needs_user', 'sessionId': '',
        'createdAt': stamp(), 'stage': '界面状态验证', 'message': '测试夹具：模拟需要用户完成登录的状态。没有运行 Codex，也没有执行生成、上传或发布。'})
    print(str(root))


if __name__ == '__main__':
    main()
