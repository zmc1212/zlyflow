import { Button, Divider, Progress, Select, Switch } from "antd";
import { Download, FileJson, FolderSearch } from "lucide-react";
import type { ExportJob } from "./api";
import type { EditDocument } from "./model";

type ExportPanelProps = {
    doc: EditDocument;
    exportDir?: string;
    quality: number;
    setQuality: (value: number) => void;
    format: string;
    setFormat: (value: string) => void;
    includeMedia: boolean;
    setIncludeMedia: (value: boolean) => void;
    exportBusy: boolean;
    bundleBusy: boolean;
    job: ExportJob | null;
    jobError: string;
    saveError: string;
    startExport: () => void;
    bundle: () => void;
    downloadJson: () => void;
    revealPath?: (path: string) => void | Promise<void>;
    openPath?: (path: string) => void | Promise<void>;
};

// 导出面板内容：MP4 成片导出与工程交换导出；请求与轮询仍由 EditWorkspace 的回调驱动。
export default function ExportPanel({ doc, exportDir, quality, setQuality, format, setFormat, includeMedia, setIncludeMedia, exportBusy, bundleBusy, job, jobError, saveError, startExport, bundle, downloadJson, revealPath, openPath }: ExportPanelProps) {
    const busyJob = !!job && ["queued", "running"].includes(job.status);
    return (<>
        <div className="se-export-section">
            <h3>导出成片</h3>
            <p>按当前剪辑生成 MP4，包含文字、画面调整与混音。</p>
            {exportDir && (<p className="se-export-path">
                保存到：
                <span title={exportDir}>{exportDir}</span>
            </p>)}
            <Select aria-label="导出画质" value={quality} options={[
                { value: 1080, label: "高清 1080P" },
                { value: 720, label: "标准 720P" }
            ]} onChange={setQuality}/>
            <Button type="primary" block icon={<Download size={15}/>} loading={exportBusy} disabled={!doc.clips.length || busyJob || !!saveError} onClick={() => void startExport()}>
                {busyJob ? "正在导出成片" : "导出 MP4"}
            </Button>
            {job && (<div className="se-export-progress">
                <Progress size="small" percent={job.progress} status={job.status === "failed"
                ? "exception"
                : job.status === "completed"
                    ? "success"
                    : "active"}/>
                <span role="status">
                    {job.status === "queued"
                ? "排队中"
                : job.status === "running"
                    ? "正在合成，请稍候…"
                    : job.status === "completed"
                        ? "成片已就绪"
                        : job.error_message || "导出失败，请重试"}
                </span>
                {job.result_url && (<Button block href={job.result_url} target="_blank" rel="noopener noreferrer" icon={<Download size={13}/>}>
                    打开 / 下载成片
                </Button>)}
                {job.status === "completed" &&
            job.output_path && (<div className="se-export-path">
                    <span title={job.output_path}>
                        {job.output_path}
                    </span>
                    <div className="se-inline-actions">
                        {revealPath && (<Button size="small" icon={<FolderSearch size={12}/>} onClick={() => void revealPath(job.output_path!)}>
                            所在文件夹
                        </Button>)}
                        {openPath && (<Button size="small" onClick={() => void openPath(job.output_path!)}>
                            播放成片
                        </Button>)}
                    </div>
                </div>)}
                {jobError && (<p role="alert">连接暂时失败，正在重试：{jobError}</p>)}
            </div>)}
        </div>
        <Divider />
        <div className="se-export-section">
            <h3>导出剪辑工程</h3>
            <p>带到后期软件继续编辑。</p>
            <Select aria-label="工程导出格式" value={format} options={[
                { value: "xml", label: "XML · Premiere / 达芬奇" },
                { value: "jianying", label: "剪映基础草稿（实验）" },
                { value: "otio", label: "OTIO · OpenTimelineIO" },
                { value: "json", label: "JSON · 完整工作台工程" }
            ]} onChange={setFormat}/>
            <div className="se-property-switch">
                <span>打包已使用素材</span>
                <Switch aria-label="打包已使用素材" checked={includeMedia} onChange={setIncludeMedia}/>
            </div>
            <Button block icon={<Download size={14}/>} loading={bundleBusy} disabled={!doc.clips.length} onClick={() => void bundle()}>
                导出工程{includeMedia ? "与素材" : ""}
            </Button>
            <p className="se-help">
                工程交换保留基础剪辑，文字与特效在后期软件中调整。剪映草稿兼容性取决于客户端版本。ZIP
                同时包含完整 JSON。
            </p>
            <Button type="text" block icon={<FileJson size={14}/>} onClick={() => downloadJson()}>
                下载 JSON 备份
            </Button>
        </div>
    </>);
}
