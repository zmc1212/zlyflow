from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from .comfy_service import ComfyCancelled, ComfyQueuePrompt, ComfyService, ComfyUnavailable
from .cloud_video.base import (
    CloudVideoConnectionError,
    CloudVideoError,
    CloudVideoRemoteTimeout,
    CloudVideoTemporaryError,
    CloudVideoUncertainSubmitError,
    CloudTaskSnapshot,
    with_cloud_video_billing_caution,
)
from .cloud_video_service import CloudVideoService
from .config import settings
from .gpu_runtime import idle_run, occupy_gpu
from .grs_client import (
    FAILED_STATUSES, SUCCESS_STATUSES, GrsClient, GrsConnectionError, GrsError, GrsTemporaryError,
    with_grs_billing_caution,
)
from .grs_composite import (
    COMPOSITE_IMAGE_MODES,
    DEFAULT_COMPOSITE_PROVIDER_MODEL,
    CompositeImageError,
    build_composite_inputs,
    compose_final,
)
from .grs_provider import GrsProviderService
from .openai_image_client import (
    MAX_IMAGE_BYTES, OpenAIImageConnectionError, OpenAIImageError,
    OpenAIImageTemporaryError, OpenAIImageUncertainError,
)
from .openai_image_provider import OpenAIImageProviderService
from .models import JobMode, JobStatus
from .resource_storage import ResourceStorage, resource_object_url
from .storage import CLOUD_VIDEO_RECOVERY_STAGE, JobStore
from .provider_limits import ProviderLimitBusy
from .provider_video_reconcile import watch_unobserved_video_tasks
from .workflow_registry import (
    cloud_model_for,
    dashscope_profile_for_workflow,
    grs_request_size,
    is_cloud_video_workflow,
    is_h3_workflow,
    is_image_workflow,
    is_local_comfy_job,
    workflow_for,
)


GRS_PROGRESS_HORIZON_SECONDS = 120.0
logger = logging.getLogger(__name__)

# 连续本地视频任务达到该数量后，即使队列仍有后续任务也强制尝试一次 /free
# （见 release_comfy_resources_if_idle）：H3 的 UNET/CLIP/VAE 缓存跨任务累积，
# 曾把 16GB 显存顶满并冻住视频服务事件循环（GPU 0% 利用率、接口无响应）。
COMFY_FREE_EVERY_N_JOBS = 3

# 云端视频任务的进度映射时间轴（厂商多数不回传进度，用已等待时长估算 12-90% 区间）
CLOUD_VIDEO_PROGRESS_HORIZON_SECONDS = 300.0
# 云端视频任务前台轮询上限。超时后由后台继续查询同一个远端任务。
CLOUD_VIDEO_TIMEOUT_SECONDS = 45 * 60.0
CLOUD_VIDEO_RECOVERY_WINDOW = timedelta(hours=24)


def cloud_video_progress(elapsed_seconds: float) -> int:
    horizon = max(60.0, CLOUD_VIDEO_PROGRESS_HORIZON_SECONDS)
    ratio = min(1.0, max(0.0, elapsed_seconds) / horizon)
    return min(90, 12 + int(78 * ratio))


def grs_image_progress(elapsed_seconds: float) -> int:
    """Map 图片服务 wait time to 12-90% without using the 12-hour timeout as the bar scale."""
    horizon = max(30.0, GRS_PROGRESS_HORIZON_SECONDS)
    ratio = min(1.0, max(0.0, elapsed_seconds) / horizon)
    return min(90, 12 + int(78 * ratio))


COMPOSITE_OUTPUT_LABELS = {
    JobMode.IMAGE_INPAINT.value: "局部重绘图片",
    JobMode.IMAGE_ERASER.value: "消除后图片",
    JobMode.IMAGE_OUTPAINT.value: "扩图结果",
}


class JobWorker:
    MAX_AUTO_RETRIES = 3
    WATCH_INTERVAL_SECONDS = 8
    STOP_TIMEOUT_SECONDS = 3

    def __init__(
        self, store: JobStore, comfy: ComfyService,
        grs_provider: GrsProviderService | None = None,
        resource_storage: ResourceStorage | None = None,
        openai_provider: OpenAIImageProviderService | None = None,
    ) -> None:
        self.store = store
        self.comfy = comfy
        self.grs_provider = grs_provider
        self.resource_storage = resource_storage
        self.openai_provider = openai_provider
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.queued_job_ids: set[str] = set()
        self.queued_generation_ids: set[str] = set()
        self._auto_retries: dict[str, int] = {}
        self._jobs_since_free = 0
        self.task: asyncio.Task | None = None
        self.watch_task: asyncio.Task | None = None
        self.image_tasks: set[asyncio.Task] = set()
        self.cloud_video_tasks: set[asyncio.Task] = set()
        self.queued_cloud_video_ids: set[str] = set()
        self._retry_cloud_video_ids: set[str] = set()
        self._recovering_cloud_video_ids: set[str] = set()
        self.background_tasks: set[asyncio.Task] = set()
        self.image_semaphore = asyncio.Semaphore(max(1, min(4, settings.grs_max_concurrency)))
        # 云端视频不占本地显卡，与 ComfyUI 串行队列并行，独立信号量限流
        self.cloud_video_semaphore = asyncio.Semaphore(max(1, settings.cloud_video_max_concurrency))
        # 远端槽位由 provider_limits 管理后，下载/归档仍需独立保护本地内存与带宽。
        self.cloud_video_archive_semaphore = asyncio.Semaphore(
            max(1, settings.cloud_video_max_concurrency),
        )
        self.cloud_video_recovery_semaphore = asyncio.Semaphore(
            max(1, settings.cloud_video_max_concurrency),
        )

    async def start(self) -> None:
        recovered = await asyncio.to_thread(self.recover)
        self.task = asyncio.create_task(self.run(), name="zly-ai-video-studio-job-worker")
        self.watch_task = asyncio.create_task(self.watch_comfy(), name="zly-ai-video-studio-comfy-watch")
        for job_id in recovered:
            await self.enqueue(job_id)
        await self.release_comfy_resources_if_idle()
        if self.grs_provider is not None:
            items = await asyncio.to_thread(self.store.recoverable_generation_items, "grs")
            for item in items:
                if item["status"] == JobStatus.RUNNING.value and not item.get("remote_task_id"):
                    await asyncio.to_thread(
                        self.store.update_generation,
                        item["id"],
                        status=JobStatus.INTERRUPTED,
                        stage="提交后中断，需显式重试",
                        error="未持久化图片服务远端任务 ID；为避免重复扣费不会自动重提。",
                    )
                    continue
                self.enqueue_generation(item["id"])
        if self.openai_provider is not None:
            items = await asyncio.to_thread(self.store.recoverable_generation_items, "openai_image")
            for item in items:
                if item["status"] == JobStatus.RUNNING.value:
                    # 官方接口同步返回，进程中断时无法确认是否已计费，按不确定处理。
                    await asyncio.to_thread(
                        self.store.update_generation,
                        item["id"],
                        status=JobStatus.INTERRUPTED,
                        stage="提交后中断，需显式重试",
                        error="OpenAI 生图结果未知；为避免重复扣费不会自动重提。",
                    )
                    continue
                self.enqueue_generation(item["id"])
        # 云端视频任务恢复：已拿到远端任务 ID 的继续轮询，未提交的重新排队提交。
        cloud_items = await asyncio.to_thread(self.store.recoverable_generation_items, "cloud_video")
        for item in cloud_items:
            remote_task_id = str(item.get("remote_task_id") or "").strip()
            context: dict | None = None
            if remote_task_id:
                try:
                    context = await asyncio.to_thread(self.store.generation_context, item["id"])
                    mode = context["mode"]
                    definition = workflow_for(mode)
                    provider_key = definition.cloud_provider or ""
                    model = cloud_model_for(mode, context.get("options") or {}) or definition.cloud_model or ""
                    CloudVideoService.instance().restore_video_task(
                        provider_key, model, remote_task_id, client_ref=item["id"],
                    )
                except Exception:
                    logger.warning("恢复云端视频容量跟踪失败 %s", item.get("id"), exc_info=True)
            if item["status"] == JobStatus.RUNNING.value and not item.get("remote_task_id"):
                try:
                    context = context or await asyncio.to_thread(self.store.generation_context, item["id"])
                    mode = context["mode"]
                    definition = workflow_for(mode)
                    provider_key = definition.cloud_provider or ""
                    model = cloud_model_for(mode, context.get("options") or {}) or definition.cloud_model or ""
                    recovered_remote = CloudVideoService.instance().recover_video_submission(
                        provider_key, model, client_ref=item["id"],
                    )
                except Exception:
                    recovered_remote = None
                if recovered_remote:
                    await asyncio.to_thread(
                        self.store.update_generation,
                        item["id"],
                        status=JobStatus.RUNNING,
                        stage="已恢复已提交的云端视频任务",
                        progress=12,
                        remote_task_id=recovered_remote,
                        remote_status="submitted",
                    )
                    remote_task_id = recovered_remote
                else:
                    await asyncio.to_thread(
                        self.store.update_generation,
                        item["id"],
                        status=JobStatus.INTERRUPTED,
                        stage="提交后中断，需显式重试",
                        error="未持久化云端视频远端任务 ID；为避免重复扣费不会自动重提。",
                    )
                    continue
            self.enqueue_cloud_video_generation(item["id"])
        try:
            cloud_video = CloudVideoService.instance()
        except CloudVideoError:
            return
        self._spawn_background_task(
            watch_unobserved_video_tasks(
                cloud_video, self.queued_cloud_video_ids,
                lambda item_id: self.enqueue_cloud_video_generation(item_id, recover=True),
            ),
            name="provider-video-reconcile",
        )

    async def stop(self) -> None:
        tasks = [task for task in (self.watch_task, self.task) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=self.STOP_TIMEOUT_SECONDS)
        image_tasks = list(self.image_tasks)
        for task in image_tasks:
            task.cancel()
        if image_tasks:
            await asyncio.wait(image_tasks, timeout=self.STOP_TIMEOUT_SECONDS)
        background_tasks = list(self.background_tasks)
        for task in background_tasks:
            task.cancel()
        if background_tasks:
            await asyncio.wait(background_tasks, timeout=self.STOP_TIMEOUT_SECONDS)
        cloud_tasks = list(self.cloud_video_tasks)
        for task in cloud_tasks:
            task.cancel()
        if cloud_tasks:
            await asyncio.wait(cloud_tasks, timeout=self.STOP_TIMEOUT_SECONDS)

    async def enqueue(self, job_id: str) -> None:
        job = await asyncio.to_thread(self.store.get, job_id)
        items = job["rounds"][-1]["generation_items"]
        if items and items[0]["executor"] in {"grs", "openai_image"}:
            for item in items:
                if item["status"] == JobStatus.QUEUED.value:
                    self.enqueue_generation(item["id"])
            return
        if items and items[0]["executor"] == "cloud_video":
            for item in items:
                if item["status"] in {JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.INTERRUPTED.value}:
                    self.enqueue_cloud_video_generation(item["id"])
            return
        if job_id in self.queued_job_ids:
            return
        self.queued_job_ids.add(job_id)
        await self.queue.put(job_id)

    async def watch_comfy(self) -> None:
        while True:
            await asyncio.sleep(self.WATCH_INTERVAL_SECONDS)
            try:
                jobs = await asyncio.to_thread(
                    self.store.with_statuses,
                    JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.INTERRUPTED,
                )
                if not any(is_local_comfy_job(job["mode"]) for job in jobs):
                    continue
                recovered = await asyncio.to_thread(self.recover)
                for job_id in recovered:
                    await self.enqueue(job_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("任务恢复巡检失败，%d 秒后重试", self.WATCH_INTERVAL_SECONDS, exc_info=True)
                continue

    def enqueue_generation(self, generation_item_id: str) -> None:
        if generation_item_id in self.queued_generation_ids:
            return
        self.queued_generation_ids.add(generation_item_id)
        task = asyncio.create_task(self.execute_image(generation_item_id), name=f"grs-image-{generation_item_id}")
        self.image_tasks.add(task)

        def _release(done: asyncio.Task) -> None:
            self.image_tasks.discard(done)
            self.queued_generation_ids.discard(generation_item_id)

        task.add_done_callback(_release)

    def _spawn_background_task(self, coro, *, name: str) -> asyncio.Task:
        # The event loop only keeps weak references to running tasks; hold one
        # so a fire-and-forget task cannot be garbage-collected mid-flight.
        task = asyncio.create_task(coro, name=name)
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)
        return task

    @staticmethod
    def references_available_locally(job: dict) -> bool:
        """Keep a shared-database worker from consuming another host's local files."""
        for raw in job.get("references") or []:
            value = str(raw or "").strip()
            if not value:
                continue
            path = Path(value)
            # PureWindowsPath also recognizes a D:\\... reference when this
            # worker is running in the Linux server container.
            if (path.is_absolute() or PureWindowsPath(value).is_absolute()) and not path.is_file():
                return False
        return True

    @staticmethod
    def created_at(job: dict) -> datetime | None:
        try:
            return datetime.fromisoformat(job["created_at"]).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            return None

    def reconnect_legacy_jobs(self, active_prompts: list[ComfyQueuePrompt]) -> None:
        candidates = [
            job for job in self.store.with_statuses(JobStatus.INTERRUPTED)
            if is_h3_workflow(job["mode"])
            and job.get("stage") == "应用已重启" and not job.get("comfy_prompt_id")
        ]
        prompts = [item for item in active_prompts if item.prompt and item.created_at]
        while candidates and prompts:
            matches = [
                (abs((created - prompt.created_at).total_seconds()), prompt, job)
                for prompt in prompts
                for job in candidates
                if job.get("prompt") == prompt.prompt
                and (created := self.created_at(job)) is not None
                and abs((created - prompt.created_at).total_seconds()) <= 15 * 60
            ]
            if not matches:
                return
            _, prompt, job = min(matches, key=lambda item: item[0])
            self.store.set_comfy_execution(job["id"], prompt.prompt_id, prompt.client_id, "generation")
            self.store.update(job["id"], stage="已重新连接视频服务队列")
            candidates.remove(job)
            prompts.remove(prompt)

    def _auto_requeue_lost_job(self, job_id: str) -> bool:
        count = self._auto_retries.get(job_id, 0)
        if count >= self.MAX_AUTO_RETRIES:
            self.store.update(
                job_id, status=JobStatus.INTERRUPTED,
                stage=f"已自动重试 {self.MAX_AUTO_RETRIES} 次仍未完成，请检查视频服务后手动重新提交",
            )
            return False
        self.store.update(job_id, status=JobStatus.INTERRUPTED, stage="视频服务任务已丢失，正在自动重新提交")
        if not self.store.retry_terminal(job_id):
            return False
        self._auto_retries[job_id] = count + 1
        self.store.update(job_id, stage=f"视频服务已恢复，正在自动重新提交（第 {count + 1} 次）")
        return True

    def recover(self) -> list[str]:
        active_prompts = self.comfy.active_prompts()
        active_jobs = self.store.with_statuses(JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.INTERRUPTED)
        supported_jobs = []
        for job in active_jobs:
            if is_local_comfy_job(job["mode"]):
                supported_jobs.append(job)
                continue
            if is_image_workflow(job["mode"]):
                continue
            # 云端视频任务不占 ComfyUI 队列，由 start() 里的 cloud_video 恢复逻辑
            # 按 generation_items 续轮询；不能按“本地工作流已下线”直接判失败。
            if is_cloud_video_workflow(job["mode"]):
                continue
            self.store.clear_comfy_execution(job["id"])
            self.store.update(
                job["id"], status=JobStatus.FAILED,
                stage="工作流已从当前工作台移除",
                error="该任务使用的旧工作流已下线，无法继续执行。",
            )
        if active_prompts is None:
            return [job["id"] for job in supported_jobs if job["status"] == JobStatus.QUEUED]

        self.reconnect_legacy_jobs(active_prompts)
        active_prompt_ids = {item.prompt_id for item in active_prompts}
        recovered: list[str] = []
        for snapshot in supported_jobs:
            job = self.store.get(snapshot["id"], include_references=True)
            if self.store.is_cancelled(job["id"]):
                continue
            if not self.references_available_locally(job):
                # Production and local workstations share MySQL, while video
                # reference snapshots remain on the host that created them.
                # Leave the task untouched so that host can claim it.
                continue
            if job["status"] == JobStatus.QUEUED:
                recovered.append(job["id"])
                continue
            if job["status"] not in {JobStatus.RUNNING.value, JobStatus.INTERRUPTED.value}:
                continue
            prompt_id = job.get("comfy_prompt_id")
            if not prompt_id:
                preparing = job["status"] == JobStatus.RUNNING.value and job["id"] in self.queued_job_ids
                if not preparing and self._auto_requeue_lost_job(job["id"]):
                    recovered.append(job["id"])
                continue
            state, _ = self.comfy.prompt_state(prompt_id, active_prompt_ids)
            if state in {"active", "completed"}:
                if job["status"] == JobStatus.INTERRUPTED.value:
                    self.store.update(job["id"], status=JobStatus.RUNNING, stage="正在恢复视频服务任务同步")
                recovered.append(job["id"])
            elif state == "failed":
                self.store.clear_comfy_execution(job["id"])
                self.store.update(job["id"], status=JobStatus.FAILED, stage="视频服务推理失败", error="视频服务已报告任务失败")
            elif state == "missing":
                self.store.clear_comfy_execution(job["id"])
                if self._auto_requeue_lost_job(job["id"]):
                    recovered.append(job["id"])
        return recovered

    async def run(self) -> None:
        while True:
            job_id = await self.queue.get()
            try:
                await self.execute(job_id)
            finally:
                self.queued_job_ids.discard(job_id)
                self.queue.task_done()
                self._jobs_since_free += 1
                await self.release_comfy_resources_if_idle()

    async def release_comfy_resources_if_idle(self) -> None:
        """Ask 视频服务 to unload models after the last local video job.

        Consecutive queued H3 jobs keep models loaded. Image/图片服务 jobs do not
        occupy 视频服务 VRAM and are ignored here. Skip `/free` while IndexTTS
        or another Comfy job holds `occupy_gpu`, so director2 H3/TTS cannot be
        unloaded mid-run by the generate-page worker.

        长批次防护：连续本地视频任务达到 COMFY_FREE_EVERY_N_JOBS 时，即使队列
        还有后续任务也尝试一次 `/free`。free_resources 自带「视频服务队列空闲
        才执行」护栏，批次中间调用不会伤到已提交的下一单；释放失败则保留计数
        下个任务结束后再试。
        """
        periodic = self._jobs_since_free >= COMFY_FREE_EVERY_N_JOBS
        if not periodic and (not self.queue.empty() or self.queued_job_ids):
            return
        jobs = await asyncio.to_thread(self.store.with_statuses, JobStatus.QUEUED, JobStatus.RUNNING)
        if any(is_local_comfy_job(job["mode"]) for job in jobs) and not periodic:
            return
        free = getattr(self.comfy, "free_resources", None)
        if not callable(free):
            return
        try:
            result = await asyncio.to_thread(idle_run, free)
        except Exception:
            return
        if periodic and result:
            self._jobs_since_free = 0

    async def execute(self, job_id: str) -> None:
        job = await asyncio.to_thread(self.store.get, job_id, include_references=True)
        if self.store.is_cancelled(job_id):
            return
        if not self.references_available_locally(job):
            return
        if job["status"] == JobStatus.QUEUED:
            claimed = await asyncio.to_thread(
                self.store.claim_generation,
                job["rounds"][-1]["generation_items"][0]["id"],
                stage="正在准备任务", progress=0,
            )
            if not claimed:
                return
            job = await asyncio.to_thread(self.store.get, job_id, include_references=True)
        elif job["status"] == JobStatus.INTERRUPTED and job.get("comfy_prompt_id"):
            await asyncio.to_thread(
                self.store.update, job_id, status=JobStatus.RUNNING, stage="正在恢复视频服务任务同步",
            )
            job = await asyncio.to_thread(self.store.get, job_id, include_references=True)
        if job["status"] != JobStatus.RUNNING:
            return

        item = job["rounds"][-1]["generation_items"][0]
        item_id = item["id"]
        refine_state = item.get("refine_state") or {}

        def update_stage(stage: str, progress: int | None = None) -> None:
            self.store.update(job_id, stage=stage, progress=progress)

        def on_submitted(prompt_id: str, client_id: str, phase: str) -> None:
            self.store.set_comfy_execution(job_id, prompt_id, client_id, phase)
            pending_state = getattr(self.comfy, "last_refine_state", None)
            if pending_state is not None:
                self.store.update_generation(item_id, refine_state=pending_state)
            if self.store.is_cancelled(job_id):
                self.comfy.stop_prompt(prompt_id)
                self.store.clear_comfy_execution(job_id)

        def save_partial_outputs(outputs: list[dict]) -> None:
            self.store.update(job_id, outputs=outputs)

        def is_cancelled() -> bool:
            return self.store.is_cancelled(job_id)

        try:
            def run_comfy():
                # Claim the card: IndexTTS /free first, then keep the lock until
                # this H3/Comfy job finishes so director2 TTS cannot start on VRAM.
                with occupy_gpu("comfy"):
                    if job.get("comfy_prompt_id"):
                        return self.comfy.resume(
                            JobMode(job["mode"]),
                            job["prompt"],
                            job["comfy_prompt_id"],
                            job.get("comfy_client_id"),
                            job.get("comfy_phase") or "generation",
                            job["outputs"],
                            update_stage,
                            on_submitted,
                            save_partial_outputs,
                            is_cancelled=is_cancelled,
                            options=job.get("options"),
                            refine_state=refine_state,
                        )
                    if refine_state.get("status") == "confirmed" and refine_state.get("workflow"):
                        return self.comfy.run_refine_continuation(
                            refine_state,
                            update_stage=update_stage,
                            on_submitted=on_submitted,
                            is_cancelled=is_cancelled,
                        )
                    return self.comfy.run(
                        JobMode(job["mode"]),
                        job["references"],
                        job["prompt"],
                        job["negative_prompt"],
                        job["image_size"],
                        job["options"],
                        update_stage,
                        on_submitted,
                        save_partial_outputs,
                        is_cancelled=is_cancelled,
                    )

            outputs = await asyncio.to_thread(run_comfy)
            if self.store.is_cancelled(job_id):
                return
            self.store.clear_comfy_execution(job_id)
            self._auto_retries.pop(job_id, None)
            pending_refine = getattr(self.comfy, "last_refine_state", None)
            if pending_refine is not None:
                self.store.update_generation(
                    item_id,
                    status=JobStatus.AWAITING_REFINE,
                    stage="一采预览待确认",
                    progress=90,
                    outputs=outputs,
                    refine_state=pending_refine,
                    clear_execution=True,
                )
                return
            self.store.update_generation(
                item_id,
                status=JobStatus.SUCCEEDED,
                stage="生成完成",
                progress=100,
                outputs=outputs,
                clear_refine_state=True,
                clear_execution=True,
                execution_elapsed_ms=self.comfy.last_execution_elapsed_ms,
            )
        except ComfyCancelled:
            if not self.store.is_cancelled(job_id):
                self.store.mark_cancelled(job_id)
            self.store.clear_comfy_execution(job_id)
        except ComfyUnavailable as error:
            if self.store.is_cancelled(job_id):
                self.store.clear_comfy_execution(job_id)
                return
            self.store.update(
                job_id,
                status=JobStatus.INTERRUPTED,
                stage="视频服务连接中断，恢复后将自动重新提交",
                error=str(error),
            )
        except Exception as error:
            if self.store.is_cancelled(job_id):
                self.store.clear_comfy_execution(job_id)
                return
            self.store.clear_comfy_execution(job_id)
            self.store.update(job_id, status=JobStatus.FAILED, stage="生成失败", error=str(error), execution_elapsed_ms=self.comfy.last_execution_elapsed_ms)

    async def execute_image(self, generation_item_id: str) -> None:
        if self._generation_cancelled(generation_item_id):
            return
        if self.resource_storage is None:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="图片执行器不可用", error="服务器未初始化资源存储。",
            )
            return
        async with self.image_semaphore:
            if self._generation_cancelled(generation_item_id):
                return
            context = self.store.generation_context(generation_item_id)
            mode = context["mode"]
            if self._is_openai_image_mode(mode):
                await self._execute_openai_image(generation_item_id, context)
                return
            if self.grs_provider is None:
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED,
                    stage="图片服务执行器不可用", error="服务器未初始化图片服务执行器。",
                )
                return
            if mode in COMPOSITE_IMAGE_MODES:
                # 复合图片工作流本身不在图片服务模型目录（mode 不是模型 key）；按其内部 provider_model 校验。
                provider_model = str(
                    (context.get("options") or {}).get("provider_model") or DEFAULT_COMPOSITE_PROVIDER_MODEL,
                )
                available, reason = self.grs_provider.availability()
                if available and not self.grs_provider.model_enabled(provider_model):
                    available, reason = False, "该生图模型已被管理员停用或不存在。"
            else:
                available, reason = self.grs_provider.availability(mode)
            if not available:
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED, stage="图片服务配置不可用", error=reason or "图片服务不可用",
                )
                return
            client = self.grs_provider.client()
            remote_task_id = context.get("remote_task_id")
            try:
                if not remote_task_id:
                    unclaimable = self._unclaimable_reference_error(context)
                    if unclaimable:
                        # reference_data_uris() only reads files under uploads_dir,
                        # so no shared-database host can ever submit these references;
                        # fail visibly instead of skipping the item at every boot.
                        if self._generation_cancelled(generation_item_id):
                            return
                        self.store.update_generation(
                            generation_item_id, status=JobStatus.FAILED,
                            stage="参考素材不可用", error=unclaimable,
                        )
                        return
                    if not self._generation_references_available_locally(context):
                        # Shared-database deployment: the reference files belong
                        # to the host that created the task; leave it queued so
                        # that host can claim and submit it.
                        return
                    if not await asyncio.to_thread(
                        self.store.claim_generation, generation_item_id,
                        stage="正在提交图片服务", progress=5,
                    ):
                        return

                    def reference_data_uris() -> list[str]:
                        uploads_root = settings.uploads_dir.resolve()
                        images: list[str] = []
                        for name in context["references"]:
                            path = Path(name).resolve()
                            if uploads_root not in path.parents or not path.is_file():
                                raise GrsError(f"参考图片不存在或超出上传目录: {path.name}")
                            images.append(GrsClient.data_uri(path))
                        return images

                    if mode in COMPOSITE_IMAGE_MODES:
                        # 复合图片工作流：本地预处理（遮罩/垫图）+ 指令模板 + 图片服务指令改图。
                        try:
                            remote_task_id = await asyncio.to_thread(
                                self._submit_composite_image, client, mode, context,
                            )
                        except CompositeImageError as error:
                            self.store.update_generation(
                                generation_item_id, status=JobStatus.FAILED,
                                stage="素材校验未通过", error=str(error),
                            )
                            return
                    else:
                        images = await asyncio.to_thread(reference_data_uris)
                        aspect_ratio, image_size = grs_request_size(mode, context["options"])
                        try:
                            remote_task_id = await asyncio.to_thread(
                                client.submit,
                                model=context["options"]["provider_model"], prompt=context["prompt"], images=images,
                                aspect_ratio=aspect_ratio, image_size=image_size,
                                quality=context["options"].get("quality"),
                            )
                        except GrsConnectionError as error:
                            if self._generation_cancelled(generation_item_id):
                                return
                            self.store.update_generation(
                                generation_item_id, status=JobStatus.FAILED,
                                stage="无法连接图片服务", error=str(error),
                            )
                            return
                        except Exception as error:
                            if self._generation_cancelled(generation_item_id):
                                return
                            self.store.update_generation(
                                generation_item_id, status=JobStatus.INTERRUPTED,
                                stage="图片服务提交结果不确定", error=with_grs_billing_caution(str(error)),
                            )
                            return
                    if self._generation_cancelled(generation_item_id):
                        return
                    self.store.update_generation(
                        generation_item_id, status=JobStatus.RUNNING, stage="图片服务已接单，等待生成",
                        progress=12, remote_task_id=remote_task_id, remote_status="submitted",
                    )
                if mode in COMPOSITE_IMAGE_MODES:
                    async def deliver(urls: list[str], remote_status: str) -> None:
                        await self._ingest_composite_image(client, generation_item_id, mode, context, urls, remote_status)
                    await self._poll_image(client, generation_item_id, remote_task_id, ingest=deliver)
                else:
                    await self._poll_image(client, generation_item_id, remote_task_id)
            except Exception as error:
                if self._generation_cancelled(generation_item_id) or self._generation_has_output(generation_item_id):
                    return
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED, stage="图片生成失败", error=str(error),
                )

    @staticmethod
    def _is_openai_image_mode(mode: str) -> bool:
        try:
            return workflow_for(mode).executor == "openai_image"
        except KeyError:
            return False

    @staticmethod
    def _openai_reference_files(context: dict) -> list[tuple[str, bytes]]:
        """读取本地参考图，交给客户端以 multipart 提交 /images/edits。"""
        uploads_root = settings.uploads_dir.resolve()
        files: list[tuple[str, bytes]] = []
        for raw in context.get("references") or []:
            value = str(raw or "").strip()
            if not value:
                continue
            path = Path(value).resolve()
            if uploads_root not in path.parents or not path.is_file():
                raise OpenAIImageError(f"参考图片不存在或超出上传目录: {path.name}")
            if path.stat().st_size > MAX_IMAGE_BYTES:
                raise OpenAIImageError(f"参考图超过 50 MB：{path.name}")
            files.append((path.name, path.read_bytes()))
        return files

    async def _execute_openai_image(self, generation_item_id: str, context: dict) -> None:
        """OpenAI 官方生图：同步提交 → 直接保存返回图片，无轮询。"""
        if self.openai_provider is None:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED,
                stage="OpenAI 生图执行器不可用", error="服务器未初始化 OpenAI 生图执行器。",
            )
            return
        mode = context["mode"]
        available, reason = self.openai_provider.availability(mode)
        if not available:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED,
                stage="OpenAI 生图配置不可用", error=reason or "OpenAI 生图不可用",
            )
            return
        unclaimable = self._unclaimable_reference_error(context)
        if unclaimable:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="参考素材不可用", error=unclaimable,
            )
            return
        if not self._generation_references_available_locally(context):
            return
        if not await asyncio.to_thread(
            self.store.claim_generation, generation_item_id,
            stage="正在提交 OpenAI 生图", progress=10,
        ):
            return
        options = context.get("options") or {}
        provider_model = str(options.get("provider_model") or "")
        client = self.openai_provider.client()
        try:
            references = await asyncio.to_thread(self._openai_reference_files, context)
            images = await asyncio.to_thread(
                client.generate,
                model=provider_model,
                prompt=context["prompt"],
                size=str(options.get("size") or "1024x1024"),
                quality=options.get("quality"),
                count=int(options.get("count") or 1),
                # DALL·E 需要显式要求 base64（默认有时返回临时 URL）；GPT Image 默认就是 base64。
                response_format="b64_json" if provider_model.lower().startswith("dall-e") else None,
                # 有参考图时客户端自动改走 multipart /images/edits。
                references=references or None,
            )
        except OpenAIImageConnectionError as error:
            if self._generation_cancelled(generation_item_id):
                return
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED,
                stage="无法连接 OpenAI 生图服务", error=str(error),
            )
            return
        except OpenAIImageUncertainError as error:
            if self._generation_cancelled(generation_item_id) or self._generation_has_output(generation_item_id):
                return
            self.store.update_generation(
                generation_item_id, status=JobStatus.INTERRUPTED,
                stage="OpenAI 生图结果不确定", error=str(error),
            )
            return
        except OpenAIImageTemporaryError as error:
            if self._generation_cancelled(generation_item_id):
                return
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED,
                stage="OpenAI 生图暂时不可用，可重新生成", error=str(error),
            )
            return
        except OpenAIImageError as error:
            if self._generation_cancelled(generation_item_id):
                return
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="OpenAI 生图失败", error=str(error),
            )
            return
        if self._generation_cancelled(generation_item_id):
            return
        try:
            outputs = await self._store_openai_outputs(images)
        except Exception as error:  # noqa: BLE001 — 下载成功后的本地存储失败统一报错
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="保存生成结果失败", error=str(error),
            )
            return
        if not outputs:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="OpenAI 生图失败", error="没有可保存的图片。",
            )
            return
        self.store.update_generation(
            generation_item_id, status=JobStatus.SUCCEEDED, stage="生成完成", progress=100,
            outputs=outputs, error="", remote_status="completed",
        )
        self._bind_director_recipe_image(generation_item_id)

    async def _store_openai_outputs(self, images: list[tuple[str, bytes]]) -> list[dict]:
        if self.resource_storage is None:
            raise OpenAIImageError("服务器未初始化资源存储。")
        outputs: list[dict] = []
        for index, (filename, content) in enumerate(images):
            stored = await asyncio.to_thread(self.resource_storage.store_bytes, "image", filename, content)
            output = {
                "kind": "image", "path": stored.key,
                "label": "生成图片" if len(images) == 1 else f"生成图片 {index + 1}",
                "delivery_status": "cloud" if self.resource_storage.persistent_outputs else "pending",
                "delivered_at": None,
            }
            cloud_url = resource_object_url(self.resource_storage, stored.key)
            if cloud_url:
                output["cloud_url"] = cloud_url
            outputs.append(output)
        return outputs

    def _generation_cancelled(self, generation_item_id: str) -> bool:
        try:
            item = self.store.get_generation(generation_item_id)
        except KeyError:
            return True
        return item["status"] == JobStatus.CANCELLED.value or bool(item.get("cancel_requested"))

    def _generation_has_output(self, generation_item_id: str) -> bool:
        try:
            item = self.store.get_generation(generation_item_id)
        except KeyError:
            return False
        return item.get("status") == JobStatus.SUCCEEDED.value or bool(item.get("outputs"))

    @staticmethod
    def _generation_references_available_locally(context: dict) -> bool:
        """Mirror reference_data_uris(): keep shared-DB hosts from claiming items whose uploads are elsewhere."""
        uploads_root = settings.uploads_dir.resolve()
        for raw in context.get("references") or []:
            value = str(raw or "").strip()
            if not value:
                continue
            path = Path(value).resolve()
            if uploads_root not in path.parents or not path.is_file():
                return False
        return True

    @staticmethod
    def _unclaimable_reference_error(context: dict) -> str | None:
        """Error message when no host can ever claim the item, else None.

        reference_data_uris() only reads files under uploads_dir, so references
        stored elsewhere fail submission on every host. A missing file under
        uploads_dir may still exist on the creating host, so such items stay
        queued for that host instead of failing here.
        """
        uploads_root = settings.uploads_dir.resolve()
        for raw in context.get("references") or []:
            value = str(raw or "").strip()
            if not value:
                continue
            path = Path(value).resolve()
            if uploads_root not in path.parents:
                return f"参考图片不存在或超出上传目录: {path.name}"
        return None

    def _bind_director_recipe_image(self, generation_item_id: str) -> None:
        from .director_jobs import bind_director_asset_image, job_asset_image_url

        try:
            context = self.store.generation_context(generation_item_id)
            job_id = str(context.get("job_id") or "")
            if not job_id:
                return
            job = self.store.get(job_id)
            image_url = job_asset_image_url(job, kind="image", resource_storage=self.resource_storage)
            if not image_url:
                return
            bind_director_asset_image(
                self.store,
                owner_user_id=str(context.get("owner_user_id") or ""),
                job_id=job_id,
                image_url=image_url,
            )
        except Exception:
            logger.exception("未能把定妆图地址写回导演工程")

    async def _ingest_image(
        self, client: GrsClient, generation_item_id: str, urls: list[str], remote_status: str,
    ) -> None:
        if self.resource_storage is None:
            raise GrsError("服务器未初始化资源存储。")
        last_error: Exception | None = None
        for url in urls:
            try:
                filename, content = await asyncio.to_thread(client.download_image, url)
            except Exception as error:
                last_error = error
                continue
            stored = await asyncio.to_thread(self.resource_storage.store_bytes, "image", filename, content)
            output = {
                "kind": "image", "path": stored.key, "label": "生成图片",
                "delivery_status": "cloud" if self.resource_storage.persistent_outputs else "pending",
                "delivered_at": None,
            }
            cloud_url = resource_object_url(self.resource_storage, stored.key)
            if cloud_url:
                output["cloud_url"] = cloud_url
            self.store.update_generation(
                generation_item_id, status=JobStatus.SUCCEEDED, stage="生成完成", progress=100,
                outputs=[output], error="", remote_status=remote_status,
            )
            self._bind_director_recipe_image(generation_item_id)
            self._spawn_background_task(self._refresh_grs_balance(), name="grs-balance-refresh")
            return
        if last_error is not None:
            raise last_error
        raise GrsError("图片服务未返回可下载的图片")

    # ------------------------------------------------------------------
    # 复合图片工作流（局部重绘 / 消除笔 / 扩图）：图片服务指令改图 + 本地合成
    # ------------------------------------------------------------------

    def _submit_composite_image(self, client: GrsClient, mode: str, context: dict) -> str:
        """复合工作流提交（线程内执行）：校验素材、构建指令并提交图片服务。"""
        _original, options, prompt, images = build_composite_inputs(settings.uploads_dir, mode, context)
        provider_model = str(options.get("provider_model") or DEFAULT_COMPOSITE_PROVIDER_MODEL)
        return client.submit(
            model=provider_model, prompt=prompt, images=images,
            aspect_ratio="auto", image_size=None,
        )

    async def _ingest_composite_image(
        self, client: GrsClient, generation_item_id: str, mode: str, context: dict,
        urls: list[str], remote_status: str,
    ) -> None:
        if self.resource_storage is None:
            raise GrsError("服务器未初始化资源存储。")
        last_error: Exception | None = None
        for url in urls:
            try:
                filename, content = await asyncio.to_thread(client.download_image, url)
            except Exception as error:  # noqa: BLE001
                last_error = error
                continue
            try:
                final_bytes = await asyncio.to_thread(
                    compose_final, settings.uploads_dir, mode, context, content,
                )
            except CompositeImageError as error:
                raise GrsError(str(error)) from error
            stored = await asyncio.to_thread(
                self.resource_storage.store_bytes, "image", f"{Path(filename).stem}.png", final_bytes,
            )
            output = {
                "kind": "image", "path": stored.key, "label": COMPOSITE_OUTPUT_LABELS[mode],
                "delivery_status": "cloud" if self.resource_storage.persistent_outputs else "pending",
                "delivered_at": None,
            }
            cloud_url = resource_object_url(self.resource_storage, stored.key)
            if cloud_url:
                output["cloud_url"] = cloud_url
            self.store.update_generation(
                generation_item_id, status=JobStatus.SUCCEEDED, stage="生成完成", progress=100,
                outputs=[output], error="", remote_status=remote_status,
            )
            self._bind_director_recipe_image(generation_item_id)
            self._spawn_background_task(self._refresh_grs_balance(), name="grs-balance-refresh")
            return
        if last_error is not None:
            raise last_error
        raise GrsError("图片服务未返回可下载的图片")

    async def _poll_image(
        self, client: GrsClient, generation_item_id: str, remote_task_id: str,
        *, ingest: Callable[[list[str], str], Awaitable[None]] | None = None,
    ) -> None:
        started = time.monotonic()
        delay = max(5, settings.grs_poll_interval_seconds)
        while time.monotonic() - started < settings.grs_timeout_seconds:
            if self._generation_cancelled(generation_item_id):
                return
            try:
                status, urls, message = await asyncio.to_thread(client.result, remote_task_id)
                delay = max(5, settings.grs_poll_interval_seconds)
            except GrsTemporaryError as error:
                delay = min(30, max(5, delay * 2))
                self.store.update_generation(
                    generation_item_id, stage=f"图片服务暂时不可用，{delay} 秒后重试", remote_status="temporary_error", error=str(error),
                )
                await asyncio.sleep(delay)
                continue
            elapsed = time.monotonic() - started
            progress = grs_image_progress(elapsed)
            self.store.update_generation(
                generation_item_id, stage="图片服务正在生成图片", progress=progress, remote_status=status,
            )
            terminal = status in SUCCESS_STATUSES or status in FAILED_STATUSES
            if terminal and urls:
                if self._generation_cancelled(generation_item_id):
                    return
                try:
                    if ingest is not None:
                        await ingest(urls, status)
                    else:
                        await self._ingest_image(client, generation_item_id, urls, status)
                    return
                except GrsTemporaryError as error:
                    delay = min(30, max(5, delay * 2))
                    self.store.update_generation(
                        generation_item_id, stage=f"图片服务下载暂时失败，{delay} 秒后重试",
                        remote_status="temporary_error", error=str(error),
                    )
                    await asyncio.sleep(delay)
                    continue
                except Exception:
                    if self._generation_has_output(generation_item_id):
                        return
                    if status in FAILED_STATUSES:
                        raise GrsError(GrsClient.format_failure(status, message)) from None
                    raise
            if status in FAILED_STATUSES:
                raise GrsError(GrsClient.format_failure(status, message))
            if status in SUCCESS_STATUSES:
                self.store.update_generation(
                    generation_item_id, stage="图片服务已完成，等待结果地址", progress=progress, remote_status=status,
                )
            await asyncio.sleep(delay)
        timeout_minutes = max(1, int(settings.grs_timeout_seconds) // 60)
        raise GrsError(f"图片服务生成超过 {timeout_minutes} 分钟，已停止轮询。")

    # ------------------------------------------------------------------
    # 云端视频模型执行器（executor=cloud_video）：提交 → 持久化 remote_task_id → 轮询 → 七牛落盘。
    # 不占 ComfyUI 串行队列与显卡，与本地视频任务并行，独立信号量限流。
    # ------------------------------------------------------------------

    def enqueue_cloud_video_generation(self, generation_item_id: str, *, recover: bool = False) -> None:
        if generation_item_id in self.queued_cloud_video_ids:
            if not recover and generation_item_id in self._recovering_cloud_video_ids:
                self._retry_cloud_video_ids.add(generation_item_id)
            return
        self.queued_cloud_video_ids.add(generation_item_id)
        if recover:
            self._recovering_cloud_video_ids.add(generation_item_id)
        task = asyncio.create_task(
            self._recover_cloud_video_once(generation_item_id) if recover else self.execute_cloud_video(generation_item_id),
            name=f"cloud-video-{generation_item_id}",
        )
        self.cloud_video_tasks.add(task)

        def _release(done: asyncio.Task) -> None:
            self.cloud_video_tasks.discard(done)
            self.queued_cloud_video_ids.discard(generation_item_id)
            self._recovering_cloud_video_ids.discard(generation_item_id)
            if generation_item_id in self._retry_cloud_video_ids:
                self._retry_cloud_video_ids.remove(generation_item_id)
                if not done.cancelled():
                    self.enqueue_cloud_video_generation(generation_item_id)

        task.add_done_callback(_release)

    @staticmethod
    def _cloud_video_reference_media(definition, context: dict) -> tuple[Path | None, Path | None, list[Path]]:
        """云端参考槽位映射：keyframes → references[0]=首帧、references[1]=尾帧（可选）；
        collection → 全部作为有序参考图透传（GRS R2V 等）；T2V 无参考。"""
        uploads_root = settings.uploads_dir.resolve()
        resolved: list[Path] = []
        for name in context.get("references") or []:
            value = str(name or "").strip()
            if not value:
                continue
            path = Path(value).resolve()
            if uploads_root not in path.parents or not path.is_file():
                raise CloudVideoError(f"参考图片不存在或超出上传目录: {path.name}")
            resolved.append(path)
        if definition.reference_mode == "keyframes" and resolved:
            return resolved[0], (resolved[1] if len(resolved) > 1 else None), []
        if definition.reference_mode == "collection" and resolved:
            return None, None, resolved
        return None, None, []

    @asynccontextmanager
    async def _cloud_video_guard(self, service: CloudVideoService, provider_key: str, model: str):
        """Use the historical process cap unless shared policy owns inflight."""
        legacy_cap_needed = getattr(service, "video_legacy_cap_needed", None)
        if not callable(legacy_cap_needed) or legacy_cap_needed(provider_key, model):
            async with self.cloud_video_semaphore:
                yield
            return
        yield

    async def _defer_cloud_video_capacity(
        self, generation_item_id: str, busy: ProviderLimitBusy, *, requeue: bool = False,
        service: CloudVideoService | None = None, provider_key: str = "", model: str = "",
    ) -> None:
        delay = max(0.25, float(busy.retry_after or 1.0))
        seconds = max(1, int(delay + 0.999))
        manager = None
        waiting_key = f"video:{generation_item_id}"
        wait_started: float | None = None
        if service is not None and provider_key:
            capacity = getattr(service, "video_capacity", None)
            manager = getattr(capacity, "limits", None)
            if manager is not None:
                try:
                    manager.set_waiting(provider_key, "video", model, waiting_key, True)
                    wait_started = time.monotonic()
                except Exception:  # noqa: BLE001 — metrics must not block retry
                    manager = None
        try:
            stage = f"等待供应商额度，{seconds} 秒后重试"
            if requeue:
                accepted = await asyncio.to_thread(
                    self.store.requeue_cloud_video_after_rejection,
                    generation_item_id, stage=stage, error=str(busy),
                )
                if not accepted:
                    return
            else:
                await asyncio.to_thread(
                    self.store.update_generation,
                    generation_item_id,
                    stage=stage,
                    progress=0,
                    error=str(busy),
                )
            await asyncio.sleep(delay)
        finally:
            if manager is not None and wait_started is not None:
                try:
                    manager.set_waiting(provider_key, "video", model, waiting_key, False)
                    manager.note_queue_wait(
                        provider_key, "video", model, max(0.0, time.monotonic() - wait_started),
                    )
                except Exception:  # noqa: BLE001 — metrics must not block retry
                    pass
        if not self._generation_cancelled(generation_item_id):
            self._retry_cloud_video_ids.add(generation_item_id)

    def _resolve_cloud_video_byok_key(self, generation_item_id: str, context: dict) -> str | None:
        """BYOK 任务的企业 Key 解析：按提交时快照的 billing_enterprise_id 取配置。

        快照为 byok 但 Key 已失效/被清空 → 任务直接失败并写明原因，
        不静默回退平台 Key（避免企业任务烧平台额度）。快照非 byok 返回 None
        表示走平台 Key 正常执行。
        """
        if str(context.get("billing_channel") or "") != "byok":
            return None
        from .enterprise_byok import default_service

        service = default_service()
        if service is None:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="云端视频执行器不可用",
                error="企业自有 Key 服务未初始化，无法执行该任务。",
            )
            return None
        try:
            config = service.require_active_for_enterprise(
                context.get("billing_enterprise_id"), "video",
            )
        except ValueError as error:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="企业自有 Key 不可用",
                error=str(error),
            )
            return None
        return str(config.get("api_key") or "")

    async def execute_cloud_video(self, generation_item_id: str) -> None:
        if self._generation_cancelled(generation_item_id):
            return
        try:
            service = CloudVideoService.instance()
        except CloudVideoError as error:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="云端视频执行器不可用", error=str(error),
            )
            return
        if self.resource_storage is None:
            self.store.update_generation(
                generation_item_id, status=JobStatus.FAILED, stage="云端视频执行器不可用",
                error="服务器未初始化资源存储。",
            )
            return
        context = self.store.generation_context(generation_item_id)
        mode = context["mode"]
        definition = workflow_for(mode)
        provider_key = definition.cloud_provider or ""
        model = cloud_model_for(mode, context.get("options") or {}) or definition.cloud_model or ""
        byok_api_key = self._resolve_cloud_video_byok_key(generation_item_id, context)
        if byok_api_key is None and str(context.get("billing_channel") or "") == "byok":
            return
        async with self._cloud_video_guard(service, provider_key, model):
            if self._generation_cancelled(generation_item_id):
                return
            remote_task_id = context.get("remote_task_id")
            if dashscope_profile_for_workflow(mode) and not remote_task_id:
                available, reason = service.workflow_availability(provider_key, mode, api_key=byok_api_key)
            else:
                available, reason = service.availability(provider_key, api_key=byok_api_key)
            if not available:
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED, stage="云端视频服务不可用",
                    error=reason or "云端视频服务不可用",
                )
                return
            try:
                if not remote_task_id:
                    unclaimable = self._unclaimable_reference_error(context)
                    if unclaimable:
                        if self._generation_cancelled(generation_item_id):
                            return
                        self.store.update_generation(
                            generation_item_id, status=JobStatus.FAILED,
                            stage="参考素材不可用", error=unclaimable,
                        )
                        return
                    if not self._generation_references_available_locally(context):
                        # 共享数据库部署：参考文件在创建任务的主机上，留给那台主机认领提交。
                        return
                    options = dict(context.get("options") or {})
                    first_frame, last_frame, reference_media = self._cloud_video_reference_media(definition, context)
                    submit_lease = None
                    acquire_submit = getattr(service, "acquire_video_submit", None)
                    if callable(acquire_submit):
                        try:
                            submit_lease = await asyncio.to_thread(
                                acquire_submit,
                                provider_key,
                                model,
                                client_ref=generation_item_id,
                            )
                        except ProviderLimitBusy as busy:
                            await self._defer_cloud_video_capacity(
                                generation_item_id, busy, service=service,
                                provider_key=provider_key, model=model,
                            )
                            return
                    if not await asyncio.to_thread(
                        self.store.claim_generation, generation_item_id,
                        stage="正在提交云端视频任务", progress=5,
                    ):
                        abort_submit = getattr(service, "abort_video_submit", None)
                        if submit_lease is not None and callable(abort_submit):
                            await asyncio.to_thread(
                                abort_submit,
                                submit_lease,
                                error="任务已被其他工作进程认领",
                            )
                        return
                    remote_task_id = await asyncio.to_thread(
                        service.submit_generation, provider_key,
                        model=model,
                        prompt=context["prompt"],
                        negative_prompt=str(context.get("negative_prompt") or "").strip() or None,
                        first_frame=first_frame, last_frame=last_frame,
                        references=reference_media,
                        options=options, client_ref=generation_item_id,
                        submit_lease=submit_lease,
                        api_key=byok_api_key,
                    )
                    if self._generation_cancelled(generation_item_id):
                        return
                    await asyncio.to_thread(
                        self.store.update_generation, generation_item_id,
                        status=JobStatus.RUNNING, stage="云端已接单，等待生成", progress=12,
                        remote_task_id=remote_task_id, remote_status="submitted",
                    )
                await self._poll_cloud_video(
                    service, provider_key, model, generation_item_id, remote_task_id,
                    api_key=byok_api_key,
                )
            except ProviderLimitBusy as busy:
                await self._defer_cloud_video_capacity(
                    generation_item_id, busy, service=service,
                    provider_key=provider_key, model=model, requeue=True,
                )
                return
            except CloudVideoRemoteTimeout as error:
                if self._generation_cancelled(generation_item_id):
                    return
                self.store.update_generation(
                    generation_item_id,
                    status=JobStatus.INTERRUPTED,
                    stage=CLOUD_VIDEO_RECOVERY_STAGE,
                    error=with_cloud_video_billing_caution(str(error)),
                )
            except CloudVideoUncertainSubmitError as error:
                if self._generation_cancelled(generation_item_id):
                    return
                self.store.update_generation(
                    generation_item_id, status=JobStatus.INTERRUPTED,
                    stage="云端提交结果不确定", error=with_cloud_video_billing_caution(str(error)),
                )
            except CloudVideoTemporaryError as error:
                if isinstance(error, CloudVideoConnectionError):
                    if self._generation_cancelled(generation_item_id):
                        return
                    self.store.update_generation(
                        generation_item_id, status=JobStatus.FAILED,
                        stage="无法连接云端视频服务", error=str(error),
                    )
                    return
                if error.status_code == 429 and not remote_task_id:
                    await self._defer_cloud_video_capacity(
                        generation_item_id,
                        ProviderLimitBusy(error.retry_after or 5.0, "供应商返回 HTTP 429"),
                        requeue=True, service=service,
                        provider_key=provider_key, model=model,
                    )
                    return
                if self._generation_cancelled(generation_item_id):
                    return
                self.store.update_generation(
                    generation_item_id, status=JobStatus.INTERRUPTED,
                    stage="云端提交结果不确定", error=with_cloud_video_billing_caution(str(error)),
                )
            except CloudVideoError as error:
                if self._generation_cancelled(generation_item_id) or self._generation_has_output(generation_item_id):
                    return
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED,
                    stage="云端视频生成失败", error=str(error),
                )
            except Exception as error:
                if self._generation_cancelled(generation_item_id) or self._generation_has_output(generation_item_id):
                    return
                logger.exception("云端视频任务执行失败 %s", generation_item_id)
                self.store.update_generation(
                    generation_item_id, status=JobStatus.FAILED,
                    stage="云端视频执行异常", error=str(error)[:500],
                )

    async def _recover_cloud_video_once(self, generation_item_id: str) -> None:
        # Allow fresh submissions to proceed while detached tasks are queried.
        async with self.cloud_video_recovery_semaphore:
            try:
                context = await asyncio.to_thread(self.store.generation_context, generation_item_id)
                remote_task_id = context.get("remote_task_id")
                if not remote_task_id or context["stage"] != CLOUD_VIDEO_RECOVERY_STAGE:
                    return
                recovery_guard = {"recovering_remote_task_id": remote_task_id}
                finished_at = datetime.fromisoformat(context["finished_at"] or context["updated_at"])
                if finished_at.tzinfo is None:
                    finished_at = finished_at.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) - finished_at >= CLOUD_VIDEO_RECOVERY_WINDOW:
                    await asyncio.to_thread(
                        self.store.update_generation, generation_item_id,
                        stage="超过自动查询期限，待人工核对", **recovery_guard,
                    )
                    return
                if not await asyncio.to_thread(self.store.update_generation, generation_item_id, **recovery_guard):
                    return
                service = CloudVideoService.instance()
                mode = context["mode"]
                definition = workflow_for(mode)
                provider_key = definition.cloud_provider or ""
                model = cloud_model_for(mode, context.get("options") or {}) or definition.cloud_model or ""
                byok_api_key = self._resolve_cloud_video_byok_key(generation_item_id, context)
                if byok_api_key is None and str(context.get("billing_channel") or "") == "byok":
                    return
                snapshot = await asyncio.to_thread(
                    service.resume_snapshot, provider_key, remote_task_id, model=model,
                    client_ref=generation_item_id, api_key=byok_api_key,
                )
                if snapshot.status == "completed" and snapshot.video_urls:
                    await self._archive_cloud_video(
                        service, provider_key, generation_item_id, remote_task_id, snapshot, recovering=True,
                    )
                elif snapshot.status == "failed":
                    await asyncio.to_thread(
                        self.store.update_generation, generation_item_id, status=JobStatus.FAILED,
                        stage="云端视频生成失败", error=self._cloud_video_failure(snapshot),
                        remote_status=snapshot.remote_status or "failed", **recovery_guard,
                    )
            except (KeyError, ProviderLimitBusy):
                return
            except CloudVideoError as error:
                logger.info("后台暂未确认云端视频任务 %s: %s", generation_item_id, type(error).__name__)
            except Exception:
                logger.exception("后台恢复云端视频任务失败 %s", generation_item_id)

    @staticmethod
    def _cloud_video_failure(snapshot: CloudTaskSnapshot) -> str:
        return f"云端视频生成失败：{snapshot.message or snapshot.remote_status or '未知原因'}"

    async def _archive_cloud_video(
        self, service: CloudVideoService, provider_key: str, generation_item_id: str,
        remote_task_id: str, snapshot: CloudTaskSnapshot, *, recovering: bool = False,
    ) -> None:
        recovery_guard = {"recovering_remote_task_id": remote_task_id} if recovering else {}
        remote_status = snapshot.remote_status or "completed"
        if self._generation_cancelled(generation_item_id):
            return
        if not recovering:
            await asyncio.to_thread(
                self.store.update_generation, generation_item_id,
                stage="正在下载成片并上传云存储", progress=92, remote_status=remote_status,
            )
        filename = f"{provider_key}_{remote_task_id.replace(':', '-')}.mp4"
        async with self.cloud_video_archive_semaphore:
            output = await asyncio.to_thread(
                service.download_and_store, snapshot.video_urls,
                prefix=f"cloud_video/{provider_key}", filename=filename,
            )
        updated = await asyncio.to_thread(
            self.store.update_generation, generation_item_id,
            status=JobStatus.SUCCEEDED, stage="生成完成", progress=100,
            outputs=[output], error="", remote_status=remote_status, **recovery_guard,
        )
        if recovering and not updated and service.resource_storage is not None:
            try:
                await asyncio.to_thread(service.resource_storage.delete, output["path"])
            except Exception:
                logger.warning("已取消或重试的云端视频暂存清理失败 %s", generation_item_id, exc_info=True)

    async def _poll_cloud_video(
        self, service: CloudVideoService, provider_key: str, model: str,
        generation_item_id: str, remote_task_id: str, *, api_key: str | None = None,
    ) -> None:
        started = time.monotonic()
        deadline = started + CLOUD_VIDEO_TIMEOUT_SECONDS
        interval_for = getattr(service, "video_poll_interval", None)
        delay = interval_for(provider_key, model) if interval_for else 6.0
        while True:
            if self._generation_cancelled(generation_item_id):
                return
            if time.monotonic() >= deadline:
                defer_task = getattr(service, "defer_video_task", None)
                if callable(defer_task):
                    await asyncio.to_thread(
                        defer_task, provider_key, model, remote_task_id, error="云端视频任务轮询超时",
                    )
                raise CloudVideoRemoteTimeout(
                    f"云端视频生成超过 {CLOUD_VIDEO_TIMEOUT_SECONDS // 60} 分钟，远端任务 ID {remote_task_id}",
                    remote_task_id=remote_task_id,
                )
            try:
                snapshot = await asyncio.to_thread(
                    service.resume_snapshot,
                    provider_key,
                    remote_task_id,
                    model=model,
                    client_ref=generation_item_id,
                    api_key=api_key,
                )
                delay = interval_for(provider_key, model) if interval_for else 6.0
            except ProviderLimitBusy as busy:
                delay = max(0.25, float(busy.retry_after or 1.0))
                self.store.update_generation(
                    generation_item_id,
                    stage=f"等待供应商轮询额度，{int(delay + 0.999)} 秒后重试",
                    remote_status="capacity_wait",
                )
                await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                continue
            except CloudVideoTemporaryError as error:
                delay = max(min(30.0, max(6.0, delay * 2)), error.retry_after or 0.0)
                self.store.update_generation(
                    generation_item_id, stage=f"云端视频服务暂时不可用，{int(delay)} 秒后重试",
                    remote_status="temporary_error", error=str(error),
                )
                await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                continue
            elapsed = time.monotonic() - started
            if snapshot.status == "completed" and snapshot.video_urls:
                await self._archive_cloud_video(
                    service, provider_key, generation_item_id, remote_task_id, snapshot,
                )
                return
            if snapshot.status == "failed":
                raise CloudVideoError(self._cloud_video_failure(snapshot))
            self.store.update_generation(
                generation_item_id, stage="云端正在生成视频", progress=cloud_video_progress(elapsed),
                remote_status=snapshot.remote_status or "processing",
            )
            await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))

    async def _refresh_grs_balance(self) -> None:
        if self.grs_provider is None:
            return
        try:
            await asyncio.to_thread(self.grs_provider.refresh_balance_snapshot)
        except Exception:
            return
