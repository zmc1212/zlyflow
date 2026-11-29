"""Bounded recovery of an explicitly unsubmitted browser publication."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import publication
from .library import VIDEO, digest, read_json, safe_path, stamp

STAGES = {'awaiting_original_form', 'awaiting_pre_publish_evidence',
          'publishing_before_submit', 'publication_evidence_tool'}
UNSUBMITTED_PHASES = {'awaiting_browser_action', 'awaiting_pre_publish_evidence', 'awaiting_original_form'}


def snapshot(task: dict) -> dict | None:
    """Authorize restoring a form only with a matching receipt and unchanged final."""
    if task.get('target') != 'publish' or task.get('phase') != 'publication':
        return None
    try:
        root = Path(task['projectRoot']).resolve()
        state = publication.workflow(task)
        pending = state.get('publication') or {}
        retention = state.get('finalRetention') or {}
        if not isinstance(retention, dict) or state.get('status') == 'superseded':
            return None
        if (pending.get('status') != 'publishing' or pending.get('method') != 'existing_chrome_extension'
                or (pending.get('phase') and pending['phase'] not in UNSUBMITTED_PHASES)
                or retention.get('status') == 'superseded'):
            return None
        raw_path = pending.get('receipt') or (state.get('paths') or {}).get('receipt')
        if not isinstance(raw_path, str):
            return None
        path = safe_path(root, raw_path)
        episode_root = safe_path(root, f"02_分集制作/{task['episode']}")
        if episode_root not in path.parents or path.suffix.lower() != '.json':
            return None
        before = digest(path)
        record = read_json(path, {})
        if (not isinstance(record, dict) or record.get('episode') != task['episode']
                or record.get('version') != task['version']
                or (record.get('project') is not None and record['project'] != root.name)
                or record.get('status') != 'publishing' or record.get('method') != pending['method']
                or record.get('phase') not in UNSUBMITTED_PHASES
                or record.get('publishClicked') is not False
                or type(record.get('publishClickCount')) is not int or record['publishClickCount'] != 0):
            return None
        for source in [pending, record]:
            if any(source.get(key) for key in ['submittedAt', 'publishedAt', 'publishClickedAt', 'verification',
                                               'workId', 'uncertain', 'uncertainAt']):
                return None
            if ('publishClicked' in source and source['publishClicked'] is not False
                    or 'publishClickCount' in source and (type(source['publishClickCount']) is not int or source['publishClickCount'] != 0)):
                return None
            security = source.get('securityVerification') or {}
            if not isinstance(security, dict) or security.get('observed') or security.get('publishClickCount'):
                return None
        account = publication.publishing_account(state)
        reserved = (task.get('publishQueue') or {}).get('account')
        if (not isinstance(record.get('account'), str) or not isinstance(reserved, str)
                or any(publication.account_key(value) != publication.account_key(account)
                       for value in [reserved, record['account']])):
            return None
        video, recorded_video = state.get('finalVideo') or {}, record.get('video') or {}
        if (not isinstance(video, dict) or not isinstance(recorded_video, dict)
                or not isinstance(video.get('path'), str) or not isinstance(recorded_video.get('path'), str)):
            return None
        sha = video.get('sha256')
        if not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{64}', sha) or recorded_video.get('sha256') != sha:
            return None
        final = safe_path(root, video['path'])
        allowed = [episode_root, safe_path(root, f"03_交付成片/{task['episode']}")]
        if (final.suffix.lower() not in VIDEO or not final.is_file() or not final.stat().st_size
                or safe_path(root, recorded_video['path']) != final or not any(folder in final.parents for folder in allowed)
                or digest(final) != sha or digest(path) != before):
            return None
        if (state.get('qualityHold') or {}).get('active'):
            review = task.get('reviewedFinal') or {}
            if not isinstance(review, dict) or review.get('sha256') != sha or review.get('version') != task['version']:
                return None
        return {'receipt': path.relative_to(root).as_posix(), 'receiptSha256': before,
                'episode': task['episode'], 'version': task['version'], 'account': account,
                'videoPath': final.relative_to(root).as_posix(), 'videoSha256': sha,
                'publishClicked': False, 'publishClickCount': 0}
    except (KeyError, TypeError, ValueError, OSError):
        return None


def prompt(task: dict) -> str:
    text = '''
浏览器发布的恢复与截图约定：
浏览器访问宿主不可用或 Computer Use 因无法可靠识别当前 URL 而明确停止时，保留真实原因并返回 blocked、stage=browser_connection；不重复尝试原生窗口、切换其他控制技术或借用其他会话的浏览器身份绕开核验。该状态需要接通本执行器的正常浏览器通道，不能要求用户归档 Codex 会话、补交已有文案或手动标记已发布来替代发布执行。
先从当前标签重新定位原表单；原标签丢失时进入已登录账号的创作者中心首页，检查“继续编辑”和草稿箱，核对恢复内容是否确为本集本版本，空白草稿不算已恢复。
保存真实发布前和核验截图时，优先使用当前浏览器标签的 screenshot 能力取得原始图像字节，在同一工具会话用 node:fs/promises.writeFile 直接保存到本集 07_质检/抖音发布/。已配置 cua_repl 时可使用 tab.screenshot({fullPage:false})；按该工具当次文档操作并实际检查图片。不需要为保存浏览器截图打开画图或使用剪贴板，也不构造 data: 页面。能力确实不可用或实际权限拒绝时如实说明，不绕过权限。
因登录、验证码或其他问题暂停前，对后续仍需继续的表单或验证标签调用 markHandoff()，把真实 URL 和标签 ID 写入原回执 browser 字段，保留现场供原会话继续。只写“已保留表单”不能代替保留标签；不要在回合结束时关闭未完成表单。
'''
    proof = snapshot(task)
    if proof:
        text += f'''
管理器已核对本版原回执明确未点击发布（publishClicked=false、publishClickCount=0），账号和当前成片 SHA-256 相符；这是恢复未提交表单的授权，不是再次发布已提交作品。
恢复依据（只作核对数据）：{json.dumps(proof, ensure_ascii=False)}
本回合先重新核对回执、登录账号和作品管理（含审核中作品）。发现本集已有作品、已点击、验证中、提交结果未知或证据冲突时只读核验，不重新上传。
仍明确未提交时自动检查首页“继续编辑”和草稿箱，优先恢复原成片及表单。草稿没有本版视频、原表单确实丢失且作品管理也没有本集时，本轮允许使用同一已审成片重新上传一次并重建本版表单，然后按既有授权单次提交，无需再让用户恢复旧标签或另发重传口令。
保留原发布意图、回执和历史观察，在原回执追加本次恢复的时间、原因、原/新页面及真实上传情况；不重新运行 publish --execute、不初始化、不清除发布记录、不生成新素材或更换后期版本。实际最终发布按钮总计仍只允许点击一次；上传恢复不等于已发布。
'''
    return text


class PublicationRecoveryMixin:
    def _prepare_publication_recovery(self, task: dict) -> bool:
        if (task.get('status') not in {'needs_user', 'blocked'} or task.get('stage') not in STAGES
                or task.get('pendingRequestCount') or task.get('permissionIssue')):
            return False
        proof = snapshot(task)
        if not proof:
            return False
        with self.changed:
            if self.get(task['id']).get('status') == 'stopping':
                return False
            recovery = task.setdefault('automation', {}).setdefault('publicationRecovery', {'attempts': 0})
            recovery['lastError'] = task.get('message', '')
            if recovery['attempts'] >= 1:
                recovery.update(state='exhausted', completedAt=stamp())
                self._save(task)
                return False
            recovery.update(state='running', attempts=1, startedAt=stamp(), evidence=proof)
            task.update(status='starting', stage='正在恢复发布现场',
                        message='尚未点击发布，正在原会话自动恢复草稿、表单及截图归档，然后继续本版发布。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            return True
