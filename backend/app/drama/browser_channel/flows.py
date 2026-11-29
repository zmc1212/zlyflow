"""Top-level publication flows: prepare, publish, abandon and durable
preparation lookup."""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from websockets.exceptions import ConnectionClosed
from ..library import JSON_LOCK, atomic_json, digest, read_json, safe_path, stamp
from .. import final_review, manager_publications, publication
from .common import AccountIdentityError, ChannelError, UPLOAD_URL, UnverifiedPublish
from .connection import _close_tab, _connect, _legacy_profile_dir, _list_targets, _new_tab, _own_instance, _profile_is_inside, _storage_account, _stored_port, _target, _verify_account_identity, _wait_creator_origin, launch, status
from .copywriting import _description_payload, _description_text, _fill_description, _prepare_topics, _read_description
from .upload_driver import _collection_name, _ensure_form, _fill_title, _post_form_present, _select_collection, _select_declaration, _set_video, _wait_form, _wait_post_form, _wait_upload_page, _wait_video_ready
from .cover import _dismiss_cover_editor, _set_recommended_covers, _set_uploaded_covers
from .verification import _accept_draft_prompt, _click_publish, _open_draft_box, _resume_candidate, _resumed_draft_matches, _same_profile, _save_draft, _verify_publication, _wait_submission


def prepare(data_dir, task: dict, state: dict, cover_fallback=None, previous: dict | None = None) -> dict:
    """Upload, fill and stop before the publish button; returns a durable preparation record.

    ``cover_fallback`` is an optional callable ``(episode_dir) -> {portrait:{path,sha256},
    landscape:{path,sha256}}`` used only when Douyin's own AI recommendation never paints
    within ``AI_COVER_TIMEOUT``; it lets the manager render a cover from the user's OpenAI
    quota and upload it instead of hard-failing the whole preparation.

    ``previous`` is the task's last durable preparation.  When it never clicked publish,
    its still-open tab, Douyin's 「继续编辑」prompt, or the saved draft are reused so a
    blocked preparation continues instead of uploading the same final again.  A failure
    saves the current form to Douyin's draft box before the tab is left behind.
    """
    root = Path(task['projectRoot']).resolve()
    episode = task['episode']
    version = task['version']
    publishing = state.get('publishing') or {}
    title = str(publishing.get('title') or '').strip()
    description = str(publishing.get('description') or '').strip()
    tags = [str(tag).strip() for tag in publishing.get('tags') or [] if str(tag).strip()]
    # A workflow without a registered collection falls back to the project-library
    # name, so an existing same-name Douyin collection is selected by default.
    collection = _collection_name(state, root)
    declaration = str(publishing.get('declaration') or '').strip()
    if not title or not description:
        raise ChannelError('工作流缺少发布标题或简介，请先补齐')
    if not publication.recommended_covers(task):
        raise ChannelError('管理器发布通道当前只支持抖音 AI 智能推荐首图封面')
    scoped = bool(task.get('managerTargetAccount'))
    queue_account = (task.get('publishQueue') or {}).get('account')
    if scoped:
        account = manager_publications.account_for_task(task, state)
        manager_publications.assert_can_publish(task, state)
        workflow_account = str((state.get('publishing') or {}).get('account') or '').strip()
    else:
        workflow_account = publication.publishing_account(state)
        account = workflow_account
        if queue_account and publication.account_key(queue_account) != publication.account_key(account):
            raise AccountIdentityError('发布队列账号与工作流账号不一致，请先核对', expected=queue_account)
        account = queue_account or account
    final_path = final_review.final_path(task, state)
    final_record = state.get('finalVideo') or {}
    if final_record.get('sha256') and digest(final_path) != final_record['sha256']:
        raise ChannelError('成片与交付 SHA-256 不符，请先核对素材')
    current = launch(data_dir, account)
    if current.get('identityStatus') in {'mismatch', 'unverified'}:
        observed = current.get('observedAccount')
        raise AccountIdentityError(current.get('message') or '尚未核对 Chrome 当前登录身份',
                                   expected=account, observed=[observed] if observed else [],
                                   status=current['identityStatus'])
    port = current['port']
    if not port:
        raise ChannelError('管理器 Chrome 调试端口不可用，请重启管理器 Chrome')
    prep_id = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
    episode_dir = safe_path(root, f'02_分集制作/{episode}/07_质检/抖音发布')
    episode_dir.mkdir(parents=True, exist_ok=True)
    prep_path = episode_dir / f'{episode}_管理器发布准备_{prep_id}_{version}.json'
    record = {'id': prep_id, 'state': 'preparing', 'method': 'manager_chrome_cdp',
              'taskId': task['id'], 'episode': episode, 'version': version,
              'startedAt': stamp(), 'account': account, 'coverSource': 'douyin_recommended',
              'accountProfile': current['profile'], 'accountIdentity': {},
              'targetId': '', 'url': '', 'title': title, 'description': description, 'tags': tags,
              'collection': collection, 'declaration': declaration,
              'publishClicked': False, 'publishClickCount': 0, 'clickAttemptedAt': '',
              'preparationPath': str(prep_path.relative_to(root))}
    atomic_json(prep_path, record)
    saved = _resume_candidate(previous, str(final_record.get('sha256') or ''))
    previous_target = str(saved.get('targetId') or '') if saved else ''
    draft_ready = bool(saved.get('draftReady'))
    if saved and not _same_profile(saved.get('accountProfile'), current.get('profile')):
        saved, previous_target, draft_ready = {}, '', False
    target = None
    cdp = None
    resumed_from = ''
    if saved and previous_target:
        target = next((item for item in _list_targets(port) if item.get('id') == previous_target), None)
        if target is not None:
            try:
                cdp = _connect(port, target['id'])
                cdp.call('Page.enable')
                _wait_creator_origin(cdp)
                if _post_form_present(cdp):
                    resumed_from = 'saved_tab'
                else:
                    cdp.close()
                    cdp, target = None, None
            except (ChannelError, ConnectionClosed, OSError):
                if cdp is not None:
                    cdp.close()
                cdp, target = None, None
    try:
        if target is None:
            target = _new_tab(port, UPLOAD_URL)
            record.update(targetId=target['id'], url=UPLOAD_URL)
            atomic_json(prep_path, record)
            cdp = _connect(port, target['id'])
            cdp.call('Page.enable')
            _wait_creator_origin(cdp)
            mode = _wait_upload_page(cdp)
            if mode == 'form':
                # The upload entry restored an unfinished form by itself.  Only continue
                # when it is provably the copy this task saved, never someone else's draft.
                if draft_ready and _resumed_draft_matches(cdp, saved):
                    resumed_from = 'auto_draft'
                else:
                    raise ChannelError('抖音上传页停在了未完成的草稿上，且内容不是本版；'
                                       '请先在 Chrome 中处理该草稿后重新准备')
            elif draft_ready:
                if _accept_draft_prompt(cdp) and _wait_form(cdp, 20) and _resumed_draft_matches(cdp, saved):
                    resumed_from = 'continue_editing'
                else:
                    opened = _open_draft_box(port, saved)
                    if opened:
                        cdp.close()
                        _close_tab(port, target['id'])
                        target, cdp = opened
                        cdp.call('Page.enable')
                        _wait_creator_origin(cdp)
                        resumed_from = 'draft_box'
            if previous_target and previous_target != target['id']:
                _close_tab(port, previous_target)
        record.update(targetId=target['id'], url=str(cdp.eval('location.href') or UPLOAD_URL),
                      resumedFrom=resumed_from)
        atomic_json(prep_path, record)
        identity = _verify_account_identity(data_dir, account, cdp, Path(current['profile']))
        if scoped:
            manager_publications.assert_can_publish(task, state, identity=identity.get('identity') or {})
        record['accountIdentity'] = identity
        atomic_json(prep_path, record)
        if not resumed_from:
            _set_video(cdp, final_path)
        else:
            try:
                _dismiss_cover_editor(cdp)
            except (ChannelError, ConnectionClosed, OSError):
                pass
        _wait_post_form(cdp)
        _wait_video_ready(cdp)
        _fill_title(cdp, title)
        description, tags, editor_text, topic_selection = _prepare_topics(cdp, root, state, description, tags)
        record.update(description=description, tags=tags, editorText=editor_text, topicSelection=topic_selection)
        selected_collection = _select_collection(cdp, collection, required=False)
        collection_warning = ''
        if collection and not selected_collection:
            collection_warning = f'账号下没有合集「{collection}」，本次未选择合集'
        selected_declaration = _select_declaration(cdp, declaration)
        cover = None
        try:
            cover = _set_recommended_covers(cdp, episode_dir, prep_id, version)
        except ChannelError as cover_error:
            # Douyin's own recommendation is the only cover source this channel normally uses.
            # When it never paints, fall back to an OpenAI-rendered cover and upload it, so a
            # stalled recommendation no longer hard-blocks the whole publication.
            if cover_fallback is None:
                raise
            _dismiss_cover_editor(cdp)
            try:
                generated = cover_fallback(episode_dir)
            except Exception as gen_error:
                raise ChannelError(f'{cover_error}；回退生图也失败：{gen_error}') from gen_error
            if not generated:
                raise cover_error
            cover = _set_uploaded_covers(cdp, episode_dir, prep_id, version, generated)
            cover['fallbackFrom'] = str(cover_error)[:200]
        cdp.eval("window.scrollTo(0, 0)")
        time.sleep(0.8)
        if _description_text(_read_description(cdp)) != _description_text(_description_payload(description, tags)):
            record['editorText'] = _fill_description(cdp, description, tags)
            if topic_selection['input'] == 'native':
                topic_selection['input'] = 'text'
        expected = {'title': title, 'description': description, 'tags': tags, 'topicSelection': topic_selection,
                    'collection': selected_collection, 'declaration': selected_declaration}
        form = _ensure_form(cdp, expected, require_covers=True)
        form_shot = episode_dir / f'{episode}_管理器发布准备_{prep_id}_{version}.png'
        form_sha = cdp.shot(form_shot)
        evidence = [{'path': str(form_shot.relative_to(root)), 'sha256': form_sha},
                    {'path': str(Path(cover['evidence'][0]['path']).relative_to(root)),
                     'sha256': cover['evidence'][0]['sha256']}]
        record.update(state='awaiting_publish_confirm', preparedAt=stamp(), url=form.get('url', UPLOAD_URL),
                      collection=selected_collection, collectionWarning=collection_warning,
                      declaration=selected_declaration,
                      editorText=form['editor'], coverSelection=cover,
                      coverSource=('douyin_recommended' if cover.get('method') == 'douyin_ai_recommendation'
                                   else 'openai_generated'),
                      form={**form, 'collection': selected_collection, 'declaration': selected_declaration},
                      video={key: final_record.get(key) for key in
                             ['path', 'width', 'height', 'durationSeconds', 'sizeBytes', 'sha256']},
                      evidence=evidence)
        atomic_json(prep_path, record)
        return dict(record)
    except Exception as error:
        draft = {}
        # Never click on a page whose logged-in identity is unproven: the draft would
        # otherwise land in whichever account that Chrome is really signed in to.
        if cdp is not None and target is not None and not isinstance(error, AccountIdentityError):
            try:
                if _post_form_present(cdp):
                    draft = _save_draft(cdp)
                    draft.update(targetId=str(target.get('id') or ''), title=title, description=description,
                                 tags=tags, videoSha256=str(final_record.get('sha256') or ''),
                                 preparationId=prep_id)
            except Exception as save_error:  # never mask the preparation error
                draft = {'state': 'failed', 'lastError': str(save_error)[:200],
                         'targetId': str(target.get('id') or ''),
                         'videoSha256': str(final_record.get('sha256') or '')}
        if draft:
            record['draft'] = draft
        record.update(state='failed', lastError=str(error), failedAt=stamp())
        atomic_json(prep_path, record)
        try:
            error.preparation = dict(record)
        except (AttributeError, TypeError):
            pass
        raise
    finally:
        if cdp is not None:
            cdp.close()


def latest_preparation(task: dict) -> dict:
    """Find the newest durable preparation record that belongs to this task."""
    try:
        root = Path(task['projectRoot']).resolve()
        directory = safe_path(root, f"02_分集制作/{task['episode']}/07_质检/抖音发布")
    except (KeyError, ValueError, OSError):
        return {}
    if not directory.is_dir():
        return {}
    paths = sorted(directory.glob(f"{task['episode']}_管理器发布准备_*_{task['version']}.json"),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths:
        record = read_json(path, {})
        if record.get('taskId') == task.get('id'):
            return record
    return {}


def _receipt_path(task: dict, account: str = '') -> Path:
    root = Path(task['projectRoot']).resolve()
    if task.get('managerTargetAccount') and account:
        key = str(manager_publications.account_receipt_key(account) or '').strip()
        if not key:
            raise ChannelError('发布账号回执标识为空，请重新准备')
        return safe_path(root, f"02_分集制作/{task['episode']}/07_质检/抖音发布/"
                              f"{task['episode']}_管理器发布记录_{task['version']}_{key}.json")
    return safe_path(root, f"02_分集制作/{task['episode']}/07_质检/抖音发布/"
                            f"{task['episode']}_管理器发布记录_{task['version']}.json")


def publish(data_dir, task: dict, state: dict, preparation: dict) -> dict:
    """Click publish once and record only what the creator page actually shows."""
    root = Path(task['projectRoot']).resolve()
    prep_path = safe_path(root, preparation['preparationPath'])
    record = read_json(prep_path, {})
    if record.get('state') != 'awaiting_publish_confirm':
        raise ChannelError('发布准备记录不是待确认状态，已停止重复提交')
    if record.get('clickAttemptedAt') or record.get('publishClickCount'):
        raise ChannelError('本次准备已有发布点击记录，不能再次点击；请人工核对结果')
    scoped = bool(task.get('managerTargetAccount'))
    if scoped:
        manager_publications.assert_can_publish(task, state)
    elif publication.confirmed(publication.workflow(task)):
        raise ChannelError('本版本已有真实发布记录，不能重复发布')
    expected = {'title': record['title'], 'description': record['description'], 'tags': record.get('tags') or [],
                'topicSelection': record.get('topicSelection'),
                'collection': record.get('collection') or '', 'declaration': record.get('declaration') or ''}
    if scoped:
        account = manager_publications.account_for_task(task, state)
        workflow_account = str((state.get('publishing') or {}).get('account') or '').strip()
    else:
        workflow_account = publication.publishing_account(state)
        account = (task.get('publishQueue') or {}).get('account') or workflow_account
    if scoped and not str(record.get('account') or '').strip():
        raise AccountIdentityError('账号分组发布准备记录缺少实际发布账号，请重新准备', expected=account)
    if scoped:
        if record.get('account') and publication.account_key(record['account']) != publication.account_key(account):
            raise AccountIdentityError('目标账号与发布准备记录不一致，请重新准备', expected=account)
    elif any(publication.account_key(value) != publication.account_key(account)
             for value in (workflow_account, str(record.get('account') or ''))):
        raise AccountIdentityError('任务账号与发布准备记录不一致，请重新准备', expected=account)
    receipt_path = _receipt_path(task, account)
    if receipt_path.is_file():
        raise ChannelError('本账号本版本已有管理器发布记录，不能重复发布')
    prepared_identity = (record.get('accountIdentity') or {}).get('identity')
    if not record.get('accountProfile') or not prepared_identity:
        raise AccountIdentityError('旧的发布准备记录没有账号配置证明，请重新准备后再发布', expected=account)
    current = status(data_dir, account)
    if not current['running']:
        raise ChannelError('管理器 Chrome 已关闭，请重新准备后再发布')
    if str(Path(current['profile']).resolve()) != str(Path(record['accountProfile']).resolve()):
        raise AccountIdentityError('发布准备使用的 Chrome 配置与当前账号不一致，请重新准备', expected=account)
    port = current['port']
    target = _target(port, record['targetId'])
    cdp = _connect(port, target['id'])
    clicked_at = stamp()
    try:
        cdp.call('Page.enable')
        if not scoped:
            current_account = publication.publishing_account(publication.workflow(task))
            if publication.account_key(current_account) != publication.account_key(account):
                raise AccountIdentityError('提交前发现工作流账号已变更，请重新准备', expected=account)
        identity = _verify_account_identity(data_dir, account, cdp, Path(record['accountProfile']),
                                            prepared_identity=prepared_identity)
        form = _ensure_form(cdp, expected, require_covers=True)
        clicked_at = stamp()
        if scoped:
            manager_publications.record_attempt(task, state, {**record, 'accountIdentity': identity,
                                                 'clickAttemptedAt': clicked_at})
        record.update(state='publishing', clickAttemptedAt=clicked_at, publishClickCount=1,
                      clickForm=form, publishClickedAt='', accountIdentity=identity)
        atomic_json(prep_path, record)
        _click_publish(cdp)
        clicked_at = stamp()
        record['publishClickedAt'] = clicked_at
        atomic_json(prep_path, record)
        time.sleep(1)
        post_shot = Path(record['evidence'][0]['path'])
        post_shot = safe_path(root, str(post_shot.parent / f"{post_shot.stem}_点击后{post_shot.suffix}"))
        post_sha = cdp.shot(post_shot)
        evidence = record.get('evidence') or []
        evidence.append({'path': str(post_shot.relative_to(root)), 'sha256': post_sha})
        outcome = _wait_submission(cdp)
        if outcome == 'security':
            raise UnverifiedPublish('点击发布后出现安全验证，请在 Chrome 中手动完成并核对结果；不要重复点击发布。',
                                    clicked=True, evidence=evidence)
        publish_status, verification = _verify_publication(port, task['episode'], record['title'], record.get('collection') or '',
                                                    prep_path.parent, record['id'], task['version'], evidence)
        receipt = {
            'episode': task['episode'], 'version': task['version'], 'status': publish_status,
            'startedAt': record.get('startedAt') or clicked_at, 'method': 'manager_chrome_cdp',
            'video': record.get('video') or {}, 'covers': state.get('covers'),
            'title': record['title'], 'description': record['description'], 'tags': record.get('tags') or [],
            'collection': (({'name': record.get('collection')} if record.get('collection') else {})
                           if scoped else ((state.get('publishing') or {}).get('collection') or {})),
            'account': account,
            'accountIdentity': identity,
            'localCooldownEnabled': publication.cooldown_enabled(task, record.get('account') or ''),
            'phase': 'complete', 'publishClicked': True, 'publishClickCount': 1,
            'browser': {'name': 'Chrome', 'connection': 'cdp', 'profile': str(current['profile']),
                        'browserId': str(current.get('browser') or ''), 'tabId': record['targetId'],
                        'url': record.get('url') or UPLOAD_URL},
            'coverSelection': record.get('coverSelection') or {},
            **({'topicSelection': record['topicSelection']} if record.get('topicSelection') else {}),
            'formObservation': {**form, 'account': record.get('account'), 'observedAt': stamp()},
            'prePublishEvidence': record.get('evidence') or [],
            'publishClickedAt': clicked_at,
            'lastBrowserEvent': {'event': 'submitted', 'observedAt': verification['recordedAt']},
            'verification': verification, 'executionSource': 'manager_chrome_cdp',
            'managerTaskId': task['id'], 'finishedAt': stamp(),
        }
        atomic_json(receipt_path, receipt)
        receipt_rel = receipt_path.relative_to(root).as_posix()
        with JSON_LOCK:
            current_state = final_review.workflow_path(task)
            latest = read_json(current_state, {})
            if (latest.get('project') != root.name or str(latest.get('episode', '')).upper() != task['episode'].upper()
                    or latest.get('version') != task['version']):
                raise ChannelError('发布核验后工作流发生变化，请人工核对')
            facts = {
                'status': publish_status, 'receipt': receipt_rel, 'method': 'manager_chrome_cdp',
                'phase': 'verifying_publication', 'verification': verification,
                'publishClickedAt': clicked_at, 'publishClickCount': 1,
                'publishClicked': True, 'account': account, 'accountIdentity': identity,
                'coverSelection': record.get('coverSelection') or {},
                **({'topicSelection': record['topicSelection']} if record.get('topicSelection') else {}),
            }
            if scoped:
                manager_publications.save_result(task, latest, facts)
            else:
                latest['publication'] = facts
                latest['status'] = 'published' if publish_status == 'published' else 'reviewing'
            if not scoped:
                publishing = latest.setdefault('publishing', {})
                cover_selection = publishing.get('coverSelection') or {}
                cover_selection.update(record.get('coverSelection') or {})
                publishing['coverSelection'] = cover_selection
            latest['updatedAt'] = stamp()
            atomic_json(current_state, latest)
        record.update(state='published', verification=verification, receiptPath=receipt_rel,
                      finishedAt=stamp(), clickAttemptedAt=clicked_at)
        atomic_json(prep_path, record)
        return {'preparation': record, 'receiptPath': receipt_rel, 'verification': verification,
                'status': publish_status, 'publishClickedAt': clicked_at}
    except UnverifiedPublish:
        record.update(state='unverified', lastError='发布后未能自动核验，请人工核对', clickAttemptedAt=clicked_at)
        atomic_json(prep_path, record)
        raise
    except Exception as error:
        if record.get('publishClickedAt') or record.get('state') == 'publishing':
            record.update(state='unverified', lastError=str(error), clickAttemptedAt=clicked_at)
            atomic_json(prep_path, record)
            raise UnverifiedPublish(f'发布按钮已点击但核验未完成：{error}。请人工核对，不要重复点击发布。',
                                    clicked=True, evidence=record.get('evidence') or []) from error
        raise
    finally:
        cdp.close()


def abandon(data_dir, preparation: dict, root=None, reason: str = '用户放弃本次管理器发布准备'):
    if preparation.get('clickAttemptedAt') or preparation.get('publishClickCount'):
        raise ChannelError('本次准备已有发布点击记录，不能放弃；请人工核对结果')
    account = str(preparation.get('account') or '').strip()
    # A preparation may outlive a binding change. Close only the exact profile
    # recorded when its tab was opened, never whichever account is current now.
    raw_profile = preparation.get('accountProfile')
    if isinstance(raw_profile, str) and raw_profile:
        profile = Path(raw_profile)
        if not profile.is_absolute():
            profile = Path(data_dir) / profile
        if not _profile_is_inside(data_dir, profile):
            profile = None
    else:
        # Historical records predate accountProfile and always used the legacy
        # profile. Keep that route deterministic instead of re-resolving a new
        # account binding.
        profile = _legacy_profile_dir(data_dir)
    if profile is not None and preparation.get('targetId'):
        file_account = _storage_account(data_dir, account, profile)
        port = _stored_port(data_dir, file_account)
        version = _own_instance(data_dir, port, file_account) if port else {}
        if version:
            _close_tab(port, preparation['targetId'])
    if root and preparation.get('preparationPath'):
        try:
            path = safe_path(Path(root).resolve(), preparation['preparationPath'])
            record = read_json(path, {})
            if record and record.get('state') in {'preparing', 'failed', 'awaiting_publish_confirm'}:
                record.update(state='abandoned', abandonedAt=stamp(), abandonReason=reason)
                atomic_json(path, record)
                return record
        except (OSError, ValueError):
            pass
    return preparation
