from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama.api import register
from backend.app.drama.library import Library, atomic_json, digest, identity, read_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class DeleteVideoCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / '工作区'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        self.ep = self.project / '02_分集制作/S01E01'
        self.take1 = self.ep / '04_生成素材/视频/v002/S01E01_U01_视频_v002_take01.mp4'
        self.take2 = self.ep / '04_生成素材/视频/v002/S01E01_U01_视频_v002_take02.mp4'
        self.take1.parent.mkdir(parents=True)
        self.take1.write_bytes(b'fixture-take-01')
        self.take2.write_bytes(b'fixture-take-02')
        self.record = self.ep / '03_生成方案/生成记录/S01E01_原片交付记录_v002.json'
        atomic_json(self.record, {'version': 'v002', 'episode': 'S01E01',
                                  'promptFile': '02_分集制作/S01E01/03_生成方案/提示词_v002.md',
                                  'outputs': [{'unit': 'U01', 'take': 1, 'assetId': 'asset-01',
                                               'path': self.take1.relative_to(self.project).as_posix()},
                                              {'unit': 'U01', 'take': 2, 'assetId': 'asset-02',
                                               'path': self.take2.relative_to(self.project).as_posix()}]})
        self.final = self.project / '03_交付成片/S01E01/S01E01_成片_v002.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'fixture-final')
        self.workflow = self.ep / '06_后期工程/工作流/S01E01_工作流_v002.json'
        atomic_json(self.workflow, {
            'project': '测试剧目', 'episode': 'S01E01', 'version': 'v002', 'status': 'edited',
            'finalVideo': {'path': self.final.relative_to(self.project).as_posix(),
                           'sha256': digest(self.final)},
            'inputs': [{'path': self.take1.relative_to(self.project).as_posix(),
                        'sha256': digest(self.take1)}],
            'publishing': {}, 'covers': {}, 'options': {}})
        self.ledger = self.project / '00_项目管理/成片保留记录.json'
        atomic_json(self.ledger, {'episodes': {'S01E01': {
            'path': self.final.relative_to(self.project).as_posix(), 'version': 'v002',
            'sha256': digest(self.final)}}})

    def library(self) -> Library:
        library = Library(self.base / 'data')
        data = library.set_workspace(str(self.workspace))
        self.pid = data['projects'][0]['id']
        return library

    def detail(self, library: Library) -> dict:
        return library.episode(self.pid, 'S01E01')

    def video(self, library: Library, suffix: str) -> dict:
        return next(item for item in self.detail(library)['videos'] if item['path'].endswith(suffix))

    def add_second_episode_final(self, published: bool = False, tencent_status: str = ''):
        episode = 'S01E02'
        ep = self.project / f'02_分集制作/{episode}'
        ep.mkdir(parents=True, exist_ok=True)
        final = self.project / f'03_交付成片/{episode}/{episode}_成片_v001.mp4'
        final.parent.mkdir(parents=True)
        final.write_bytes(b'second-episode-final')
        workflow = None
        if published or tencent_status:
            workflow = ep / f'06_后期工程/工作流/{episode}_工作流_v001.json'
            atomic_json(workflow, {
                'project': '测试剧目', 'episode': episode, 'version': 'v001',
                'status': 'published' if published else 'edited',
                'finalVideo': {'path': final.relative_to(self.project).as_posix(), 'sha256': digest(final)},
                'inputs': [], 'publication': {'status': 'published', 'account': 'fixture-account'} if published else {},
                'channels': {'tencent': {'status': tencent_status}} if tencent_status else {},
                'covers': {}, 'options': {}})
        return ep, final, workflow


class DeleteVideoTests(DeleteVideoCase):
    def test_delete_candidate_removes_file_outputs_selection_and_records_receipt(self):
        library = self.library()
        target = self.video(library, 'take02.mp4')
        library.save_selection(self.pid, 'S01E01', 0, [{'fileId': target['id'], 'note': '待比较'}])
        result = library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertFalse(self.take2.exists())
        outputs = read_json(self.record, {})['outputs']
        self.assertEqual([item['path'] for item in outputs],
                         [self.take1.relative_to(self.project).as_posix()])
        self.assertEqual(result['selection']['items'], [])
        self.assertEqual(result['selection']['revision'], 2)
        self.assertNotIn(target['id'], [item['id'] for item in result['videos']])
        self.assertEqual(result['deletion']['file']['path'], self.take2.relative_to(self.project).as_posix())
        self.assertTrue(result['deletion']['removed']['selectionItem'])
        self.assertIn(self.record.relative_to(self.project).as_posix(),
                      result['deletion']['removed']['generationOutputs'])
        receipt = read_json(self.ep / '06_后期工程/清理/S01E01_素材删除记录.json', {})
        self.assertEqual(receipt['deletions'][-1]['file']['name'], self.take2.name)
        self.assertEqual(len(receipt['deletions'][-1]['file']['sha256']), 64)

    def test_refuses_source_used_as_workflow_input(self):
        library = self.library()
        target = self.video(library, 'take01.mp4')
        with self.assertRaises(ValueError) as caught:
            library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertIn('剪辑输入', str(caught.exception))
        self.assertTrue(self.take1.is_file())
        self.assertTrue(self.workflow.is_file())

    def test_delete_final_removes_workflow_and_adopted_ledger_entry(self):
        library = self.library()
        detail = self.detail(library)
        workflow_record = next(item for item in detail['workflows'] if item['version'] == 'v002')
        target = next(item for item in detail['videos'] if item['id'] == workflow_record['finalFileId'])
        self.assertEqual(target['kind'], 'final')
        result = library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertFalse(self.final.exists())
        self.assertFalse(self.workflow.exists())
        self.assertNotIn('S01E01', read_json(self.ledger, {})['episodes'])
        self.assertEqual(result['deletion']['removed']['workflows'],
                         [self.workflow.relative_to(self.project).as_posix()])
        self.assertTrue(result['deletion']['removed']['retentionLedger'])
        self.assertEqual(result['workflows'], [])
        self.assertFalse(any(item['kind'] == 'final' for item in result['videos']))

    def test_delete_retries_windows_sharing_violation(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        locked = PermissionError(13, 'fixture sharing violation')
        locked.winerror = 32
        real_unlink = Path.unlink
        attempts = []

        def release_after_one_lock(path, *args, **kwargs):
            attempts.append(path)
            if path == self.final and len(attempts) == 1:
                raise locked
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', release_after_one_lock), \
                patch('backend.app.drama.library_shared.time.monotonic', side_effect=[0, 0]), \
                patch('backend.app.drama.library_shared.time.sleep'):
            result = library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertFalse(self.final.exists())
        self.assertFalse(self.workflow.exists())
        self.assertEqual(attempts[:2], [self.final, self.final])
        self.assertEqual(result['deletion']['removed']['retentionLedger'], True)

    def test_delete_reports_actionable_windows_sharing_violation(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        locked = PermissionError(13, 'fixture sharing violation')
        locked.winerror = 32
        with patch.object(Path, 'unlink', side_effect=locked), \
                patch('backend.app.drama.library_shared.time.monotonic', side_effect=[0, 2]), \
                patch('backend.app.drama.library_shared.time.sleep'):
            with self.assertRaisesRegex(ValueError, '关闭正在播放或预览该文件'):
                library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertTrue(self.final.exists())
        self.assertTrue(self.workflow.exists())

    def test_project_batch_keeps_locked_file_and_deletes_other_target(self):
        library = self.library()
        _, final2, workflow2 = self.add_second_episode_final(published=True)
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        locked = PermissionError(13, 'fixture sharing violation')
        locked.winerror = 32
        real_unlink = Path.unlink

        def keep_second_locked(path, *args, **kwargs):
            if path == final2:
                raise locked
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', keep_second_locked), \
                patch('backend.app.drama.library_shared.time.monotonic', side_effect=[0, 0, 2]), \
                patch('backend.app.drama.library_shared.time.sleep'):
            result = library.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': first['id']},
                {'episode': 'S01E02', 'fileId': second['id']},
            ], '删除2个成片')
        self.assertFalse(self.final.exists())
        self.assertTrue(final2.exists())
        self.assertTrue(workflow2.exists())
        self.assertEqual([item['episode'] for item in result['deletions']], ['S01E01'])
        self.assertEqual([item['episode'] for item in result['failures']], ['S01E02'])
        self.assertIn('关闭正在播放或预览该文件', result['failures'][0]['message'])

    def test_force_deletes_final_with_publication_or_retention_record(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        base = read_json(self.workflow, {})
        variants = [
            {'publication': {'status': 'published', 'account': 'fixture-account'}},
            {'publication': {'status': 'reviewing', 'account': 'fixture-account'}},
            {'publication': {'status': 'needs_check', 'account': 'fixture-account'}},
            {'status': 'published'},
            {'status': 'reviewing'},
            {'status': 'superseded'},
            {'publishedRetention': {'status': 'completed'}},
            {'finalRetention': {'status': 'superseded'}},
            {'channels': {'tencent': {'status': 'published'}}},
            {'channels': {'tencent': {'status': 'publishing'}}},
        ]
        for changes in variants:
            with self.subTest(changes=changes):
                self.final.write_bytes(b'fixture-final')
                atomic_json(self.workflow, {**base, **changes})
                result = library.delete_video(self.pid, 'S01E01', target['id'])
                self.assertFalse(self.final.exists())
                self.assertFalse(self.workflow.exists())
                self.assertEqual(result['deletion']['removed']['workflows'],
                                 [self.workflow.relative_to(self.project).as_posix()])

    def test_force_deletes_final_with_manager_publication_record(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        state = read_json(self.workflow, {})
        state['managerPublications'] = [{'status': 'published', 'account': 'fixture-account'}]
        atomic_json(self.workflow, state)
        result = library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertFalse(self.final.exists())
        self.assertFalse(self.workflow.exists())
        self.assertEqual(len(result['deletion']['removed']['workflows']), 1)

    def test_refuses_adopted_video_already_imported_into_edit_project(self):
        library = self.library()
        target = self.video(library, 'take02.mp4')
        library.save_selection(self.pid, 'S01E01', 0, [{'fileId': target['id']}])
        selection = read_json(library.selection_path(self.pid, 'S01E01'), {})
        fingerprint = identity(json.dumps(selection['items'], sort_keys=True, ensure_ascii=False))
        selection['edits'] = {fingerprint: 'edit-project'}
        atomic_json(library.selection_path(self.pid, 'S01E01'), selection)
        with self.assertRaises(ValueError) as caught:
            library.delete_video(self.pid, 'S01E01', target['id'])
        self.assertIn('剪辑工程', str(caught.exception))
        self.assertTrue(self.take2.is_file())

    def test_runner_refuses_delete_while_episode_task_is_active(self):
        library = self.library()
        target = self.video(library, 'take02.mp4')
        runner = WorkflowRunner(library)
        task_id = 'c' * 32
        # Write after start-up recovery: this mirrors a live waiting task rather than a restart.
        atomic_json(self.base / 'data/ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E01', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.delete_video(self.pid, 'S01E01', target['id'])
        final = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        with self.assertRaises(FileExistsError):
            runner.delete_finals(self.pid, 'S01E01', [final['id']], '删除1个成片')
        self.assertTrue(self.take2.is_file() and self.final.exists())

    def test_batch_delete_finals_deduplicates_and_keeps_source_videos(self):
        library = self.library()
        imported = self.project / '03_交付成片/S01E01/S01E01_成片_v003.mp4'
        imported.write_bytes(b'imported-final')
        targets = [item for item in self.detail(library)['videos'] if item['kind'] == 'final']
        result = library.delete_finals(self.pid, 'S01E01', [targets[0]['id'], targets[1]['id'], targets[0]['id']],
                                       '删除2个成片')
        self.assertEqual(len(result['deletions']), 2)
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.final.exists())
        self.assertFalse(imported.exists())
        self.assertTrue(self.take1.exists() and self.take2.exists())
        receipt = read_json(self.ep / '06_后期工程/清理/S01E01_素材删除记录.json', {})
        self.assertEqual(len(receipt['deletions']), 2)

    def test_batch_force_deletes_published_final(self):
        library = self.library()
        state = read_json(self.workflow, {})
        state['publication'] = {'status': 'published', 'account': 'fixture-account'}
        atomic_json(self.workflow, state)
        imported = self.project / '03_交付成片/S01E01/S01E01_成片_v003.mp4'
        imported.write_bytes(b'imported-final')
        targets = [item for item in self.detail(library)['videos'] if item['kind'] == 'final']
        result = library.delete_finals(self.pid, 'S01E01', [item['id'] for item in targets], '删除2个成片')
        self.assertEqual(len(result['deletions']), 2)
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.final.exists() or imported.exists())
        self.assertFalse(self.workflow.exists())

    def test_batch_delete_rejects_sources_unknown_ids_and_wrong_confirmation(self):
        library = self.library()
        final = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        source = self.video(library, 'take02.mp4')
        for ids, confirm in [([source['id'], final['id']], '删除2个成片'),
                             ([final['id'], 'unknown'], '删除2个成片'),
                             ([final['id']], '删除')]:
            with self.assertRaises(ValueError):
                library.delete_finals(self.pid, 'S01E01', ids, confirm)
        self.assertTrue(self.final.exists() and self.take2.exists())
        with self.assertRaisesRegex(ValueError, '最多删除 100'):
            library.delete_finals(self.pid, 'S01E01', [str(index) for index in range(101)], '删除101个成片')

    def test_batch_delete_updates_selection_without_resurrecting_earlier_deletions(self):
        library = self.library()
        imported = self.project / '03_交付成片/S01E01/S01E01_成片_v003.mp4'
        imported.write_bytes(b'imported-final')
        targets = [item for item in self.detail(library)['videos'] if item['kind'] == 'final']
        atomic_json(library.selection_path(self.pid, 'S01E01'), {
            'schemaVersion': 1, 'project': '测试剧目', 'episode': 'S01E01', 'revision': 0, 'edits': {},
            'items': [{'fileId': item['id'], 'unit': item['unit'], 'note': ''} for item in targets]})
        result = library.delete_finals(self.pid, 'S01E01', [item['id'] for item in targets], '删除2个成片')
        self.assertEqual(result['selection']['items'], [])
        self.assertEqual(result['selection']['revision'], 2)

    def test_project_batch_delete_finals_across_episodes(self):
        library = self.library()
        ep2, final2, _ = self.add_second_episode_final()
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second_detail = library.episode(self.pid, 'S01E02')
        second = next(item for item in second_detail['videos'] if item['kind'] == 'final')
        result = library.delete_project_finals(self.pid, [
            {'episode': 'S01E01', 'fileId': first['id']},
            {'episode': 'S01E02', 'fileId': second['id']},
            {'episode': 'S01E02', 'fileId': second['id']},
        ], '删除2个成片')
        self.assertEqual([item['episode'] for item in result['deletions']], ['S01E01', 'S01E02'])
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.final.exists() and final2.exists())
        self.assertTrue(self.take1.exists() and self.take2.exists())
        self.assertFalse(self.workflow.exists())
        for episode, ep in [('S01E01', self.ep), ('S01E02', ep2)]:
            receipt = read_json(ep / f'06_后期工程/清理/{episode}_素材删除记录.json', {})
            self.assertEqual(len(receipt['deletions']), 1)

    def test_project_batch_force_deletes_published_later_episode(self):
        library = self.library()
        _, final2, workflow2 = self.add_second_episode_final(published=True)
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        result = library.delete_project_finals(self.pid, [
            {'episode': 'S01E01', 'fileId': first['id']},
            {'episode': 'S01E02', 'fileId': second['id']},
        ], '删除2个成片')
        self.assertEqual([item['episode'] for item in result['deletions']], ['S01E01', 'S01E02'])
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.final.exists() or final2.exists() or workflow2.exists())

    def test_project_batch_force_deletes_tencent_published_or_publishing(self):
        library = self.library()
        _, final2, workflow2 = self.add_second_episode_final(tencent_status='published')
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        base = read_json(self.workflow, {})
        base2 = read_json(workflow2, {})
        for status in ('published', 'publishing'):
            with self.subTest(status=status):
                self.final.write_bytes(b'fixture-final')
                final2.write_bytes(b'second-episode-final')
                atomic_json(self.workflow, base)
                atomic_json(workflow2, {**base2, 'channels': {'tencent': {'status': status}}})
                result = library.delete_project_finals(self.pid, [
                    {'episode': 'S01E01', 'fileId': first['id']},
                    {'episode': 'S01E02', 'fileId': second['id']},
                ], '删除2个成片')
                self.assertEqual(len(result['deletions']), 2)
                self.assertEqual(result['failures'], [])
                self.assertFalse(self.final.exists() or final2.exists() or workflow2.exists())

    def test_project_batch_preflight_refuses_unreadable_workflow_before_deleting_any_file(self):
        library = self.library()
        _, final2, workflow2 = self.add_second_episode_final(tencent_status='draft_saved')
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        workflow2.write_text('{"broken":', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'S01E02.*工作流文件无法读取或格式不正确'):
            library.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': first['id']},
                {'episode': 'S01E02', 'fileId': second['id']},
            ], '删除2个成片')
        self.assertTrue(self.final.exists() and final2.exists())
        self.assertEqual(workflow2.read_text(encoding='utf-8'), '{"broken":')

    def test_project_batch_preflight_refuses_unreadable_workflow_directory_before_deleting_any_file(self):
        library = self.library()
        _, final2, _ = self.add_second_episode_final(published=True)
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        workflow_dir = self.project / '02_分集制作/S01E02/06_后期工程/工作流'
        real_walk = os.walk

        def denied_walk(path, *args, **kwargs):
            if Path(path) == workflow_dir:
                onerror = kwargs.get('onerror')
                if onerror:
                    onerror(PermissionError(13, 'fixture denied', str(path)))
                return iter(())
            return real_walk(path, *args, **kwargs)

        with patch('backend.app.drama.library_shared.os.walk', side_effect=denied_walk):
            with self.assertRaisesRegex(ValueError, 'S01E02.*无法读取目录'):
                library.delete_project_finals(self.pid, [
                    {'episode': 'S01E01', 'fileId': first['id']},
                    {'episode': 'S01E02', 'fileId': second['id']},
                ], '删除2个成片')
        self.assertTrue(self.final.exists() and final2.exists())

    def test_project_batch_reports_deleted_file_when_receipt_write_fails(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        write_json = atomic_json

        def fail_receipt(path, data):
            if path.name == 'S01E01_素材删除记录.json':
                raise OSError('fixture receipt write failure')
            return write_json(path, data)

        with patch('backend.app.drama.deletion.atomic_json', side_effect=fail_receipt):
            result = library.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': target['id']},
            ], '删除1个成片')
        self.assertFalse(self.final.exists())
        self.assertEqual(result['failures'], [])
        self.assertEqual(len(result['deletions']), 1)
        self.assertIn('fixture receipt write failure', result['deletions'][0]['deletion']['receiptError'])

    def test_project_batch_reports_selection_write_failure_without_claiming_removal(self):
        library = self.library()
        target = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        write_json = atomic_json
        selection_path = library.selection_path(self.pid, 'S01E01')
        selection = library.selection(self.pid, 'S01E01')
        atomic_json(selection_path, {
            **selection,
            'revision': selection['revision'] + 1,
            'items': [{'fileId': target['id']}],
        })

        def fail_selection(path, data):
            if path == selection_path:
                raise OSError('fixture selection write failure')
            return write_json(path, data)

        with patch('backend.app.drama.deletion.atomic_json', side_effect=fail_selection):
            result = library.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': target['id']},
            ], '删除1个成片')
        self.assertFalse(self.final.exists())
        self.assertEqual(result['failures'], [])
        self.assertEqual(len(result['deletions']), 1)
        deletion = result['deletions'][0]['deletion']
        self.assertIn('fixture selection write failure', deletion['cleanupError'])
        self.assertFalse(deletion['removed']['selectionItem'])
        selection = library.selection(self.pid, 'S01E01')
        self.assertIn(target['id'], [item['fileId'] for item in selection['items']])

    def test_project_batch_delete_rejects_sources_unknown_ids_and_wrong_confirmation(self):
        library = self.library()
        _, final2, _ = self.add_second_episode_final()
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        source = self.video(library, 'take02.mp4')
        invalid = [
            ([{'episode': 'S01E01', 'fileId': source['id']},
              {'episode': 'S01E02', 'fileId': second['id']}], '删除2个成片'),
            ([{'episode': 'S01E01', 'fileId': first['id']},
              {'episode': 'S01E02', 'fileId': 'unknown'}], '删除2个成片'),
            ([{'episode': 'S01E01', 'fileId': first['id']}], '删除'),
        ]
        for targets, confirm in invalid:
            with self.assertRaises(ValueError):
                library.delete_project_finals(self.pid, targets, confirm)
        self.assertTrue(self.final.exists() and final2.exists() and self.take2.exists())
        with self.assertRaisesRegex(ValueError, '最多删除 100'):
            library.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': str(index)} for index in range(101)
            ], '删除101个成片')

    def test_runner_refuses_project_batch_when_any_selected_episode_is_occupied(self):
        library = self.library()
        _, final2, _ = self.add_second_episode_final()
        first = next(item for item in self.detail(library)['videos'] if item['kind'] == 'final')
        second = next(item for item in library.episode(self.pid, 'S01E02')['videos'] if item['kind'] == 'final')
        runner = WorkflowRunner(library)
        task_id = 'd' * 32
        atomic_json(self.base / 'data/ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E02', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.delete_project_finals(self.pid, [
                {'episode': 'S01E01', 'fileId': first['id']},
                {'episode': 'S01E02', 'fileId': second['id']},
            ], '删除2个成片')
        self.assertTrue(self.final.exists() and final2.exists())


class DeleteVideoApiTests(DeleteVideoCase):
    def test_delete_endpoint_returns_fresh_detail_and_rejects_repeat(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        detail = client.get(f'/api/drama/projects/{pid}/episodes/S01E01').json()
        target = next(item for item in detail['videos'] if item['path'].endswith('take02.mp4'))
        path = f'/api/drama/projects/{pid}/episodes/S01E01/videos/{target["id"]}'
        response = client.delete(path)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIn('deletion', payload)
        self.assertNotIn(target['id'], [item['id'] for item in payload['videos']])
        self.assertEqual(client.delete(path).status_code, 400)
        self.assertEqual(client.delete(path, headers={'Origin': 'https://untrusted.example'}).status_code, 403)

    def test_batch_delete_endpoint_requires_confirmation_and_returns_fresh_detail(self):
        app = create_app(data_dir=self.base / 'engine3', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        detail = client.get(f'/api/drama/projects/{pid}/episodes/S01E01').json()
        target = next(item for item in detail['videos'] if item['kind'] == 'final')
        path = f'/api/drama/projects/{pid}/episodes/S01E01/videos/delete'
        rejected = client.post(path, json={'fileIds': [target['id']], 'confirm': '删除'})
        self.assertEqual(rejected.status_code, 400, rejected.text)
        self.assertTrue(self.final.exists())
        forbidden = client.post(path, json={'fileIds': [target['id']], 'confirm': '删除1个成片'},
                                headers={'Origin': 'https://untrusted.example'})
        self.assertEqual(forbidden.status_code, 403)
        self.assertTrue(self.final.exists())
        response = client.post(path, json={'fileIds': [target['id'], target['id']], 'confirm': '删除1个成片'})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(len(payload['deletions']), 1)
        self.assertEqual(payload['failures'], [])
        self.assertFalse(any(item['id'] == target['id'] for item in payload['videos']))

    def test_project_batch_delete_endpoint_accepts_cross_episode_targets(self):
        app = create_app(data_dir=self.base / 'engine5', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        _, final2, workflow2 = self.add_second_episode_final(published=True)
        first_detail = client.get(f'/api/drama/projects/{pid}/episodes/S01E01').json()
        second_detail = client.get(f'/api/drama/projects/{pid}/episodes/S01E02').json()
        first = next(item for item in first_detail['videos'] if item['kind'] == 'final')
        second = next(item for item in second_detail['videos'] if item['kind'] == 'final')
        path = f'/api/drama/projects/{pid}/finals/delete'
        payload = {'targets': [
            {'episode': 'S01E01', 'fileId': first['id']},
            {'episode': 'S01E02', 'fileId': second['id']},
        ], 'confirm': '删除2个成片'}
        forbidden = client.post(path, json=payload, headers={'Origin': 'https://untrusted.example'})
        self.assertEqual(forbidden.status_code, 403)
        self.assertTrue(self.final.exists() and final2.exists())
        response = client.post(path, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual([item['episode'] for item in result['deletions']], ['S01E01', 'S01E02'])
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.final.exists() or final2.exists() or workflow2.exists())

    def test_workspace_storage_endpoint_returns_project_sizes(self):
        app = create_app(data_dir=self.base / 'engine4', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        data = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()
        response = client.get('/api/drama/workspace/storage')
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['projects'][0]['projectId'], data['projects'][0]['id'])
        self.assertGreater(payload['projects'][0]['bytes'], 0)
        self.assertTrue(payload['scannedAt'])

    def test_unknown_file_is_rejected(self):
        app = create_app(data_dir=self.base / 'engine2', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        response = client.delete(f'/api/drama/projects/{pid}/episodes/S01E01/videos/unknown')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.take1.is_file() and self.take2.is_file())


if __name__ == '__main__':
    unittest.main()
