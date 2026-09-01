# 结构化展示布局

当来源是分层架构图、能力地图或卡片式说明图时，不要把标题、说明和全部条目塞进一个巨型文本节点。先在 IR 节点中建立可确认的 `content_groups`，再使用独立 `presentation.json` 把这些已确认的内容组渲染成平铺、可编辑的 Draw.io 标题、卡片和胶囊。

## 确认边界

- `content_groups` 是 IR 节点的可选语义字段，进入 `semantic_sha256`。新增、删除、重排或改写内容组后，必须递增 IR `revision` 并重新获得精确确认。
- 普通流程图可以不提供 `content_groups`；但使用结构化 `presentation.json` 时，每个 IR 节点都必须有已确认的内容组。
- `presentation.json` 只能决定几何、展示种类与层叠顺序，不得新增、删除或改写文案、业务节点、连线端点或连线标签。
- `presentation.semantic_sha256` 必须与当前已确认 IR 完全一致。
- 业务节点仍使用 `node_<IR_ID>`，业务连线仍使用 `edge_<IR_ID>`。展示元素使用 `visual_<ID>`，必须是 `parent=1`、`connectable=0` 的纯文本 vertex，不能成为连线端点。

## IR content_groups

节点可增加按阅读顺序排列的 `content_groups`：

```json
{
  "id": "N1",
  "kind": "subprocess",
  "label": "运行治理（横切六层）\n质量门禁｜EVAL / REWORK\n可观测｜LOG / TRACE / ALERT",
  "content_groups": [
    {"id": "G_HEAD", "kind": "heading", "title": "运行治理", "subtitle": "横切六层"},
    {"id": "G_QUALITY", "kind": "card", "title": "质量门禁", "subtitle": "EVAL / REWORK"},
    {"id": "G_OBSERVE", "kind": "card", "title": "可观测", "subtitle": "LOG / TRACE / ALERT"}
  ],
  "source_refs": ["SRC1:region=right"],
  "confidence": "high"
}
```

内容组规则：

- `id` 是节点内唯一的稳定 ID，遵循 IR ID 格式。
- `heading`：必填 `title`，可选 `subtitle`。每个节点必须且只能有一个 `heading`，并且必须位于第一项。
- `pill`：必填 `text`。
- `card`：必填 `title`，可选 `subtitle`。
- `note`：必填 `text`。
- 内容组只能包含其类型允许的字段，不得混入布局、样式或外部内容。
- 依次取出 `heading/card` 的 `title`、可选 `subtitle`，以及 `pill/note` 的 `text`，必须按顺序无损覆盖节点 `label` 的全部规范化文本片段。缺失、重复、改写或重排都是 IR 错误。

## presentation.json Schema

顶层字段必须且只能是：

```json
{
  "schema_version": "1.0",
  "profile": "absolute-flat-v1",
  "semantic_sha256": "64 位十六进制语义哈希",
  "page": {"width": 2210, "height": 1142},
  "node_boxes": [],
  "visuals": [],
  "edge_anchors": []
}
```

每个 IR 节点必须且只能有一个 `node_boxes` 项：

```json
{
  "node_id": "N1",
  "box_kind": "layer",
  "x": 100,
  "y": 100,
  "width": 900,
  "height": 160
}
```

`box_kind` 只允许 `layer | left_band | right_band | context_frame | pill_node`。

- `context_frame` 是已确认、无连线的 `subprocess` 上下文节点的大背景框；它可以在几何上包含前景流程节点，但不因此建立子流程、泳道、角色归属或额外拓扑关系。
- `pill_node` 只用于已确认的 `process` 节点，作为真实连线端点；它必须只有一个不含 subtitle 的 `heading`。
- `context_frame` 最小为 `240×160`，`pill_node` 最小为 `80×40`。

每个 `visuals` 项必须且只能包含：

```json
{
  "id": "n1_quality_subtitle",
  "owner": "N1",
  "kind": "card_subtitle",
  "group": "G_QUALITY",
  "field": "subtitle",
  "x": 120,
  "y": 240,
  "width": 260,
  "height": 24
}
```

`presentation.json` 不接受 `value`、`text`、`label` 或任何自由文案。可见 `mxCell.value` 只能由生成器按 `(owner, group, field)` 从已确认 IR 派生。映射必须严格如下：

| content group | field | visual kind |
|---|---|---|
| `heading` | `title` | `title` |
| `heading` | `subtitle` | `subtitle` |
| `heading` in `pill_node` | `title` | `step_title` |
| `pill` | `text` | `pill` |
| `card` | `null` | `card` |
| `card` | `title` | `card_title` |
| `card` | `subtitle` | `card_subtitle` |
| `note` | `text` | `note` |

每个已确认字段引用 `(owner, group, field)` 必须且只能渲染一次。`card` 的 `field=null` 代表空白背景，也是该卡片的必备引用；其值固定为空。

每个 `edge_anchors` 项：

```json
{
  "edge_id": "E1",
  "exit_x": 0.08,
  "exit_y": 1,
  "entry_x": 0.08,
  "entry_y": 0
}
```

每条 IR 连线必须且只能有一组锚点，锚点值只能在 0 到 1 之间，且入口和出口必须落在节点周界上。端点节点由已确认 IR 决定，布局不能覆盖。

普通相邻连线可省略 `waypoints`，由生成器根据 node boxes 确定性派生固定正交路径。跨行、回边、绕行或需要指定走廊时，可在同一项中增加：

```json
{
  "edge_id": "E1",
  "exit_x": 1,
  "exit_y": 0.5,
  "entry_x": 0,
  "entry_y": 0.5,
  "waypoints": [
    {"x": 480, "y": 220},
    {"x": 480, "y": 360},
    {"x": 760, "y": 360}
  ]
}
```

- 显式 `waypoints` 必须含 2–12 个点，字段只能是有限非负的 `x`、`y`，并完全位于单页画布内。
- 从 source 锚点、所有 waypoints 到 target 锚点的每一段都必须水平或垂直；禁止斜线和零约束自由路由。
- 路径不得穿过除 source/target 外的前景 node box；`context_frame` 是允许连线位于其中的大背景，不作为障碍物。
- 无论 waypoints 是显式给出还是由生成器派生，最终 XML 都必须使用 `noEdgeStyle=1` 并写入唯一的 `Array as=points`。飞书导入时不得依赖 Draw.io 自动重新计算路径。

## 尺寸、重叠和阅读顺序

- 画布、节点容器和展示元素的宽高必须为有限正数；坐标必须为有限非负数，且所有几何完全位于单页画布内。
- 任意两个 `node_box` 默认不得有正面积重叠。惟一例外是一个 `context_frame` 完整包含一个 `pill_node`：子节点四周至少保留 8 px 内边距，不得部分相交，不得包含其他 box kind，也不得嵌套或重叠多个 context frame。
- 每个 `context_frame` 必须包含至少一个 `pill_node`；每个 `pill_node` 最多被一个 context frame 包含。
- 每个展示元素必须完全位于其 owner 的 `node_box` 内。`context_frame` 自身的 title、subtitle、note 或 card 不得覆盖其内部任一 `pill_node`。
- `card` 背景最小为 `80×40`；所有非 `card` 内容单元最小为 `40×18`。低于任一边界都必须拒绝。
- 同一 owner 内，`card` 背景之间不得重叠，非 `card` 内容单元之间也不得重叠。边界接触不算重叠。
- `card_title` 和 `card_subtitle` 必须完全被同 owner、同 group 的惟一 `card` 背景包含。不得把两张卡片的 subtitle 互换，即使所有字段仍然各出现一次。
- 其他内容单元不得与卡片背景重叠。每张卡必须包含恰好一个标题和至多一个副标题。
- heading 的 title 在 `(y, x)` 阅读顺序上必须先于其 subtitle；完整 heading 区域还必须整体位于正文锚点的上方或左侧，不能只把副标题挪到正文之后。
- 同一卡片内，card title 在 `(y, x)` 阅读顺序上必须先于 card subtitle。
- heading 之后的 pill/card/note 以胶囊文本、卡片背景或 note 文本作为定位锚点；将锚点按 `(y, x)` 排序后，必须与 IR `content_groups` 顺序完全一致。

## XML 层叠约束

- 默认层 `1` 下使用固定层叠顺序：先输出所有 `context_frame` 空标签背景，再输出其他业务节点背景（包括 `pill_node`），再按 `presentation.visuals` 顺序输出平铺展示元素，最后输出业务连线。不得依赖 IR 数组顺序把大背景放到前景节点之后。
- 同一卡片内，`card` 背景必须在 `visuals` 数组和 XML sibling 顺序中同时早于它的 `card_title` 与 `card_subtitle`，避免背景遮挡文字。
- 展示单元保持 `parent=1`、`connectable=0`，不嵌套到 owner 中，也不使用 group 或隐藏锚点。

## 验证

必须把同一个 `presentation.json` 同时传给 `build_drawio.py` 与 `validate_drawio.py`。验证器应阻断：

- IR 内容组未覆盖 label、布局哈希错配、未知字段、未知 owner/group 或重复视觉 ID；
- 任何自由文案，以及已确认 `(owner, group, field)` 引用的缺失、重复、越界、错配或重排；
- 缺失或多余业务单元、展示单元、卡片背景或边；
- 展示文案、样式、坐标、页面尺寸或 XML 层叠顺序被篡改；
- 连线恢复自动路由、缺少固定 points Array、锚点或折点被改写、斜线、越界或穿过无关节点；
- 元素过小、越出 owner/画布、未授权的节点容器重叠、context frame 部分相交/嵌套/遮挡子节点，或同 owner 内容重叠；
- HTML、远程资源、未知样式、悬空引用或可连接的展示单元；
- XML 1.0 禁止的控制字符，包括解析字符引用后才出现的 `&#x7F;` 等数字引用。

若本地有 Draw.io CLI，验证后再导出 PNG，目视检查标题层级、换行、胶囊分组和左右栏位置。PNG 只是预览，不替代最终 `.drawio` 文件。
