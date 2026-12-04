# eprj3diff

嘉立创EDA 专业版（JLCEDA Pro）`.eprj3` 文件夹工程的**语义变更对比工具**。

参赛话题：`#嘉立创EDA AI生态热身赛`

> 赛事：AI驱动硬件开发工具生态热身赛 · 参赛赛道：**工具生态赛道**（CLI / CI 脚本）
> 立项时间：2026-12-04（赛事 2026-12-03 开始后的第 2 天），Git 提交历史即开发记录。

把两个版本的工程文件夹丢进去，输出人话版变更报告：谁被删了、谁挪了、位号改了什么、导线少了多少。支持 Markdown 与 HTML 两种输出，可作为 CI 步骤在 Pull Request 里自动跑。

> 解决的问题：`.eprj3` 是纯文本工程，`git diff` 能看到上千行记录变更，但没人读得懂。这个工具把「记录行差异」翻译成「工程变更」。

---

## 为什么不是普通的文本 diff

`.eprj3` 的一个图元跨多条记录，且有多处不符合直觉的真实行为，直接做文本行对比会产生大量误导性结果。本项目在实现中逐条核实并处理了以下情况：

| 现象（真机实测） | 文本 diff 的后果 | 本项目的处理 |
|---|---|---|
| 删除器件后，盘上留下**空壳 COMPONENT**（同 id，`partId`/`x`/`y` 全缺失） | 「删除」被误报成「移动到原点」 | 识别空壳并剔除，正确判为删除 |
| 器件属性分散在 COMPONENT 与多条 ATTR 记录，ATTR 以 `parentId` 归属 | 属性变更完全看不见 | 按 `parentId` 归并到器件 |
| 真实器件的 `attrs.DeviceName` 常为 `null`，器件身份落在 `partId`（如 `RES2K3*3*1MM.1`） | 器件名全空，报告无法辨认 | 回退取 `partId` 去子部件后缀 |
| `WIRE` 记录载荷只有 `zIndex`，**几何在 `LINE` 记录**上（`lineGroup` 指向 WIRE） | 导线变更无从统计 | 改从 `LINE` 抽取线段几何 |
| `WIRE` 载荷只有 `zIndex`，**网络名是挂在导线上的 `ATTR`**（`key` 为 `NET`、`value` 是网络名、`parentId` 指向该 WIRE） | 按 `payload.net` 或找 `NETLABEL` 都会得到全零，网络层静默漏报 | 读 `ATTR` 中 `key` 为 `NET` 的记录，按 `parentId` 关联到导线 |
| 一个 `.esch2` 是**多文档**文件，每段以 `DOCHEAD` 开始 | 库符号内部图元被当成图面内容 | 按 `DOCHEAD` 分段，只取 `SCH_PAGE`/`PCB` |
| 未标注器件的位号值为 `null` | 位号被写成字符串 `"None"` | 归一化为空串 |

---

## 安装与使用

无第三方运行时依赖，Python 3.10+。**不做任何安装也可直接运行**：

```bash
git clone https://github.com/7vLLL/eprj3diff.git
cd eprj3diff

# 分析单个工程结构
python -m eprj3diff analyze examples/real-case/v1

# 对比两个版本，输出 Markdown
python -m eprj3diff diff examples/real-case/v1 examples/real-case/v2

# 同时输出 Markdown 与 HTML
python -m eprj3diff diff examples/real-case/v1 examples/real-case/v2 \
    -o change-report.md --html change-report.html
```

如需 `eprj3diff` 命令（可选，要求环境内有 setuptools）：

```bash
pip install -e .
eprj3diff diff <旧版本目录> <新版本目录> -o report.md --html report.html
```

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 执行成功（无论是否有变更） |
| 2 | 参数错误、路径不存在或不是文件夹 |
| 3 | 目录里没有任何 `.esch2` / `.epcb2` / `.epan2` 源文件 |
| 4 | 存在变更，且启用了 `--fail-on-change` |

CI 里想让「原理图有改动就拦住合并」：

```bash
python -m eprj3diff diff old/ new/ --fail-on-change -o report.md --html report.html
```

### 坏行与数据完整性

解析器遇到无法解析的行不会崩，但**也不会静默丢掉**：会在 stderr 打出跳过的行数与样例，报告页眉也会写「跳过 N 行无法解析的记录」。这样结论的可信度是可判断的，而不是看起来干净实则少算。

### 安装注意

`pip install -e .` 需要环境内已有 setuptools；装完若提示 `eprj3diff.exe` 所在目录不在 PATH，说明用的是 Python 自带的 Scripts 目录未加入环境变量——此时直接用 `python -m eprj3diff` 即可，功能完全一致，不受 PATH 影响。

---

## 可复现测试案例

以下 7 个案例全部使用仓库自带数据，不需要客户端、不需要网络、不需要额外安装。耗时均不足 1 秒。

| # | 命令 | 预期结果 |
|---|---|---|
| 1 | `python -m eprj3diff diff examples/real-case/v1 examples/real-case/v2` | 输出 **8 条变更**：新增器件 1（`TE-D`）、删除器件 1（`C1`）、移动器件 1（`R1` 至 100,260）、旋转 1（`R1` 0°→180°）、位号 1（`U1`→`U2`）、导线 3（新增 1 段／移除 4 段／拓扑提示 1 条） |
| 2 | `python -m eprj3diff diff examples/real-case/v1 examples/real-case/v1` | **0 条变更**，末行写「两个版本在器件层、网络标签层、导线层均无差异」 |
| 3 | `python -m eprj3diff analyze examples/real-case/v1` | 列出 5 个源文件（`panel` 2 条、`pcb` 各 2 条、`sch/Schematic1` 90 条、`sch/Schematic2` 487 条）；**器件 3 个**；**图框符号 2 个**（不计入器件） |
| 4 | `python -m unittest discover -s eprj3diff/tests` | `Ran 27 tests` ... `OK` |
| 5 | `python -m eprj3diff analyze examples/real-case/nope` | 退出码 **2**，stderr 提示「工程目录不存在」，不出现 traceback |
| 6 | `python -m eprj3diff analyze <空目录>` | 退出码 **3**，提示目录内没有 `.esch2 / .epcb2 / .epan2` 文件 |
| 7 | `python -m eprj3diff diff examples/real-case/v1 examples/real-case/v2 --fail-on-change; echo $?` | 退出码 **4**（CI 用：有变更即失败） |

案例 1 与案例 3 的数字来自 JLCEDA Pro 4.1.78 实际生成的工程，不是构造数据。案例 1 中「导线 3」一项的具体原因：v2 删除了 `C1`，而 `C1` 恰好落在导线上，客户端把相邻 4 段自动合并为 1 段——总长仍为 270、段数由 5 降为 2，工具据此判定「电气连接可能未改变」并给出拓扑提示。

案例 1 的完整输出见 [`docs/report_real.md`](docs/report_real.md) 与 [`docs/report_real.html`](docs/report_real.html)。

## 报告内容

三层结构，缺一层都可能导致评审漏看：

1. **器件层** — 新增／删除／移动／旋转／镜像／位号变更／属性变更
2. **网络标签层** — 网络名的新增、移除、同名标签数量变化
3. **导线几何层** — 导线段数、总长度、线段增删

示例输出见 [`docs/report_real.html`](docs/report_real.html)（真实工程对比结果）。

---

## 实体对齐规则

对比的核心是「怎么认定两个图元是同一个」。本项目采用三层策略，从严到松：

1. **图元 id**（`id` 字段）—— 同一工程的两个版本之间稳定，是唯一能正确识别「移动」的键
2. **位号** —— 跨工程独立导出时 id 不通用，退化为位号匹配
3. **剩余部分** —— 判为新增或删除

> 关键设计约束：**位置不参与对齐**。位置变化本身是要检测的变更项，写进对齐键会让「移动」退化成「删除 + 新增」。此为回归测试锁定项（`test_moved_component_is_not_add_remove`）。

本工具**不使用字符串相似度或任何模型推断**做对齐，全部为确定性规则，同一输入必然得到同一输出。

---

## 已知限制

诚实列出，避免误用：

1. **网络连通性未推导**。当前网络层统计的是「网络标签」，不是「电气网络」。要从导线几何 + 引脚坐标推导真实网表，需要图论求解，属 v2 范围。因此「某电阻从 VCC 改接到 GND」这类**纯连接关系变更**在 v1 中检测不到（除非伴随标签或器件变化）。
2. **PCB 层仅做文件级统计**。`PAD_NET`、覆铜、层叠的语义对比未实现。
3. **不解析 BLOB**（位图）与字体，仅按记录计数。
4. **对 `.eprj` / `.eprj2`（SQLite 单文件格式）不支持**，只支持文件夹化的 `.eprj3`。
5. **坐标不做单位换算**。原理图为 10 mil 单位、PCB 为 mil，报告中按原始数值输出，跨类型比较无意义。

---

## 质量保证

- 27 项单元测试，覆盖记录解析、空载荷容错、多文档分段、空壳器件剔除、四类变更识别、位号回退对齐、导线几何、无差异零误报、入参异常与坏行计数
- 全部断言为确定性纯函数，不依赖网络与编辑器
- 真实工程样本（`examples/real-case/`）由 JLCEDA Pro 4.1.78 实际生成，非手工伪造

```bash
python -m unittest discover -s eprj3diff/tests -v
```

---

## 目录结构

```
eprj3diff/
├── eprj3diff/
│   ├── eprj3diff.py        # 解析器 + 对齐 + 对比 + 报告（单文件，无依赖）
│   └── tests/test_diff.py  # 27 项单元测试
├── examples/real-case/     # 真实工程双版本样本（v1/v2）
├── docs/                   # 真实对比结果：report_real.md 与 report_real.html
├── .github/workflows/      # CI：测试 + 变更报告
├── 验收表.md               # 29 项验收 + 7 个可复现案例 + 未达项
├── 报名与提交指南.md       # 报名流程、推送命令、演示视频脚本
├── 数据清单.md             # 各目录用途与版本库归属
├── 嘉立创EDA热身赛_选题方案.md
├── LICENSE
└── pyproject.toml
```

## 许可

MIT，见 [`LICENSE`](LICENSE)。
