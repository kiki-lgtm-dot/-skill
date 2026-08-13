# 飞书与 Draw.io 兼容规则

飞书帮助中心说明：新版流程图/UML（画板）支持导入 Draw.io，旧版不支持；导入后的图形可能与源文件不完全一致。因此使用保守、可编辑的 Draw.io 子集。

## 输出约束

- 输出 UTF-8、未压缩、单页 `.drawio` XML。
- 使用完整 `mxfile > diagram > mxGraphModel > root` 层级。
- 包含 `id="0"` 根单元和 `id="1" parent="0"` 默认层。
- 使用基础内置形状：椭圆、圆角矩形、菱形、文档、平行四边形。
- 使用正交连线、块状箭头和纯文本标签；默认 `html=0`。
- 不使用远程图片、HTML 富文本、外链、脚本、自定义 stencil、扩展图库、外部字体、渐变、阴影或动画。
- 所有 cell ID 唯一；节点有有限坐标与正宽高；边端点引用现有节点。
- XML 中禁止 DOCTYPE 与 ENTITY，限制节点、边、标签和坐标规模。

`build_drawio.py` 根据图的分层关系做确定性布局。`LR` 从左到右；`TB` 从上到下。存在泳道时，`LR` 使用横向泳道，`TB` 使用纵向泳道。布局只改变坐标，不改变已确认语义。

## 验证边界

`validate_drawio.py` 验证：XML 安全与可解析性、Draw.io 层级、结构单元、ID/parent/source/target 引用、几何数值、纯文本安全样式，以及与已确认 IR 的节点、连线、泳道、标签和端点完全一致。

结构验证不能代替第三方解析器的最终验收。如果环境中没有 Draw.io CLI，或未在飞书新版画板实际导入，不要声称“已在飞书验证”；应说明已通过静态结构与语义等价性验证。用户可在飞书新版画板选择导入 Draw.io 文件完成最终检查。

## 官方参考

- 飞书帮助中心：[在文档中插入流程图和 UML 图](https://www.feishu.cn/hc/zh-CN/articles/980918978289-%E5%9C%A8%E6%96%87%E6%A1%A3%E4%B8%AD%E6%8F%92%E5%85%A5%E6%B5%81%E7%A8%8B%E5%9B%BE%E5%92%8C-uml-%E5%9B%BE)
- draw.io：[Generate and validate draw.io diagrams with AI](https://www.drawio.com/docs/reference/diagram-generation/)
- draw.io：[Style reference for AI diagram generation](https://www.drawio.com/docs/reference/diagram-generation/style-reference/)
