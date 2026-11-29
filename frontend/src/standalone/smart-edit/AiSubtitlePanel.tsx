import { Alert, Button, Popconfirm, Progress, Spin, Tag } from "antd";
import { Captions, RefreshCw, Settings2 } from "lucide-react";
import type { EditingAction, MediaTranscript } from "./api";

const stamp = (seconds?: number) => {
    const total = Math.max(0, Math.round(seconds || 0));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
};
const TRANSCRIPT_STATUS_LABELS: Record<string, string> = {
    missing: "尚未转写",
    queued: "排队中",
    running: "转写中",
    succeeded: "已转写",
    partial: "部分完成",
    empty: "未识别到语音",
    failed: "失败",
    skipped: "已跳过"
};
const transcriptTagColor = (status: string) => status === "succeeded"
    ? "green"
    : status === "partial"
        ? "gold"
        : status === "failed"
            ? "red"
            : status === "queued" || status === "running"
                ? "processing"
                : "default";

type AiSubtitlePanelProps = {
    transcript: MediaTranscript | null;
    transcriptLoading: boolean;
    transcriptBusy: boolean;
    subtitleBusy: boolean;
    transcriptError: string;
    asrAvailable: boolean;
    asrReason?: string;
    onOpenSettings?: () => void;
    onReloadTranscript: () => void;
    onStartTranscript: (force?: boolean) => void;
    onGenerateSubtitles: () => void;
    onConfirmSubtitles: () => void;
    subtitleAction: EditingAction | null;
    onViewSubtitles: () => void;
};

// AI 字幕面板内容：转写状态、分素材明细与字幕方案确认；请求时机由 EditWorkspace 的回调保持不变。
export default function AiSubtitlePanel({ transcript, transcriptLoading, transcriptBusy, subtitleBusy, transcriptError, asrAvailable, asrReason, onOpenSettings, onReloadTranscript, onStartTranscript, onGenerateSubtitles, onConfirmSubtitles, subtitleAction, onViewSubtitles }: AiSubtitlePanelProps) {
    return (<>
        <p className="se-help">
            提取时间线上的对白音轨并转成文字，再一键铺成字幕。只上传音频，不修改原素材。
        </p>
        {!asrAvailable && (<>
            <Alert type="warning" showIcon title="语音转写尚未配置" description={asrReason ||
                "请先在本机设置中填写 OpenAI 兼容服务地址、API Key 与转写模型。"}/>
            {onOpenSettings && (<Button block size="small" icon={<Settings2 size={13}/>} onClick={onOpenSettings}>
                打开本机设置
            </Button>)}
        </>)}
        {transcriptError && (<>
            <Alert type="error" showIcon title="转写状态读取失败" description={transcriptError}/>
            <Button block size="small" onClick={() => void onReloadTranscript()}>
                重试
            </Button>
        </>)}
        {transcriptLoading && !transcript ? (<div className="se-ai-loading">
            <Spin description="正在读取转写结果…"/>
        </div>) : transcript ? (<>
            <div className="se-ai-status">
                <span>转写状态</span>
                <Tag color={transcriptTagColor(transcript.status)}>
                    {TRANSCRIPT_STATUS_LABELS[transcript.status] ||
                "状态已更新"}
                </Tag>
            </div>
            {["queued", "running"].includes(transcript.status) && (<div className="se-export-progress">
                <Progress percent={transcript.progress} size="small" status="active"/>
                <span role="status">
                    {transcript.message || "正在转写音频…"}
                </span>
            </div>)}
            {transcript.message &&
            !["queued", "running"].includes(transcript.status) && (<p className="se-help" role="status">
                    {transcript.message}
                </p>)}
            {transcript.stale && (<Alert type="warning" showIcon title="时间线已变化" description="音轨转写结果与当前时间线不一致，请重新转写后再生成字幕。"/>)}
            {transcript.summary && (<div className="se-transcript-summary">
                <span>
                    {transcript.summary.transcribed_count}/
                    {transcript.summary.media_count} 个素材
                </span>
                <span>{transcript.summary.segment_count} 段语音</span>
                <span>
                    {Math.round(transcript.summary.audio_seconds)}s 音频
                </span>
            </div>)}
            {!!transcript.items?.length && (<div className="se-transcript-list">
                {transcript.items.map((item) => (<div className="se-transcript-item" key={item.asset_id}>
                    <div className="se-transcript-head">
                        <strong title={item.name}>{item.name}</strong>
                        <Tag color={transcriptTagColor(item.status)}>
                            {TRANSCRIPT_STATUS_LABELS[item.status] ||
                        "状态已更新"}
                        </Tag>
                    </div>
                    <small>
                        {item.segment_count} 段 ·{" "}
                        {item.audio_seconds.toFixed(1)}s
                    </small>
                    {item.error && (<span className="se-transcript-error">
                        {item.error}
                    </span>)}
                    {item.segments.length > 0 && (<p>
                        {item.segments
                    .slice(0, 3)
                    .map((segment) => segment.text)
                    .join(" / ")}
                        {item.segments.length > 3 ? " …" : ""}
                    </p>)}
                </div>))}
            </div>)}
            <div className="se-ai-actions">
                {["succeeded", "partial"].includes(transcript.status) ? (<>
                    <Button type="primary" block icon={<Captions size={15}/>} loading={subtitleBusy} disabled={!!transcript.stale || !!transcriptError} onClick={() => void onGenerateSubtitles()}>
                        生成字幕
                    </Button>
                    <Popconfirm title="重新转写音频？" description="已有转写结果会被替换。" okText="重新转写" cancelText="取消" onConfirm={() => void onStartTranscript(true)}>
                        <Button block icon={<RefreshCw size={14}/>} loading={transcriptBusy} disabled={!asrAvailable}>
                            重新转写
                        </Button>
                    </Popconfirm>
                </>) : (<Button type="primary" block icon={<Captions size={15}/>} loading={transcriptBusy ||
                    ["queued", "running"].includes(transcript.status)} disabled={!asrAvailable ||
                    ["queued", "running"].includes(transcript.status)} onClick={() => void onStartTranscript(["failed", "empty"].includes(transcript.status))}>
                        {["queued", "running"].includes(transcript.status)
                    ? "正在转写音频"
                    : transcript.status === "failed"
                        ? "重试转写"
                        : "转写音频"}
                    </Button>)}
            </div>
            {subtitleAction && (<div className="se-action-card">
                <div className="se-action-head">
                    <strong>
                        {subtitleAction.status === "succeeded"
                    ? "字幕已写入"
                    : "字幕预览"}
                    </strong>
                    <Tag color={subtitleAction.status === "succeeded"
                    ? "green"
                    : "blue"}>
                        {subtitleAction.status === "succeeded"
                    ? "已写入"
                    : "待确认"}
                    </Tag>
                </div>
                <p>
                    将添加 {subtitleAction.count} 条
                    {subtitleAction.skipped_count
                    ? ` · 跳过 ${subtitleAction.skipped_count} 条`
                    : ""}
                    {subtitleAction.replaced_count
                    ? ` · 替换 ${subtitleAction.replaced_count} 条旧字幕`
                    : ""}
                    {subtitleAction.inaudible_count
                    ? ` · ${subtitleAction.inaudible_count} 条听不清`
                    : ""}
                </p>
                {!!subtitleAction.items.length && (<div className="se-action-items">
                    {subtitleAction.items
                .slice(0, 10)
                .map((item, index) => (<div key={`${item.segment_id || item.asset_id}-${index}`}>
                        <span>{stamp(item.start)}</span>
                        <span title={item.name}>{item.name}</span>
                    </div>))}
                </div>)}
                {subtitleAction.status === "pending" ? (<Button type="primary" block loading={subtitleBusy} disabled={!subtitleAction.count} onClick={() => void onConfirmSubtitles()}>
                    写入时间线
                </Button>) : (<Button block onClick={onViewSubtitles}>
                    查看字幕片段
                </Button>)}
            </div>)}
        </>) : (<Button type="primary" block icon={<Captions size={15}/>} loading={transcriptBusy} disabled={!asrAvailable} onClick={() => void onStartTranscript()}>
            转写音频
        </Button>)}
        <p className="se-help">
            转写按音频时长计费。生成字幕会替换上一次由 AI
            生成的字幕，手动添加的文字不会改动。
        </p>
    </>);
}
