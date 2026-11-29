import { Button, Input, Select } from "antd";
import { FolderOpen, HardDrive, Image as ImageIcon, Music2, Plus, Search } from "lucide-react";
import type { Dispatch, SetStateAction } from "react";
import type { EditAsset, EditDocument } from "./model";

type MediaPanelProps = {
    doc: EditDocument;
    search: string;
    setSearch: Dispatch<SetStateAction<string>>;
    filter: string;
    setFilter: Dispatch<SetStateAction<string>>;
    thumbnails: Record<string, string>;
    setThumbnails: Dispatch<SetStateAction<Record<string, string>>>;
    setThumbnailFailed: Dispatch<SetStateAction<Record<string, boolean>>>;
    setLocalOpen: Dispatch<SetStateAction<boolean>>;
    add: (asset: EditAsset) => void;
    probeAsset: (id: string, duration: number) => void;
};

// 素材库面板内容：搜索、类型筛选、素材卡片（含视频抽帧）与空态；全部状态由 EditWorkspace 下传。
export default function MediaPanel({ doc, search, setSearch, filter, setFilter, thumbnails, setThumbnails, setThumbnailFailed, setLocalOpen, add, probeAsset }: MediaPanelProps) {
    const visibleAssets = doc.assets.filter((a) => (filter === "all" || a.kind === filter) && a.name.toLowerCase().includes(search.toLowerCase()));
    return (<>
        <Input prefix={<Search size={14}/>} aria-label="搜索素材" placeholder="搜索素材" allowClear value={search} onChange={(event) => setSearch(event.target.value)}/>
        <Select className="se-media-filter" aria-label="素材类型" value={filter} options={[
            {
                value: "all",
                label: `全部素材 · ${doc.assets.length}`
            },
            { value: "video", label: "视频" },
            { value: "image", label: "图片" },
            { value: "audio", label: "音频" }
        ]} onChange={setFilter}/>
        <div className="se-asset-grid">
            {visibleAssets.map((asset) => (<div key={asset.id} className="se-asset" draggable onDragStart={(event) => event.dataTransfer.setData("application/x-zly-asset", asset.id)} onDoubleClick={() => add(asset)} role="button" tabIndex={0} aria-label={`添加素材：${asset.name}`} onKeyDown={(event) => {
                if (event.key === "Enter" || event.code === "Space") {
                    event.preventDefault();
                    add(asset);
                }
            }}>
                <div className="se-asset-thumbnail">
                    {asset.thumbnail || asset.kind === "image" ? (<img src={asset.thumbnail || asset.url} alt="" loading="lazy"/>) : asset.kind === "video" ? (<video crossOrigin="anonymous" src={asset.url} muted preload="metadata" onSeeked={(event) => {
                        const media = event.currentTarget;
                        if (!media.videoWidth || thumbnails[asset.id])
                            return;
                        try {
                            const canvas = document.createElement("canvas");
                            canvas.width = 192;
                            canvas.height = Math.round((192 * media.videoHeight) / media.videoWidth);
                            const paint = canvas.getContext("2d");
                            if (!paint)
                                throw new Error("Canvas unavailable");
                            paint.drawImage(media, 0, 0, canvas.width, canvas.height);
                            const pixels = paint.getImageData(0, 0, canvas.width, canvas.height).data;
                            let light = 0, samples = 0;
                            for (let i = 0; i < pixels.length; i += 64) {
                                light += (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
                                samples++;
                            }
                            if (light / samples < 8) {
                                const attempt = Number(media.dataset.thumbAttempt || 0) + 1;
                                if (attempt < 3) {
                                    media.dataset.thumbAttempt = String(attempt);
                                    media.currentTime = media.duration * (attempt === 1 ? 0.35 : 0.65);
                                    return;
                                }
                                throw new Error("No representative frame");
                            }
                            const thumbnail = canvas.toDataURL("image/jpeg", 0.72);
                            setThumbnails((current) => ({
                                ...current,
                                [asset.id]: thumbnail
                            }));
                        }
                        catch {
                            setThumbnailFailed((current) => ({
                                ...current,
                                [asset.id]: true
                            }));
                        }
                    }} onError={(event) => {
                        const media = event.currentTarget;
                        if (media.hasAttribute("crossorigin")) {
                            media.removeAttribute("crossorigin");
                            media.load();
                        }
                    }} onLoadedMetadata={(event) => {
                        const media = event.currentTarget;
                        probeAsset(asset.id, media.duration);
                        if (Number.isFinite(media.duration)) {
                            media.dataset.thumbAttempt = "0";
                            media.currentTime = Math.max(0.01, Math.min(1, media.duration * 0.15));
                        }
                    }}/>) : (<Music2 size={25}/>)}
                    <span className="se-asset-duration">
                        {asset.kind === "image" ? (<ImageIcon size={12}/>) : (`${asset.duration.toFixed(1)}s`)}
                    </span>
                    <Button type="primary" size="small" aria-label={`将${asset.name}加入时间线`} icon={<Plus size={12}/>} onClick={(event) => {
                        event.stopPropagation();
                        add(asset);
                    }}/>
                </div>
                <span className="se-asset-name" title={asset.local_path
                    ? `${asset.name}\n${asset.local_path}`
                    : asset.name}>
                    {asset.name}
                </span>
            </div>))}
        </div>
        {!visibleAssets.length && (<div className="se-media-empty">
            <FolderOpen size={29} strokeWidth={1.3}/>
            <strong>
                {search ? "没有匹配的素材" : "把镜头带到剪辑台"}
            </strong>
            <p>
                {search
                    ? "试试其他关键词"
                    :
                        "引用本机的视频、图片与音频，开始搭建时间线。"}
            </p>
            <Button icon={<HardDrive size={14}/>} onClick={() => setLocalOpen(true)}>
                引用本机素材
            </Button>
        </div>)}
        <p className="se-help">
            {"双击或拖动素材到时间线。素材保留在原目录，不复制、不上传；移动或删除原文件后需要重新引用。"}
        </p>
    </>);
}
