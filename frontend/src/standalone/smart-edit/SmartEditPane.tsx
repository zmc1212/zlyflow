import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Checkbox, Dropdown, Input, Modal, Popconfirm, Spin, Tooltip, message } from "antd";
import { ArrowLeft, Captions, Clapperboard, Download, FolderOpen, HardDrive, Image as ImageIcon, Save, Settings2, Sparkles, Type, Upload } from "lucide-react";
import { ApiRequestError } from "../../api";
import { errorText } from "../../drama/api";
import ThemeToggle from "../../components/ThemeToggle";
import { confirmEditingAction, downloadBlob, exportBundle, exportMp4, importLocalMedia, previewEditingAction, readEdit, readExport, readTranscript, saveEdit, startTranscript, type EditingAction, type EditSnapshot, type ExportJob, type MediaTranscript } from "./api";
import { EFFECTS, blankDocument, duplicateClip, endOf, frame, laneClips, makeClip, moveClip, packLane, parseDocument, patchClip, reorderClip, roughCut, splitClip, type EditAsset, type EditClip, type EditDocument } from "./model";
import Preview from "./Preview";
import Timeline from "./Timeline";
import Inspector from "./Inspector";
import MediaPanel from "./MediaPanel";
import AiSubtitlePanel from "./AiSubtitlePanel";
import ExportPanel from "./ExportPanel";
import SettingsPanel from "./SettingsPanel";
import "./smart-edit.css";
type Panel = "media" | "effects" | "ai" | "text" | "settings" | "export";
type Props = {
    csrfToken: string;
    projectId: string;
    projectName?: string;
    onBack?: () => void;
    onOpenSettings?: () => void;
    exportDir?: string;
    asrAvailable?: boolean;
    asrReason?: string;
    pickMedia?: (kind: "file" | "folder") => Promise<string | string[] | null>;
    revealPath?: (path: string) => void | Promise<void>;
    openPath?: (path: string) => void | Promise<void>;
};
export default function SmartEditPane(props: Props) {
    return <EditWorkspace key={props.projectId} {...props}/>;
}
function EditWorkspace({ csrfToken, projectId, projectName, onBack, onOpenSettings, exportDir, asrAvailable = true, asrReason, pickMedia, revealPath, openPath }: Props) {
    const sequence = "main";
    const commandLock = useRef(false);
    const [commandBusy, setCommandBusy] = useState(false);
    const [doc, setDoc] = useState<EditDocument>(blankDocument), [loading, setLoading] = useState(true), [loadError, setLoadError] = useState("");
    const [panel, setPanel] = useState<Panel>("media"), [filter, setFilter] = useState("all"), [search, setSearch] = useState("");
    const [selected, setSelected] = useState(""), [time, setTime] = useState(0), [playing, setPlaying] = useState(false);
    const [thumbnails, setThumbnails] = useState<Record<string, string>>({});
    const [thumbnailFailed, setThumbnailFailed] = useState<Record<string, boolean>>({});
    const [saveState, setSaveState] = useState("已保存"), [saveError, setSaveError] = useState(""), [localOpen, setLocalOpen] = useState(false), [localPath, setLocalPath] = useState(""), [localRecursive, setLocalRecursive] = useState(false), [localBusy, setLocalBusy] = useState(false);
    const [bundleBusy, setBundleBusy] = useState(false), [exportBusy, setExportBusy] = useState(false), [quality, setQuality] = useState(1080), [format, setFormat] = useState("xml"), [includeMedia, setIncludeMedia] = useState(true);
    const [job, setJob] = useState<ExportJob | null>(null), [jobError, setJobError] = useState(""), [recovery, setRecovery] = useState<EditDocument | null>(null);
    const [transcript, setTranscript] = useState<MediaTranscript | null>(null), [transcriptLoading, setTranscriptLoading] = useState(false), [transcriptBusy, setTranscriptBusy] = useState(false), [transcriptError, setTranscriptError] = useState(""), [subtitleAction, setSubtitleAction] = useState<EditingAction | null>(null), [subtitleBusy, setSubtitleBusy] = useState(false);
    const docRef = useRef(doc), revision = useRef(0), dirty = useRef(false), ready = useRef(false), mounted = useRef(true), conflict = useRef(false);
    const saving = useRef<Promise<void> | null>(null), recoveryKey = useRef("");
    const history = useRef({
        past: [] as EditDocument[],
        future: [] as EditDocument[]
    });
    const projectInput = useRef<HTMLInputElement>(null), workspace = useRef<HTMLDivElement>(null);
    const saveLatest = useCallback(async () => {
        if (saving.current)
            return saving.current;
        if (!ready.current || !dirty.current || conflict.current)
            return;
        const run = async () => {
            while (dirty.current && !conflict.current) {
                const snapshot = docRef.current;
                if (mounted.current) {
                    setSaveState("保存中…");
                    setSaveError("");
                }
                try {
                    const response = await saveEdit(csrfToken, projectId, sequence, revision.current, snapshot);
                    revision.current = response.revision;
                    dirty.current = docRef.current !== snapshot;
                    if (dirty.current) {
                        try {
                            sessionStorage.setItem(recoveryKey.current, JSON.stringify({
                                revision: revision.current,
                                document: docRef.current
                            }));
                        }
                        catch {
                            /* cloud save still works */
                        }
                    }
                    else
                        sessionStorage.removeItem(recoveryKey.current);
                    if (mounted.current)
                        setSaveState(dirty.current ? "待保存" : "已保存");
                }
                catch (error) {
                    if (error instanceof ApiRequestError && error.status === 409)
                        conflict.current = true;
                    if (mounted.current) {
                        setSaveState("保存失败");
                        setSaveError(errorText(error));
                    }
                    throw error;
                }
            }
        };
        saving.current = run().finally(() => {
            saving.current = null;
        });
        return saving.current;
    }, [csrfToken, projectId, sequence]);
    const commit = useCallback((change: EditDocument | ((current: EditDocument) => EditDocument), record = true) => {
        if (!ready.current || conflict.current || commandLock.current)
            return;
        try {
            const previous = docRef.current, next = typeof change === "function" ? change(previous) : change;
            if (next === previous)
                return;
            if (next.clips.length > 200 ||
                next.assets.length > 300 ||
                endOf(next) > 1800)
                throw new Error("单个工程最多 300 个素材、200 个片段、30 分钟");
            if (record) {
                history.current.past = [...history.current.past.slice(-59), previous];
                history.current.future = [];
            }
            if (record)
                setPlaying(false);
            docRef.current = next;
            dirty.current = true;
            setDoc(next);
            setSaveState("待保存");
            try {
                sessionStorage.setItem(recoveryKey.current, JSON.stringify({ revision: revision.current, document: next }));
            }
            catch {
                /* save failure is shown separately */
            }
        }
        catch (error) {
            message.warning(errorText(error));
        }
    }, []);
    const load = useCallback(async () => {
        setLoading(true);
        setLoadError("");
        ready.current = false;
        try {
            const snapshot = await readEdit(projectId, sequence);
            if (!mounted.current)
                return;
            let document = snapshot.document;
            recoveryKey.current = `zly-edit-recovery:${snapshot.draft_key}`;
            try {
                const local = JSON.parse(sessionStorage.getItem(recoveryKey.current) || "null");
                if (local?.document) {
                    const parsed = parseDocument(JSON.stringify(local.document));
                    if (local.revision === snapshot.revision) {
                        document = parsed;
                        dirty.current = true;
                        message.info("已恢复尚未保存的浏览器草稿");
                    }
                    else
                        setRecovery(parsed);
                }
            }
            catch {
                /* ignore invalid local recovery, preserve remote version */
            }
            revision.current = snapshot.revision;
            docRef.current = document;
            setDoc(document);
            ready.current = true;
            conflict.current = false;
            setSaveError("");
            history.current = { past: [], future: [] };
            setSaveState(dirty.current ? "待保存" : "已保存");
            setSelected("");
            setTime(0);
            const savedJob = sessionStorage.getItem(`${recoveryKey.current}:export`);
            if (savedJob)
                void readExport(projectId, savedJob)
                    .then((value) => {
                    if (mounted.current)
                        setJob(value);
                })
                    .catch(() => undefined);
            ;
        }
        catch (error) {
            if (mounted.current)
                setLoadError(errorText(error));
        }
        finally {
            if (mounted.current)
                setLoading(false);
        }
    }, [projectId, sequence, commit]);
    useEffect(() => {
        mounted.current = true;
        void load();
        const warn = (event: BeforeUnloadEvent) => {
            if (dirty.current) {
                event.preventDefault();
                event.returnValue = "";
            }
        };
        window.addEventListener("beforeunload", warn);
        return () => {
            mounted.current = false;
            window.removeEventListener("beforeunload", warn);
            void saveLatest().catch(() => undefined);
        };
    }, [load, saveLatest]);
    useEffect(() => {
        if (loading || !dirty.current || conflict.current)
            return;
        const timer = window.setTimeout(() => {
            void saveLatest().catch(() => undefined);
        }, 700);
        return () => window.clearTimeout(timer);
    }, [doc, loading, saveLatest]);
    const sequenceName = projectName || "本机工程";
    useEffect(() => {
        if (!playing)
            return;
        const start = performance.now(), initial = time, end = endOf(docRef.current);
        let animation = 0;
        const step = (now: number) => {
            const next = Math.min(end, initial + (now - start) / 1000);
            setTime(next);
            if (next < end)
                animation = requestAnimationFrame(step);
            else
                setPlaying(false);
        };
        animation = requestAnimationFrame(step);
        return () => cancelAnimationFrame(animation);
        // Playback clock restarts only on transport actions, not on every displayed frame.
    }, [playing]); // eslint-disable-line react-hooks/exhaustive-deps
    useEffect(() => {
        if (!job || !["queued", "running"].includes(job.status))
            return;
        let cancelled = false, timer = 0;
        const poll = async () => {
            try {
                const value = await readExport(projectId, job.id);
                if (cancelled)
                    return;
                setJob(value);
                setJobError("");
                if (["queued", "running"].includes(value.status))
                    timer = window.setTimeout(poll, 2000);
            }
            catch (error) {
                if (!cancelled) {
                    setJobError(errorText(error));
                    timer = window.setTimeout(poll, 6000);
                }
            }
        };
        timer = window.setTimeout(poll, 1000);
        return () => {
            cancelled = true;
            window.clearTimeout(timer);
        };
    }, [job?.id, job?.status, projectId]);
    const loadTranscript = useCallback(async () => {
        ;
        setTranscriptLoading(true);
        setTranscriptError("");
        try {
            setTranscript(await readTranscript(projectId, sequence));
        }
        catch (error) {
            if (mounted.current)
                setTranscriptError(errorText(error));
        }
        finally {
            if (mounted.current)
                setTranscriptLoading(false);
        }
    }, [projectId, sequence]);
    useEffect(() => {
        if (panel === "ai")
            void loadTranscript();
    }, [panel, loadTranscript]);
    const transcriptState = transcript?.status;
    useEffect(() => {
        if (panel !== "ai" ||
            !transcriptState ||
            !["queued", "running"].includes(transcriptState))
            return;
        let cancelled = false;
        const timer = window.setInterval(() => {
            void readTranscript(projectId, sequence)
                .then((value) => {
                if (cancelled)
                    return;
                setTranscript(value);
                if (!["queued", "running"].includes(value.status)) {
                    window.clearInterval(timer);
                    if (value.status === "failed")
                        message.warning(value.message || "音频转写没有成功");
                }
            })
                .catch(() => undefined);
        }, 2000);
        return () => {
            cancelled = true;
            window.clearInterval(timer);
        };
    }, [panel, transcriptState, projectId, sequence]);
    function seek(next: number) {
        setPlaying(false);
        setTime(next);
    }
    function play(value: boolean) {
        if (value && time >= endOf(doc) - 0.001)
            setTime(0);
        setPlaying(value);
    }
    function undo(redo = false) {
        const from = redo ? history.current.future : history.current.past, to = redo ? history.current.past : history.current.future;
        const previous = from.pop();
        if (!previous)
            return;
        to.push(docRef.current);
        commit(previous, false);
        setPlaying(false);
    }
    function patch(values: Partial<EditClip>) {
        commit((current) => patchClip(current, selected, values));
    }
    function split() {
        const next = splitClip(docRef.current, selected, time);
        if (next === docRef.current)
            message.info("请将播放头移到所选片段内部再拆分");
        else
            commit(next);
    }
    function remove() {
        commit((current) => ({
            ...current,
            clips: current.clips.filter((c) => c.id !== selected)
        }));
        setSelected("");
    }
    function add(asset: EditAsset, at?: number) {
        const current = docRef.current;
        const clip = makeClip(current, asset, at ??
            (asset.kind === "audio"
                ? time
                : Math.max(0, ...laneClips(current, "video").map((c) => c.start + c.duration))));
        commit({ ...current, clips: [...current.clips, clip] });
        setSelected(clip.id);
        seek(clip.start);
    }
    function addText(preset = "default") {
        const clip = makeClip(docRef.current, undefined, time, preset === "title" ? "title" : "text");
        if (preset === "title")
            Object.assign(clip, {
                text: "故事，从此刻开始",
                font_size: 110,
                y: -40,
                color: "#f5c451"
            });
        if (preset === "subtitle")
            Object.assign(clip, { text: "写下这一幕的对白", font_size: 56, y: 36 });
        commit((current) => ({ ...current, clips: [...current.clips, clip] }));
        setSelected(clip.id);
        seek(clip.start);
    }
    const probeAsset = useCallback((id: string, duration: number) => {
        const current = docRef.current, asset = current.assets.find((a) => a.id === id);
        if (!asset ||
            !Number.isFinite(duration) ||
            Math.abs(asset.duration - duration) < 0.01 ||
            duration < 1 / current.settings.fps)
            return;
        const fps = current.settings.fps;
        commit({
            ...current,
            assets: current.assets.map((a) => a.id === id ? { ...a, duration } : a),
            clips: current.clips.flatMap((c) => {
                if (c.asset_id !== id)
                    return [c];
                const available = Math.floor(((duration - c.in_point) / c.speed) * fps) / fps;
                if (available < 1 / fps)
                    return [];
                const length = Math.min(c.duration, available);
                return [
                    {
                        ...c,
                        duration: length,
                        fade_in: Math.min(c.fade_in, length / 2),
                        fade_out: Math.min(c.fade_out, length / 2)
                    }
                ];
            })
        }, false);
    }, [commit]);
    async function importLocalPaths(paths: string[], recursive: boolean) {
        setLocalBusy(true);
        const imported: EditAsset[] = [];
        const skipped: {
            name: string;
            error: string;
        }[] = [];
        try {
            for (const path of paths) {
                const result = await importLocalMedia(csrfToken, projectId, sequence, path, recursive);
                imported.push(...result.assets);
                skipped.push(...result.skipped);
            }
            if (!mounted.current)
                return false;
            const known = new Set(docRef.current.assets.map((asset) => asset.url));
            const fresh: EditAsset[] = [];
            for (const asset of imported) {
                if (known.has(asset.url))
                    continue;
                known.add(asset.url);
                fresh.push(asset);
            }
            if (fresh.length)
                commit((current) => ({
                    ...current,
                    assets: [...current.assets, ...fresh]
                }));
            if (skipped.length)
                message.warning(`已引用 ${fresh.length} 个，跳过 ${skipped.length} 个：${skipped[0].name}（${skipped[0].error}）`);
            else if (fresh.length)
                message.success(`已引用 ${fresh.length} 个本机素材`);
            else
                message.info("这些素材已经在素材库里");
            return true;
        }
        catch (error) {
            message.error(errorText(error));
            return false;
        }
        finally {
            if (mounted.current)
                setLocalBusy(false);
        }
    }
    async function importLocal() {
        const path = localPath.trim();
        if (!path) {
            message.warning("请输入本机文件或文件夹的绝对路径");
            return;
        }
        if (await importLocalPaths([path], localRecursive))
            setLocalOpen(false);
    }
    async function chooseLocal(kind: "file" | "folder") {
        if (!pickMedia) {
            setLocalOpen(true);
            return;
        }
        const picked = await pickMedia(kind);
        if (!picked)
            return;
        const paths = Array.isArray(picked) ? picked : [picked];
        if (paths.length)
            await importLocalPaths(paths, kind === "folder");
    }
    async function importProject(file?: File) {
        if (!file)
            return;
        if (file.size > 2 * 1024 * 1024) {
            message.error("工程文件不能超过 2 MB");
            return;
        }
        try {
            const document = parseDocument(await file.text());
            commit(document);
            setSelected("");
            seek(0);
            message.success("工程已导入，可撤销恢复原时间线");
        }
        catch (error) {
            message.error(errorText(error));
        }
    }
    function downloadJson(document = docRef.current) {
        downloadBlob(new Blob([JSON.stringify(document, null, 2)], {
            type: "application/json"
        }), `${document.name}.zly.json`);
    }
    async function startExport() {
        setExportBusy(true);
        setJobError("");
        try {
            await saveLatest();
            const result = await exportMp4(csrfToken, projectId, docRef.current, quality, exportDir || undefined);
            setJob(result);
            sessionStorage.setItem(`${recoveryKey.current}:export`, result.id);
        }
        catch (error) {
            message.error(errorText(error));
        }
        finally {
            setExportBusy(false);
        }
    }
    async function bundle() {
        setBundleBusy(true);
        try {
            const blob = await exportBundle(csrfToken, projectId, docRef.current, format, includeMedia);
            downloadBlob(blob, `${docRef.current.name}-${format}.zip`);
        }
        catch (error) {
            message.error(errorText(error));
        }
        finally {
            setBundleBusy(false);
        }
    }
    async function startTranscriptRun(force = false) {
        setTranscriptBusy(true);
        setTranscriptError("");
        setSubtitleAction(null);
        try {
            await saveLatest();
            const result = await startTranscript(csrfToken, projectId, sequence, force);
            if (mounted.current) {
                setTranscript(result);
                if (result.status === "failed")
                    message.warning(result.message || "音频转写没有成功");
                else if (result.status === "empty")
                    message.info(result.message || "时间线上还没有可转写的有声素材");
            }
        }
        catch (error) {
            message.error(errorText(error));
        }
        finally {
            if (mounted.current)
                setTranscriptBusy(false);
        }
    }
    async function generateSubtitles() {
        if (conflict.current) {
            message.warning("请先解决保存冲突，再生成字幕");
            return;
        }
        setSubtitleBusy(true);
        setSubtitleAction(null);
        try {
            await saveLatest();
            const result = await previewEditingAction(csrfToken, projectId, sequence, revision.current, undefined, "audio_subtitle");
            setSubtitleAction(result);
            if (!result.count)
                message.info("没有可添加的字幕");
        }
        catch (error) {
            message.error(errorText(error));
        }
        finally {
            setSubtitleBusy(false);
        }
    }
    function adoptSnapshot(snapshot: EditSnapshot) {
        const next = parseDocument(JSON.stringify(snapshot.document)), previous = docRef.current;
        history.current.past = [...history.current.past.slice(-59), previous];
        history.current.future = [];
        revision.current = snapshot.revision;
        docRef.current = next;
        dirty.current = false;
        conflict.current = false;
        sessionStorage.removeItem(recoveryKey.current);
        setDoc(next);
        setSaveState("已保存");
        setSaveError("");
        setPlaying(false);
        setSelected("");
    }
    async function confirmSubtitles() {
        if (!subtitleAction)
            return;
        setSubtitleBusy(true);
        try {
            const result = await confirmEditingAction(csrfToken, projectId, sequence, subtitleAction.id);
            setSubtitleAction(result);
            if (result.snapshot) {
                adoptSnapshot(result.snapshot);
                message.success(`已写入 ${result.count} 条字幕`);
            }
            else
                message.info("字幕方案没有可写入的内容");
        }
        catch (error) {
            message.error(errorText(error));
        }
        finally {
            setSubtitleBusy(false);
        }
    }
    function dragClip(id: string, kind: "move" | "left" | "right", delta: number, snap: boolean) {
        commit((current) => {
            const clip = current.clips.find((c) => c.id === id);
            if (!clip)
                return current;
            const offset = frame(Math.abs(delta), current.settings.fps) * Math.sign(delta);
            if (kind === "move")
                return moveClip(current, id, clip.start + offset, snap);
            if (kind === "right")
                return patchClip(current, id, { duration: clip.duration + offset });
            const start = Math.max(0, clip.start + offset), change = start - clip.start, inPoint = clip.in_point + change * clip.speed;
            if (inPoint < 0 || clip.duration - change < 1 / current.settings.fps)
                throw new Error("不能裁切到原始素材范围之外");
            return patchClip(current, id, {
                start,
                duration: clip.duration - change,
                in_point: inPoint
            });
        });
    }
    const selectedClip = doc.clips.find((c) => c.id === selected);
    const sampleAsset = doc.assets.find((a) => a.id === selectedClip?.asset_id) ||
        doc.assets.find((a) => a.kind !== "audio");
    const sampleImage = sampleAsset?.thumbnail ||
        (sampleAsset && thumbnails[sampleAsset.id]) ||
        (sampleAsset?.kind === "image" ? sampleAsset.url : null) ||
        (sampleAsset && thumbnailFailed[sampleAsset.id]
            ? doc.assets.find((a) => a.kind === "image")?.url
            : null);
    const panelNames: Record<Panel, string> = {
        media: "素材库",
        effects: "画面特效",
        ai: "AI 字幕",
        text: "文字",
        settings: "项目设置",
        export: "导出"
    };
    const visibleAssets = doc.assets.filter((a) => (filter === "all" || a.kind === filter) &&
        a.name.toLowerCase().includes(search.toLowerCase()));
    const panels: {
        id: Panel;
        Icon: typeof FolderOpen;
    }[] = [
        { id: "media", Icon: FolderOpen },
        { id: "effects", Icon: Sparkles },
        ...([{ id: "ai" as const, Icon: Captions }]),
        { id: "text", Icon: Type },
        { id: "settings", Icon: Settings2 },
        { id: "export", Icon: Download }
    ];
    if (loading)
        return (<div className="se-loading">
        <Spin description="正在打开剪辑工程…"/>
      </div>);
    if (loadError)
        return (<div className="se-loading">
        <Alert type="error" showIcon title="剪辑工程加载失败" description={loadError} action={<Button onClick={() => void load()}>重新加载</Button>}/>
      </div>);
    return (<div ref={workspace} className="smart-edit" inert={commandBusy} aria-busy={commandBusy} tabIndex={0} aria-label="智能剪辑工作区" onKeyDown={(event) => {
            if ((event.target as HTMLElement).closest("button,input,textarea,[contenteditable=true],[role='button']:not(.se-clip),[role='switch'],[role='tab'],[role='combobox'],[role='menuitem'],.ant-select,.ant-slider,.ant-input-number"))
                return;
            if (event.code === "Space") {
                event.preventDefault();
                play(!playing);
            }
            else if ((event.ctrlKey || event.metaKey) &&
                event.key.toLowerCase() === "z") {
                event.preventDefault();
                undo(event.shiftKey);
            }
            else if (event.key === "Delete" || event.key === "Backspace") {
                if (selected) {
                    event.preventDefault();
                    remove();
                }
            }
            else if (event.key.toLowerCase() === "s" &&
                !event.ctrlKey &&
                !event.metaKey) {
                event.preventDefault();
                split();
            }
        }}>
      <div className="se-header">
        <div className="se-header-title">
          {onBack && (<Tooltip title="返回工程列表">
              <Button type="text" aria-label="返回工程列表" icon={<ArrowLeft size={16}/>} onClick={onBack}/>
            </Tooltip>)}
          <Clapperboard size={19}/>
          <h2>智能剪辑</h2>
          {(<span className="se-project-badge" title={projectName}>
              {projectName || "本机工程"}
            </span>)}
        </div>
        <div className="se-header-actions">
          {(<Tooltip title="本机设置">
              <Button type="text" aria-label="本机设置" icon={<Settings2 size={15}/>} onClick={onOpenSettings}/>
            </Tooltip>)}
          <ThemeToggle />
          <span className={`se-save-status${saveError ? " is-error" : ""}`} role="status">
            {saveState}
          </span>
          <Tooltip title="立即保存">
            <Button type="text" aria-label="保存剪辑工程" icon={<Save size={15}/>} onClick={() => void saveLatest().catch(() => undefined)}/>
          </Tooltip>
          {doc.clips.length ? (<Popconfirm title="按分镜重新组接时间线？" description="当前编辑可通过撤销恢复。" okText="重新粗剪" cancelText="取消" onConfirm={() => {
                commit(roughCut(docRef.current));
                seek(0);
            }}>
              <Button icon={<Sparkles size={14}/>} disabled={!doc.assets.length || conflict.current}>
                智能粗剪
              </Button>
            </Popconfirm>) : (<Button icon={<Sparkles size={14}/>} disabled={!doc.assets.length} onClick={() => commit(roughCut(docRef.current))}>
              智能粗剪
            </Button>)}
          <Button type="primary" icon={<Download size={14}/>} onClick={() => setPanel("export")}>
            导出
          </Button>
        </div>
      </div>
      {saveError && (<Alert type="error" showIcon title={saveError} action={<div className="se-inline-actions">
              <Button size="small" onClick={() => downloadJson()}>
                下载草稿 JSON
              </Button>
              {conflict.current ? (<Popconfirm title={`下载当前草稿后，重新加载${"本机"}工程？`} onConfirm={() => {
                        dirty.current = false;
                        void load();
                    }}>
                  <Button size="small">重新加载</Button>
                </Popconfirm>) : (<Button size="small" onClick={() => void saveLatest().catch(() => undefined)}>
                  重试保存
                </Button>)}
            </div>}/>)}
      {recovery && (<Alert type="warning" title={`浏览器中有一份较早的未保存草稿，${"本机工程"}已更新。可先下载备份。`} action={<Button size="small" onClick={() => downloadJson(recovery)}>
              下载旧草稿
            </Button>} closable onClose={() => setRecovery(null)}/>)}
      <div className="se-workbench">
        <section className="se-library">
          <nav className="se-tools" aria-label="剪辑工具">
            {panels.map(({ id, Icon }) => (<Tooltip key={id} title={panelNames[id]} placement="right">
                <Button type={panel === id ? "primary" : "text"} aria-label={panelNames[id]} aria-pressed={panel === id} icon={<Icon size={18}/>} onClick={() => setPanel(id)}/>
              </Tooltip>))}
          </nav>
          <div className="se-library-content">
            <div className="se-panel-heading">
              <strong>{panelNames[panel]}</strong>
              {panel === "media" && (<div className="se-inline-actions">
                  {(pickMedia ? (<Dropdown trigger={["click"]} menu={{
                    items: [
                        { key: "file", label: "选择视频 / 图片 / 音频…" },
                        { key: "folder", label: "选择文件夹…" },
                        { type: "divider" },
                        { key: "manual", label: "手动输入路径…" }
                    ],
                    onClick: ({ key }) => {
                        if (key === "manual")
                            setLocalOpen(true);
                        else
                            void chooseLocal(key as "file" | "folder");
                    }
                }}>
                        <Button size="small" icon={<HardDrive size={13}/>} loading={localBusy}>
                          引用本机
                        </Button>
                      </Dropdown>) : (<Button size="small" icon={<HardDrive size={13}/>} loading={localBusy} onClick={() => setLocalOpen(true)}>
                        引用本机
                      </Button>))}
                </div>)}
            </div>
            <div className="se-library-scroll">
              {panel === "media" && (<MediaPanel doc={doc} search={search} setSearch={setSearch} filter={filter} setFilter={setFilter} thumbnails={thumbnails} setThumbnails={setThumbnails} setThumbnailFailed={setThumbnailFailed} setLocalOpen={setLocalOpen} add={add} probeAsset={probeAsset}/>)}
              {panel === "effects" && (<>
                  <p className="se-help">
                    选择画面片段后应用特效，预览与 MP4 同步生效。
                  </p>
                  {sampleAsset && thumbnailFailed[sampleAsset.id] && (<p className="se-help">
                      视频无法抽取预览帧，卡片使用项目图片示意；实际效果请看中央预览。
                    </p>)}
                  <div className="se-effect-grid">
                    {EFFECTS.map((effect) => (<Button key={effect.id} className={`se-effect${selectedClip?.effect === effect.id ? " is-selected" : ""}`} disabled={selectedClip?.track !== "video"} onClick={() => patch({ effect: effect.id })}>
                        <div className="se-effect-thumb" style={{ filter: effect.css }}>
                          {sampleImage ? (<img src={sampleImage} alt=""/>) : (<ImageIcon size={27} strokeWidth={1.2}/>)}
                        </div>
                        <span>{effect.name}</span>
                      </Button>))}
                  </div>
                  <p className="se-help">调色和柔焦可在右侧属性中随时重置。</p>
                </>)}
              {panel === "ai" && (<AiSubtitlePanel transcript={transcript} transcriptLoading={transcriptLoading} transcriptBusy={transcriptBusy} subtitleBusy={subtitleBusy} transcriptError={transcriptError} asrAvailable={asrAvailable} asrReason={asrReason} onOpenSettings={onOpenSettings} onReloadTranscript={loadTranscript} onStartTranscript={startTranscriptRun} onGenerateSubtitles={generateSubtitles} onConfirmSubtitles={confirmSubtitles} subtitleAction={subtitleAction} onViewSubtitles={() => setPanel("text")}/>)}
              {panel === "text" && (<>
                  <p className="se-help">
                    添加标题或对白，再在右侧编辑内容与位置。
                  </p>
                  <div className="se-text-presets">
                    <Button onClick={() => addText()}>
                      <span>Aa</span>
                      <small>默认文字</small>
                    </Button>
                    <Button onClick={() => addText("title")}>
                      <span className="se-preset-title">大标题</span>
                      <small>故事标题</small>
                    </Button>
                    <Button onClick={() => addText("subtitle")}>
                      <span className="se-preset-subtitle">这一幕的对白</span>
                      <small>对白字幕</small>
                    </Button>
                  </div>
                </>)}
              {panel === "settings" && (<SettingsPanel doc={doc} commit={commit} projectInput={projectInput} onOpenSettings={onOpenSettings}/>)}
              {panel === "export" && (<ExportPanel doc={doc} exportDir={exportDir} quality={quality} setQuality={setQuality} format={format} setFormat={setFormat} includeMedia={includeMedia} setIncludeMedia={setIncludeMedia} exportBusy={exportBusy} bundleBusy={bundleBusy} job={job} jobError={jobError} saveError={saveError} startExport={startExport} bundle={bundle} downloadJson={downloadJson} revealPath={revealPath} openPath={openPath}/>)}
            </div>
          </div>
        </section>
        <Preview doc={doc} time={time} playing={playing} onTime={seek} onPlay={play} onProbe={probeAsset}/>
        <Inspector doc={doc} clip={selectedClip} onPatch={patch}/>
      </div>
      <Timeline doc={doc} thumbnails={thumbnails} time={time} selected={selected} canUndo={!!history.current.past.length} canRedo={!!history.current.future.length} onSelect={setSelected} onTime={seek} onUndo={() => undo()} onRedo={() => undo(true)} onSplit={split} onDelete={remove} onCopy={() => commit((current) => duplicateClip(current, selected))} onReorder={(direction) => commit((current) => reorderClip(current, selected, direction))} onPack={() => commit((current) => packLane(current, "video"))} onDrag={dragClip} onDropAsset={(id, at) => {
            const asset = docRef.current.assets.find((a) => a.id === id);
            if (asset)
                add(asset, at);
        }}/>
      <Modal open={localOpen} title="引用本机素材" okText="开始引用" cancelText="取消" confirmLoading={localBusy} onOk={() => void importLocal()} onCancel={() => setLocalOpen(false)}>
        <p className="se-help">
          {"粘贴本机的文件或文件夹绝对路径。只记录原文件位置，不复制、不上传；素材移动或删除后需要重新引用。"}
        </p>
        <Input.TextArea aria-label="本机素材路径" placeholder={"G:\\工作区\\项目\\S01E09"} autoSize={{ minRows: 2, maxRows: 4 }} value={localPath} onChange={(event) => setLocalPath(event.target.value)} onPressEnter={(event) => {
            if (!event.shiftKey) {
                event.preventDefault();
                void importLocal();
            }
        }}/>
        <Checkbox className="se-local-recursive" checked={localRecursive} onChange={(event) => setLocalRecursive(event.target.checked)}>
          路径为文件夹时包含子文件夹
        </Checkbox>
      </Modal>
      <input type="file" accept=".json" hidden ref={projectInput} onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            void importProject(file);
        }}/>
    </div>);
}
