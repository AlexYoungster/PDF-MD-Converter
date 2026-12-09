# 输出数据与下游读取

完整结构包须一起保存。`*.audit.json` 记录来源 SHA-256、选项、物理页数、表格摘要、字符分配和异常；`*_assets/structure.jsonl` 每物理页一条 JSON，包含坐标系、表格、单元格、脚标及分数证据。

## 页、表和单元格

Markdown 使用 `<a id="pdf-page-N"></a>` 和 `<!-- PDF_PAGE:N -->` 标识物理页。段落跨页衔接时，两者相邻，位于同一段行内。`audit.json` 的 `joined_page_boundaries` 记录续接处的后一页。表格由 `<!-- TABLE:p00001-t01 -->` 标识。`row`、`column` 为从 0 开始的索引，`rowspan`、`colspan` 为真实跨度。坐标使用统一方向后的 PDF 点坐标，页面坐标系尺寸和旋转记录在 `coordinate_space`。

使用 `margin_filter` 的输出会按页保存 `omitted_margins`，记录过滤文字及位置。`native_characters` 统计原生字符，`omitted_margin_characters` 统计其中确认省略的页边文字，正文和表格字符另外计数。检查器重读原 PDF，按相同页边规则确定参与逐页比对的文字。

具有可靠印刷页眉证据的页面，在物理页锚后写入 `<!-- PRINTED_PAGE:n -->` 和独立的 `P<n>` 行。对应的 `printed_page_source` 保存原字形和原页坐标，`printed_page` 可为 null。带 `--pages` 的试点保留整书物理页码且只生成所选页，`converted_pdf_pages` 为已转换页列表。

表格证据版本 1 给物理格添加 `id`、`data-row`、`data-column`、`data-pdf-bbox` 及可选复核代码。结构 JSONL 中 `source_bbox` 是 PDF 未旋转的裁切框坐标，原有 `bbox` 则使用统一方向；`coordinate_space.to_source` 给出两者的变换。页记录中的 `body_expression_reviews` 保存来源分式范围和未决字形。正文中的 `BODY_EXPRESSION_REVIEW` 注释给出对应锚点。

`--table-review` 接收带原书 SHA-256、表格锚点、表框、单元格坐标、原文和跨度见证的 JSON。锚点或见证改变时终止转换。标注作为证据记录保留原文和值。下游应仅为 `data-extraction="candidate_only"` 的表分配抽取任务，含待核项目的表进入复核。JSONL 的 `continuation` 保留逻辑表、前片及原页标记证据。审计记录另外保存 `markdown_sha256` 和 `structure_sha256`。

下游从表格属性和结构 JSONL 读取复核信息。Markdown 的表格展示不渲染复核说明和标注文字。

插图通过 `<!-- FIGURE:p00001-f01 -->` 和紧接其后的 Markdown 图片引用定位。每页 `figures` 记录图像区域、含图注的裁切框 `clip`、像素密度和旋转角度。配对的原生图注也保存在图片替代文本中，检查器以原页图注字形和重新渲染的像素为依据校验。

单元格 `text` 是可读表达。存在分数时，`source_text` 去除另行记账的派生括号、斜杠和加号，仅用于来源字符比对。`linear_text` 是带显式脚标关系的线性表示。各字段不能相互当成无条件等价的纯文本。

结构记录不是独立来源。最终验收应重新读取相同哈希的原 PDF，并使用独立检查器验证坐标、字形和图像。

## 印刷目录

`<!-- PRINTED_TOC -->` 到 `<!-- /PRINTED_TOC -->` 包围一次目录输出。两列 HTML 中每个 `tr` 有 `data-toc-id`、`data-toc-level`、`data-toc-column`；三者分别是页内条目标识、从 0 开始的层级和栏号。`data-toc-role="title"`、`"leader"`、`"page"` 分别给出标题、装饰引导线和原书印刷页码。标题内的全角空白只用于缩进；脚标仍由 `script-run` 保留。

长引导线在可读层显示 `…`，完整原字符保存在 leader 的 `data-source-text`。这项装饰缩排有明确来源，不应把显示省略号当作原标题内容。独立检查器将装饰来源字符纳入逻辑字符比对，并单独验证属性只能包含引导点/空白。报告中的转换字符数因此包括这些已归档的原始装饰字符，不等于屏幕上的可见字符数。

每页 `printed_contents` 数组记录 `entries`、`extras`、`columns` 和 `reviews`。条目保存 `title`、`leader`、`page`、`level`、`level_evidence`、`column`、坐标、脚标，以及 `fields` 内各字段的字形 ID / 区域框。`extras` 记录目录标题、未配对片段，以及证据不足而保留的页边文字。`audit.json` 中的 `printed_contents_pages`、`printed_contents_entries` 记录印刷目录。原有 `toc_entries=0` 表示未提取 PDF 书签。

`order` 记录通栏分段、栏序和行序。`cross_column` 标记标题从上一栏接续的条目，标题字段仍可追溯到同一 PDF 页的所有字形。跨页标题在续页补齐显示，`prefix` 和 HTML 的 `data-toc-prefix` 记录前一物理页及标题前半段。前半段仍按原页计入字符校验。

下游读取目录应按字段提取标题和印刷页码，不必解析长引导点。印刷页码可为罗马数字、带前缀的页码或页码区间，不强制转换为整数，也不直接当作 PDF 物理页索引。

## 给大模型或检索系统的脚标表示

需要先解析语义再去 HTML 标签：

```python
from bs4 import BeautifulSoup
from document_converter.script_witness import linear_cell

# cell_html 是实际输出中的一个单元格 HTML，包含 script-run 来源声明。
node = BeautifulSoup(cell_html, "html.parser")
text, errors = linear_cell(node)
if errors:
    raise ValueError(errors)
print(text)  # 例如 d_{k}、F_{i_{j}}、6.102×10^{4}
```

`linear_cell()` 检查 HTML 声明与结构并输出线性写法，不独自证明原 PDF 上的绑定正确；应先完成独立来源检查。直接用 `get_text()` 会丢失字母脚标角色；不得先去标签再尝试从 `dk` 猜回 `d_{k}`。

科学计数法在可读层保留尾数、底数和指数关系。部分路径会生成 `<data value="6.102e4">`，脚标语义路径则以 `script-run` 保存指数绑定；不能假设每个数都有 `<data>` 属性。需要统一标准数值的消费者必须解析完整数学关系，再执行受控的数值求值，不能把普通相邻数字当指数。

## 分数与单位

正文中有独立横分数线及邻近等号的表达式，使用 `source-expression` 保持分子、分母与等式在同一正文块。原始字形、分数线、等号和操作数边界保存在 `body_expressions`。如公式与图注在同一列且唯一匹配，`figure_id` 指向图锚。 `body_expression_blocks` 提供线性文本及表达式外键。表格边界仍依赖网格几何，正文分式必须完整位于表格外部。

少数斜分数由嵌入字体的分子与斜线组合字形和同位置的分母绘制。当前映射要求确切字体哈希、已辨识的字形 ID 和重合来源坐标。对应 `source-expression` 的显示文字及 `data-source-text` 分别保存可读表达和 PDF 原始文本层字符。尚未辨识的字形继续触发复核。抽取端应消费结构中的 `linear_text`、表达式锚点和复核状态。

`numeric-fraction` 和 `symbolic-fraction` 分别保存数字分数与符号分式的分子、分母、分数线及字形框，`math-generated` 标记新增的表达符号。例 `(5/9)`、`(1+1/2)`、`(β/2)` 保留精确比例，不提前做浮点近似；`((D-d)/(2L))` 对复合操作数加括号，避免优先级变化。原有数字分数接口保持兼容。

`fractions[].kind` 区分 `numeric_fraction` 与 `symbolic_fraction`。两者都必须有原始矢量分数线、完整且居中的上下字形、紧凑的距离与一致尺度；连接网格的线、长线的局部片段、被截断的操作数和额外叠放字形均不能直接接受。识别成功后先作为原子对象参与行列处理，避免分子和分母分属两行或两格。符号分式支持拉丁/希腊字母、数字、平面四则运算及配对括号；不为未识别符号补写语义。新增分式的括号、斜杠等只作表达语法，不能冒充原 PDF 字符。

`fraction_reviews` 保存无法自动编码的局部分式候选及原因。检查器独立重读矢量线和字形；`fraction_encoding_review` 表示可识别的来源分式关系在输出里缺失，`fraction_layout_review` 表示结构记录里仍有待核候选，`fraction_evidence_difference` 表示编码与来源证据不符。没有提示不等于复杂公式已经穷尽识别。

`compound_equation` 记录同一物理单元格中的完整等式。既有分式路径优先。组合识别从短分数线向外归并嵌套操作数，按字形的字号、基线和邻接关系绑定脚标，并核对括号和等式各项的完整性。行内斜杠与括号指数也可由原字形绑定。`fractions` 是此表达式内部的运算证据树，每级保存分数线、分子、分母及各自原生字形 ID，与单元格的既有 `fractions` 字段独立。审计按 `rule_bbox` 定位原单元格，重新构建整式与证据树，并检查 Markdown 锚点归属。

正文中带括号的分式区间可由两段 `fraction_range_part` 与原有分式锚组成。`first_fraction` 指向旧锚，`second_bar` 保存第二条分数线，同一正文块中的外键顺序为开括号、原锚、区间尾部。两段的显示文本与原始字形独立保存，抽取端从 `body_expression_blocks` 取得整个区间及乘法因子。

已有完整转换包可用 `table_refresh.refresh_table_text(source, markdown, pages=[408], recheck_fraction_grid=True)` 仅重建指定物理页。`pages` 省略时沿用全书刷新；指定页必须属于原文档范围。指定页仍从原 PDF 重读字形并重检变化的分数线角色，其他页的结构及 Markdown 正文保持原样，完整审计和分卷同步更新。下游保存的引文及文件指纹需随新 Markdown 更新，不能沿用旧哈希冒充同一版本。

识别成功的单位使用 `unit-expression`，`data-unit` 保存例如 `W/(m*K)` 的 ASCII 写法，`data-unit-ast` 保存乘除及幂次树。结构记录的 `unit` 字段保存同类语法。未知符号或不平衡括号保留原文，不补猜。

## 检查结果

`summary.json` 给出覆盖页数、输入哈希、检查次数、严重级别计数及状态；`findings.jsonl` 是逐条异常。典型状态为 `passed_text_layer`、`review_required`、`differences_found`，不表示任意视觉/语义均已验证。

记录通常含物理页码、表格/单元格位置、区域框、Markdown 行号和来源差异。同一问题可能产生多个记录，不把 finding 数量相加当成错字数量。`--page-limit` 只适合开发抽查，报告会标记覆盖不完整。

## 段落来源与延续

PDF 转换结构文件的每页记录附有 `body_paragraphs`。每项包含物理页内的段落 `id`、`text`、`character_ids` 及 `source_boxes`。每个框定位到一条原生文字行或该段所用的字体片段。上下偏差合并后保留 `tolerances` 及原偏差坐标。表格、已识别的图注和印刷页码各自保留版面归属。

符合跨页延续条件时，下页段落的 `continues` 指向上一物理页的段落 ID 并记录逻辑连接符。读取端可依次连接跨页段落，按原页 id 分别高亮。编号页的印刷页码和物理页标记保持独立显示。
