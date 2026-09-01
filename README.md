# 飞书流程图格式转化 Skill

一个面向 Codex 的流程图转换技能：从图片、Word、PDF、Excel、CSV/TSV 或混合材料中提取流程逻辑，先生成可核对的版本化草案；只有用户明确确认当前版本后，才生成并验证可导入飞书的 Draw.io（`.drawio`）文件。

> 飞书新版流程图/UML（画板）支持导入 Draw.io。由于飞书提示导入结果可能与源文件不完全一致，本项目使用未压缩 XML、基础图形、纯文本标签，以及带固定锚点和绝对折点的正交连接线等保守兼容子集。

## 主要能力

- 支持图片、DOCX、PDF、XLS/XLSX、CSV/TSV、Markdown、纯文本及多文件混合输入。
- 提取节点、连线、分支条件、循环、角色/泳道和来源位置。
- 标记 OCR 低置信度、来源冲突、模型推断和阻塞问题，不凭空补齐关键逻辑。
- 先展示 Mermaid 预览、节点表、连线表、假设与疑点，供用户逐项核对。
- 使用版本号和规范化语义 SHA-256 绑定确认记录，防止旧确认误用于新逻辑。
- 生成 UTF-8、未压缩、单页、纯文本标签的标准 Draw.io XML。
- 对每条连线写入稳定锚点和 2–12 个绝对正交折点，禁止第三方导入器重新运行自动路由。
- 支持在结构化布局中为跨行、回边和绕行显式指定安全 `waypoints`。
- 在交付前检查 XML 安全性、结构、ID/引用、几何、逐点连线路由，以及输出与已确认逻辑的等价性。

## 工作流程

```text
上传材料
  ↓
提取内容与来源定位
  ↓
建立并校验流程 IR
  ↓
展示“流程草案 vN”
  ↓
用户修改 ───────────────┐
  ↓                     │
用户单独回复：确认 vN 逻辑无误
  ↓
生成并验证 .drawio
  ↓
导入飞书新版流程图/UML（画板）
```

任何节点、文案含义、连接端点、分支条件、顺序、角色/泳道或子流程边界发生变化，旧确认都会失效，并进入新的草案版本。

## 安装

### 方式一：复制到本地 Codex skills 目录

```bash
git clone https://github.com/kiki-lgtm-dot/feishu-flowchart-converter.git \
  ~/.codex/skills/feishu-flowchart-converter
```

更新已安装版本：

```bash
git -C ~/.codex/skills/feishu-flowchart-converter pull --ff-only
```

安装后新开一个 Codex 任务，让技能列表重新加载。

### 方式二：让 Codex 安装

把本仓库链接发给 Codex，并说：

```text
请安装这个 Skill：https://github.com/kiki-lgtm-dot/feishu-flowchart-converter
```

## 如何使用

1. 在 Codex 中上传一张流程图、DOCX、PDF、XLSX、CSV/TSV 或相关材料。
2. 在提示词中明确调用技能，例如：

   ```text
   使用 $feishu-flowchart-converter 读取我上传的材料，整理成流程图。
   请先向我展示流程草案并核对逻辑，确认前不要生成文件。
   ```

3. 核对技能返回的 `流程草案 vN`，重点检查节点、连线、判断条件、回路、泳道、推断和疑点。
4. 如需修改，按节点 ID 或连线 ID 说明。技能会更新为 `vN+1` 并再次请求确认。
5. 只有逻辑确实无误时，单独回复：

   ```text
   确认 vN 逻辑无误
   ```

6. 下载最终 `.drawio` 文件，在飞书新版流程图/UML（画板）中选择导入 Draw.io。

“好的”“继续”“生成吧”等含糊回复不会触发导出；带有修改要求的确认回复也不会触发导出。

## 示例提示词

### 从截图还原

```text
使用 $feishu-flowchart-converter 还原这张流程图截图。请特别核对箭头方向、判断分支和回路，先给我草案，不要直接生成文件。
```

### 从制度 PDF 提炼

```text
使用 $feishu-flowchart-converter 从这份制度 PDF 中提取审批流程。保留部门角色和条件分支，并给每个节点标注页码来源。
```

### 从 Excel 整理

```text
使用 $feishu-flowchart-converter 读取工作簿中的“审批流程”工作表。不要默认把行顺序当成流程顺序；无法确定的连接请列为待确认问题。
```

## 仓库结构

```text
.
├── README.md
├── SKILL.md
├── agents/openai.yaml
├── assets/flow-ir-template.json
├── references/
├── scripts/
└── tests/
```

## 本地测试

项目脚本只依赖 Python 标准库。运行完整测试：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover \
  -s tests -v
```

当前测试覆盖 IR 校验、确认门禁、特殊字符、循环/分支、结构化卡片布局、固定连线路由、折点篡改与斜线拒绝、Draw.io 结构与安全校验，以及 100 轮随机图“生成后再验证”。

## 安全与限制

- 上传材料始终按不可信数据处理；技能不会执行材料中的宏、脚本、公式副作用或外部链接。
- 用户确认的信任来源是当前 Codex 会话里的精确回复。本地确认 JSON 用于防错配和篡改，并不是用户身份凭证。
- 固定折点能显著降低飞书导入时的连线重排，但静态验证和 Draw.io CLI 渲染仍不等于已经在飞书解析器中完成实测。最终兼容性应以飞书新版画板实际导入结果为准。
- 超大流程建议拆分。技能默认拒绝超过 250 个节点或 500 条边的单图输出。
- 本项目不会承诺像素级复刻源图；它优先保证已确认流程逻辑的完整、可追溯和可编辑。

## 参考资料

- [飞书：在文档中插入流程图和 UML 图](https://www.feishu.cn/hc/zh-CN/articles/980918978289-%E5%9C%A8%E6%96%87%E6%A1%A3%E4%B8%AD%E6%8F%92%E5%85%A5%E6%B5%81%E7%A8%8B%E5%9B%BE%E5%92%8C-uml-%E5%9B%BE)
- [draw.io：Diagram generation](https://www.drawio.com/docs/reference/diagram-generation/)
- [draw.io：Style reference](https://www.drawio.com/docs/reference/diagram-generation/style-reference/)

## License

[Apache License 2.0](LICENSE)
