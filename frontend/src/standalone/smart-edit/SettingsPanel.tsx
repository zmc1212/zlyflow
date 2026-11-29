import { Button, ColorPicker, Divider, Input, Select } from "antd";
import { FileJson, Settings2 } from "lucide-react";
import type { RefObject } from "react";
import { RATIOS, frame, type EditDocument } from "./model";

type SettingsPanelProps = {
    doc: EditDocument;
    commit: (change: EditDocument | ((current: EditDocument) => EditDocument), record?: boolean) => void;
    projectInput: RefObject<HTMLInputElement | null>;
    onOpenSettings?: () => void;
};

// 项目设置面板内容：剪辑名称、比例、帧率、画布背景与 JSON 工程导入入口；修改仍走 EditWorkspace 的 commit。
export default function SettingsPanel({ doc, commit, projectInput, onOpenSettings }: SettingsPanelProps) {
    return (<>
        <div className="se-property">
            <label htmlFor="se-project-name">剪辑名称</label>
            <Input id="se-project-name" value={doc.name} maxLength={120} onChange={(event) => commit((current) => ({
                ...current,
                name: event.target.value
            }))}/>
        </div>
        <div className="se-property">
            <label>画面比例</label>
            <Select aria-label="画面比例" value={doc.settings.ratio} options={Object.keys(RATIOS).map((value) => ({
                value,
                label: value
            }))} onChange={(ratio) => commit((current) => ({
                ...current,
                settings: { ...current.settings, ratio }
            }))}/>
        </div>
        <div className="se-property">
            <label>帧率</label>
            <Select aria-label="项目帧率" value={doc.settings.fps} options={[24, 25, 30, 60].map((value) => ({
                value,
                label: `${value} fps`
            }))} onChange={(fps) => commit((current) => ({
                ...current,
                settings: { ...current.settings, fps },
                clips: current.clips.map((c) => {
                    const duration = Math.max(1 / fps, frame(c.start + c.duration, fps) -
                        frame(c.start, fps));
                    return {
                        ...c,
                        start: frame(c.start, fps),
                        duration,
                        fade_in: Math.min(c.fade_in, duration / 2),
                        fade_out: Math.min(c.fade_out, duration / 2)
                    };
                })
            }))}/>
        </div>
        <div className="se-property">
            <label>画布背景</label>
            <ColorPicker value={doc.settings.background} showText disabledAlpha onChange={(color) => commit((current) => ({
                ...current,
                settings: {
                    ...current.settings,
                    background: color.toHexString()
                }
            }))}/>
        </div>
        <Divider />
        <Button block icon={<FileJson size={15}/>} onClick={() => projectInput.current?.click()}>
            打开 JSON 工程
        </Button>
        <p className="se-help">
            {"工程会自动保存到本机，关闭后重新打开可继续编辑。打开工程会替换当前时间线，可通过撤销恢复。"}
        </p>
        {(<Button type="text" icon={<Settings2 size={13}/>} onClick={onOpenSettings}>
            本机设置（导出目录 / 语音转写）
        </Button>)}
    </>);
}
