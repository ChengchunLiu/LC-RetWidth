# LC-RetWidth 混合物峰形预测

在 Windows PowerShell 中用本机 SFC 环境启动。启动后打开 [本机工作台](http://127.0.0.1:8515)。

```powershell
& 'D:\Jupyter\LC-RetWidth\app\start.ps1'
```

`-Python` 可指定已有 Streamlit、Altair 与模型依赖的 Python 解释器。`-Port` 可指定本机端口。按 Ctrl+C 结束服务。

## 两个入口

- 自定义混合物预测读取 1–10 行 SMILES，名称可用 Tab 分隔。选定一套方法后，对所有组分预测保留时间和半高全宽。每个预测值来自相应端点的 10 份发布权重。库内分子使用已归档的构象，库外结构现场生成分子图。[模型说明](../model/README.md)
- 论文案例回放读取 B3 孔在 C03-2 条件下的 10 条归档峰参数。预测来自图 7 的三模型集成，每个组分使用了 5 条实测校准记录。[逐峰参数](../data/07_ten_target_case/case_peaks.csv) · [分离度明细](../data/07_ten_target_case/case_adjacent_pairs.csv)

两种入口共用峰形模拟、按出峰排序的结果表和 CSV 导出。全程图以分钟为横轴，关键峰对可单独放大，水平线标示半高全宽。预测曲线等高，回放的实测曲线按归档紫外峰高重建。

宽度字段以秒记录。分离度使用相邻两峰的时间差，换算为秒后乘 1.18，再除以两峰半高全宽之和。页面以最低相邻分离度与阈值 1.5 比较。部分预测失败时保留成功行和详细失败状态，整组最低分离度留空。导出记录所用方法、梯度节点、数据来源和模型版本。

## 本地核验

从项目根目录执行。

```powershell
& 'D:\Anaconda\envs\SFC\python.exe' -m unittest discover -s app/tests -v
```
