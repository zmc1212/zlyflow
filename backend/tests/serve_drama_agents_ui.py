"""Offline desktop UI fixture for agent selection; all profiles launch test peers."""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.standalone.bootstrap import configure_environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=17886)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    (root / 'tmp').mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='agents-ui-', dir=root / 'tmp'))
    data = configure_environment(folder / 'data')
    from app.drama.api import register
    from app.standalone.api import create_app
    import uvicorn
    project = folder / 'workspace/01_剧集项目/多 Agent 界面验证（离线夹具）'
    script = project / '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md'
    script.parent.mkdir(parents=True)
    script.write_text('# 离线 Agent 验证\n\n所有执行器均连接本地协议夹具，不使用真实模型或平台。', encoding='utf-8')
    skill = folder / 'skills/local-drama-workflow/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('UI fixture only; never contact a model or platform.', encoding='utf-8')
    app = create_app(data_dir=data, configure_app=register)
    app.state.drama_library.set_workspace(str(folder / 'workspace'))
    connection = {'executable': sys.executable, 'args': [str(root / 'backend/tests/fixtures/acp_agent.py')], 'model': ''}
    app.state.drama_runner.save_settings({'agentId': 'acp', 'model': '', 'skillPath': str(skill),
        'agentConfigs': {agent: dict(connection) for agent in ['qoder', 'codebuddy', 'acp']}})
    print(f'FIXTURE_DIR={folder}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
