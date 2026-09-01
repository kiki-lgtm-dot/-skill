# 飞书与 Draw.io 兼容规则

飞书帮助中心说明：新版流程图/UML（画板）支持导入 Draw.io，旧版不支持；导入后的图形可能与源文件不完全一致。因此使用保守、可编辑的 Draw.io 子集。

## 输出约束

- 输出 UTF-8、未压缩、单页 `.drawio` XML。
- 使用完整 `mxfile > diagram > mxGraphModel > root` 层级。
- 包含 `id="0"` 根单元和 `id="1" parent="0"` 默认层。
- 使用基础内置形状：椭圆、圆角矩形、菱形、文档、平行四边形。
- 使用固定正交折线、块状箭头和纯文本标签；默认 `html=0`。
- 不使用远程图片、HTML 富文本、外链、脚本、自定义 stencil、扩展图库、外部字体、渐变、阴影或动画。
- 所有 cell ID 唯一；节点有有限坐标与正宽高；边端点引用现有节点。
- XML 中禁止 DOCTYPE 与 ENTITY，限制节点、边、标签和坐标规模。
- 分层架构或卡片图需要内部层级时，使用受 `presentation.json` 约束的平铺视觉单元：标题、副标题、卡片与胶囊均为独立、不可连接的 `parent=1` vertex；不要使用嵌套 group 或把整栏文案塞进一个标签。

`build_drawio.py` 根据图的分层关系做确定性布局。`LR` 从左到右；`TB` 从上到下。存在泳道时，`LR` 使用横向泳道，`TB` 使用纵向泳道。布局只改变坐标，不改变已确认语义。

## 导入稳定连线合同

飞书导入器可能重新解释 Draw.io 的自动路由样式。为避免节点位置不变但连线漂移、交叉或穿过节点，生成器不得把最终路径留给 `edgeStyle=orthogonalEdgeStyle`：

- 每条 edge 使用 `noEdgeStyle=1;orthogonal=1`，并保留 `source`、`target` 与四个周界锚点 `exitX/exitY/entryX/entryY`。
- 每条 edge 的 `mxGeometry relative="1" as="geometry"` 必须包含唯一的 `<Array as="points">`，其中有 2–12 个绝对 `<mxPoint x="..." y="..."/>`。
- 连续折点及节点锚点之间只能形成水平或垂直线段；不得出现斜线、重复自由路由或非有限坐标。
- 生成器根据节点容器确定性计算普通连线，并优先选择不穿过无关前景节点的最短候选路径；自环也使用显式外侧折点。
- 结构化 presentation 可为跨行、回边或指定走廊提供显式 `waypoints`。这些点必须位于画布内、形成正交路径，并避开除 source/target 外的业务节点；大背景 `context_frame` 不作为障碍物。
- edge 单元继续在节点与视觉单元之后输出，避免背景遮住连线。

验证器不只检查端点：它会重新计算或读取 presentation 中的预期折点，逐点比较 XML。缺少 points Array、恢复自动路由样式、折点数量/坐标变化、斜线、越界或穿过无关节点均为阻断错误。

## 验证边界

`validate_drawio.py` 验证：XML 安全与可解析性、Draw.io 层级、结构单元、ID/parent/source/target 引用、几何数值、纯文本安全样式、固定锚点与逐点路由，以及与已确认 IR 的节点、连线、泳道、标签和端点完全一致。

结构化展示模式还会验证 presentation 的语义哈希绑定、业务容器/视觉单元精确集合、视觉文案与坐标，以及已确认标签片段没有在拆分时丢失。展示单元不得成为连线端点。

结构验证不能代替第三方解析器的最终验收。如果环境中没有 Draw.io CLI，或未在飞书新版画板实际导入，不要声称“已在飞书验证”；应说明已通过静态结构与语义等价性验证。用户可在飞书新版画板选择导入 Draw.io 文件完成最终检查。

## 官方参考

- 飞书帮助中心：[在文档中插入流程图和 UML 图](https://www.feishu.cn/hc/zh-CN/articles/980918978289-%E5%9C%A8%E6%96%87%E6%A1%A3%E4%B8%AD%E6%8F%92%E5%85%A5%E6%B5%81%E7%A8%8B%E5%9B%BE%E5%92%8C-uml-%E5%9B%BE)
- draw.io：[Generate and validate draw.io diagrams with AI](https://www.drawio.com/docs/reference/diagram-generation/)
- draw.io：[Style reference for AI diagram generation](https://www.drawio.com/docs/reference/diagram-generation/style-reference/)
