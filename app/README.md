# LC-RetWidth 混合物峰形预测工作台

LC-RetWidth 用于在反相液相色谱的指定方法下估计各组分的**保留时间（RT，min）**和**半高全宽（FWHM，s）**，并查看模拟峰形和相邻峰分离度。工作台由 Streamlit 提供界面，模型在同一个 Python 进程中运行。当前有两个入口。

| 入口 | 输入 | 数据来源 |
| --- | --- | --- |
| 自定义混合物预测 | 1–10 个分子的 SMILES，选择一套归档方法 | 发布的未校准 ColGeoGNN 权重，提交后实时推理 |
| 论文案例回放 | 固定 B3 样品孔、C03-2 方法、10 个组分 | 论文图 7 的归档预测与实测峰参数，每个组分使用 5 条实测校准记录 |

## 安装和启动

在仓库根目录执行以下命令。使用自己的 Python 环境，复制或检出完整仓库，保留 `app/`、`model/` 和 `data/` 的相对目录结构。新建环境时可运行 `python -m venv .venv`，再用 PowerShell 的 `.\.venv\Scripts\Activate.ps1` 或 macOS、Linux 终端的 `source .venv/bin/activate` 激活。

| 直接依赖 | 用途 |
| --- | --- |
| `streamlit`、`altair` | 界面、交互峰图 |
| `numpy`、`pandas` | 归档数据和推理批次处理、权重集成 |
| `torch`、`torch-geometric` | 加载权重和运行分子图神经网络 |
| `rdkit` | 解析并规范化 SMILES，为库外分子生成构象、分子图和描述符 |

在选定的环境中安装工作台依赖。工作台在 CPU 上推理，可使用 CPU 版 PyTorch。若还需要通过模型命令行在 GPU 上运行，可按机器的硬件和 CUDA 环境选择 PyTorch 安装。[`model/README.md`](../model/README.md) · [原始模型环境清单 `model/requirements.txt`](../model/requirements.txt)

~~~sh
python -m pip install streamlit altair numpy pandas torch torch-geometric rdkit
python -m streamlit run app/app.py --server.address 127.0.0.1 --server.port 8515
~~~

Windows PowerShell 也可以用当前环境里的 Python 调用启动脚本。脚本从 `app/` 启动并加载该目录的 Streamlit 配置。[`app/start.ps1`](start.ps1) · [`app/.streamlit/config.toml`](.streamlit/config.toml)

~~~powershell
.\app\start.ps1 -Python (Get-Command python -ErrorAction Stop).Source
~~~

打开 [http://127.0.0.1:8515/](http://127.0.0.1:8515/)。端口占用时，修改通用命令的 `--server.port` 或给 PowerShell 脚本传入 `-Port`，浏览器使用同一个端口。用启动终端中的 **Ctrl+C** 停止服务。页面默认使用英文，可在标题右侧点击 **中文**。

## 自定义混合物预测

1. 在「分子 SMILES」中每行粘贴一个结构，共 1–10 个非空行。可在 SMILES 后用空格或 Tab 加上分子名，名称中可以有空格。「可见组分」优先显示所填名称，仅填 SMILES 时显示「组分 1」等默认名称。空行会跳过，报错时仍使用原始行号。「填入示例」会载入三个分子，前两个带名称，第三个只填 SMILES。
2. 在「色谱方法」中选择一套归档方法，本次提交的全部组分共用该条件。页面显示方法 ID、柱、柱温、流速和梯度。「梯度程序」列出各节点的时间（min）和 B 相比例（%）。
3. 展开「模型权重选择」，分别勾选保留时间模型和半高全宽模型。每组有 10 份发布权重，界面列出文件名和训练种子，默认全选。只选一份时直接使用该成员的输出，多份时对各组分的同一预测指标取均值。任一组清空时无法提交。
4. 点击「预测峰形」。输入会转换为规范化 SMILES。命中归档结构的分子复用已存构象和描述符，其他分子由 RDKit 现场生成特征。每轮提交记录实际使用的两组权重，下次提交前修改勾选时，上一轮的「结果来源」和 CSV 继续对应上一轮权重。

### 40 套方法和梯度从哪里读取

- 页面按方法 ID 读取 40 套归档条件，覆盖 C18 和 T3 两类柱。每行记录方法 ID、柱、柱温（°C）、流速（mL/min）、梯度 ID，以及模型所用的 74 个有效条件特征（59 个梯度值、柱温和流速、13 个柱特征）。模型载入时补齐 25 个零以匹配训练好的输入维度。[`data/03_model_inputs/zero_shot_method_vectors.csv`](../data/03_model_inputs/zero_shot_method_vectors.csv) · [`model/data.py`](../model/data.py)
- 界面按梯度 ID 关联并按时间排序梯度节点。例如 C03-2 对应 C18、40 °C、1.0 mL/min、G3，G3 最后一个节点为 32 min、5% B。A 相为水，B 相为乙腈，两相均含 0.05%（体积分数）甲酸。梯度节点用于界面和导出，推理直接取库中对应方法的特征向量。[`data/02_dataset/gradient_nodes.csv`](../data/02_dataset/gradient_nodes.csv)

## 论文案例回放

选择「论文案例回放」打开 **B3 / C03-2**，页面直接读取同一次进样的 10 个组分。图 7 的预测来自单独归档的整孔配置，使用 33 个梯度采样点、3 个模型成员，每个组分有 5 条实测校准记录。回放的预测 RT 和 FWHM、实测 RT 和 FWHM、紫外峰高均来自逐峰归档。回放无需调用实时预测模型。[`case_peaks.csv`](../data/07_ten_target_case/case_peaks.csv) · [校准记录 `case_five_supports.csv`](../data/07_ten_target_case/case_five_supports.csv) · [论文分析说明](../analysis/README.md)

在「峰形来源」切换预测、实测参数重建或叠加。预测与实测各按自己的保留时间求峰序、相邻分离度和关键峰对。叠加时关键峰对视图跟随预测，选「实测参数」时跟随实测。

## 峰形、逐峰结果和导出

- **峰形模拟。** 横轴为时间（min），纵轴为相对信号。曲线用高斯函数重建，峰顶为保留时间，两个半高点的间距等于半高全宽。预测峰等高，论文回放用归档紫外峰高（µV）的比例重建实测峰形，关键峰对局部图按该峰对的最高实测峰归一化。点击同色组分按钮可控制显隐，可在全程和关键峰对视图内左右拖动时间轴，局部图的水平线标记半高全宽。图表工具栏可打开全屏。「预测峰线型」默认虚线，也可切换为实线，回放中的实测参数重建曲线使用相反线型。
- **相邻峰分离度。** 每套条件内先按保留时间排列峰，再对每对相邻峰计算 `Rs = 1.18 × 60 × (后一峰 RT − 前一峰 RT) / (前一峰 FWHM + 后一峰 FWHM)`。系数 60 将分钟换算为秒，Rs 无单位。最低相邻 Rs 对应关键峰对，10 峰有 9 对相邻峰。逐峰表按预测峰序排列，下一峰分离度记在较早出峰的组分行。回放的实测相邻关系用实测峰序独立计算。
- **阈值和失败状态。** 「分离度阈值」默认 1.5，可修改，最低预测 Rs 大于或等于阈值时显示「达标」。单组分显示 RT 和 FWHM，整组分离度为「不适用」。无法解析的 SMILES、重复结构、构象构建失败、推理失败或无效模型输出会标记到原始行。成功行仍可查看、导出，整组状态为「预测未齐」，整组最低预测 Rs 和相邻 Rs 留空。
- **CSV 和来源。** 「导出 CSV」按原始输入顺序保存每个组分一行，包括行号、名称、原始和规范化 SMILES、成功或失败状态、失败说明、预测峰序、RT、FWHM、下一峰行号和相邻 Rs。回放另含实测峰序、RT、FWHM、紫外峰高及实测相邻分离度。每行均保存方法 ID、柱、柱温、流速、梯度和全部时间/B 相比例节点、流动相组成、整组最低 Rs、阈值和状态、结果来源、模型版本与对应文件的 SHA-256 校验值。实时结果的 `rt_weight_files` 和 `fwhm_weight_files` 记录实际用到的文件，回放的这两列留空。[`app/peak_data.py`](peak_data.py)

## 接手时常用的文件

| 仓库路径 | 职责 |
| --- | --- |
| [`app/app.py`](app.py)、[`app/i18n.py`](i18n.py)、[`app/style.css`](style.css) | Streamlit 入口、会话状态、双语文案与界面样式 |
| [`app/inference.py`](inference.py) | 模型加载、逐权重校验、分子准备、批次推理与失败回退 |
| [`app/peak_data.py`](peak_data.py)、[`app/charts.py`](charts.py) | 共享数据类型、方法目录、回放读取、峰序和 Rs、CSV、峰图 |
| [`model/predict.py`](../model/predict.py)、[`model/data.py`](../model/data.py) | 发布模型的命令行入口和批次数据装载 |
| [`model/weights/`](../model/weights/)、[`model/checkpoint_sha256.json`](../model/checkpoint_sha256.json) | RT 和 FWHM 各 10 份权重及文件校验清单 |
| [`model/preprocessing.json`](../model/preprocessing.json)、[`model/molecular_graphs.npz`](../model/molecular_graphs.npz)、[`data/03_model_inputs/molecular_descriptors.csv`](../data/03_model_inputs/molecular_descriptors.csv) | 训练数据预处理参数、441 个归档结构的分子图缓存和描述符 |
| [`data/02_dataset/`](../data/02_dataset/)、[`data/03_model_inputs/`](../data/03_model_inputs/)、[`data/07_ten_target_case/`](../data/07_ten_target_case/) | 梯度节点、归档方法和模型输入、图 7 逐峰数据及校准记录 |
| [`app/tests/test_workbench.py`](tests/test_workbench.py) | 工作台自动化核验 |

## 运行测试和核对结果

在仓库根目录使用装有工作台依赖的 Python。测试使用标准库 `unittest`，无需额外安装测试包或启动浏览器。现有用例覆盖 40 套方法、B3 回放、峰形半高点、Streamlit 图表数据、库外结构、多组分、部分失败、两组权重的独立选择和命令行结果对照。

~~~sh
python -m unittest discover -s app/tests -v
~~~

也可从页面和命令行独立核对。

| 检查 | 预期结果 |
| --- | --- |
| 回放 B3 / C03-2 | 10 峰，各有 9 对相邻峰。预测和实测的关键峰对均为 F6448-2090 / F6443-9747，最低 Rs 分别约 2.726793 和 3.037677。导出 10 行组分数据，包含实测紫外峰高。对照 [`case_adjacent_pairs.csv`](../data/07_ten_target_case/case_adjacent_pairs.csv) |
| 自定义输入 `CC(=O)Nc1ccccc1`，条件 C03-2，两组全选 | 乙酰苯胺的 RT 约 7.495109 min、FWHM 约 3.604254 s。只改 RT 权重时，同一输入的 FWHM 保持一致 |
| 同一结构与方法，两组都只选种子 42 | RT 约 8.367143 min、FWHM 约 4.240173 s。导出权重分别为 `rt_42.pt` 和 `fwhm_42.pt` |

命令行对照使用同一套发布权重，依次运行全选和种子 42。

~~~sh
python model/predict.py --smiles "CC(=O)Nc1ccccc1" --method C03-2
python model/predict.py --smiles "CC(=O)Nc1ccccc1" --method C03-2 --seeds 42
~~~

## 接手开发：多条件推荐

这是拟议功能。计划在现有 Streamlit 入口增加 2–10 个分子的多条件推荐。用户随仓库另行交接单文件 `SFC-Predictor-v0.1-交互演示.html`，可直接离线打开，其模拟结果可参考候选选择、排名、筛选、详情和导出的交互。仓库另有 [`tools/condition_recommender.html`](../tools/condition_recommender.html)，用内嵌数据筛选已有分子或回放归档示例。

### 开发交接清单

1. **候选条件。** 复用 `load_methods()` 的方法目录，按柱、柱温、流速和梯度从 40 套归档方法中筛选候选并显示数量。提交时锁定两组实际选中的权重，供整轮候选共用。[`app/peak_data.py`](peak_data.py) · [`app/app.py`](app.py)
2. **分子特征和批次推理。** 复用 `Predictor` 的权重缓存和结构准备。每个分子的图和描述符只准备一次，将分子与候选方法组合成最多 400 条请求，通过现有数据装载器按批推理，再按方法拆回每个组分的 RT 和 FWHM。复用当前请求粒度的临时构象管理。[`app/inference.py`](inference.py) · [`model/data.py`](../model/data.py)
3. **排名与失败处理。** 每个候选按自己的预测 RT 排序，复用 `adjacent_pairs()` 计算相邻 Rs。按最低预测 Rs 从高到低排名，同分按方法 ID 升序。任何组分缺峰时标记该候选失败并退出排名。没有预测达标的条件时，仍显示有效候选的排名、最高分和未达标状态。
4. **候选详情和导出。** 点开候选后复用全程峰图、关键峰对放大和逐峰表。导出候选 ID、完整方法条件、分数、阈值和状态、实际使用的两组权重与数据来源。[`app/charts.py`](charts.py) · [`app/app.py`](app.py)

### 归档验收用例

在仓库根目录执行以下命令，回放 D2 混合物在固定 25 °C、1.0 mL/min、G3 下的两套归档候选。

~~~sh
python analysis/benchmark.py rank-mixture D2 --gradient G3 --temperature 25 --flow 1.0
~~~

| 预测排名 | 方法 | 色谱柱 | 最低预测 Rs | 归档最低实测 Rs |
| --- | --- | --- | ---: | ---: |
| 1 | C03 | C18 | 1.104 | 2.873 |
| 2 | C13-2 | T3 | 0.189 | 1.038 |

默认阈值 1.5 下两套条件的预测均未达标，仍应显示 C03 为最高分候选，并按预测分数保留两项排名。归档实测值用于复查。论文对 13 组十组分混合物的推荐回顾来自独立训练的整孔归档模型，用于验收归档回放和排名逻辑。发布权重的实时推荐表现需要用该权重另行评估。[`data/SI_condition_recommendation/ten_target_candidates.csv`](../data/SI_condition_recommendation/ten_target_candidates.csv) · [归档复查方法](../analysis/README.md)
