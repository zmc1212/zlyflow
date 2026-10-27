# ZLY 漫剧管理

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

使用 Codex 和 local-drama-workflow 制作多部本地漫剧的个人创作者，主要使用 Windows 桌面。

## Product Purpose

把现有标准文件夹变成可浏览的剧目库，集中阅读剧本、比较分镜版本、查看提示词和选片，直接进入内置剪辑；通过本机 Codex 执行同一技能，最终衔接抖音发布。

## Operating Context

保留原有剧目文件和技能工作流。管理端使用独立应用标识、独立工程库，不连接导演台数据库。清理记录、任务 ID 和真实发布回执是续跑依据。

## Capabilities and Constraints

项目与分集浏览、文件与版本查看、视频播放、提示词对照、每镜头选片、内置时间线剪辑、AI 任务进度和续跑。生成和发布由现有 skill 执行，不将浏览、扫描或选片视为发布授权。需要验证码或外部能力缺失时显示真实阻断状态。

## Product Principles

- 直接读取现有目录，不要求搬迁素材。
- 版本、采用状态、技术校验和发布结果分别显示。
- 已清理媒体保留来源信息，不自动恢复或重做。
- 选片和手工剪辑不被后台扫描覆盖。
