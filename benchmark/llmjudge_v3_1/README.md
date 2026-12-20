# LLMJudge v3.1 课程版

> Source-only distribution. Run commands from this folder. Private records, source reports and generated outputs are excluded. The original verify.py requires both original inputs, records/ and the matching scholar/ and seed/ reference outputs.

Python 3.10 或更新版本，仅依赖标准库。每份报告单独生成 HTML、JSON、30 项检查表、证据及结论 CSV。分值为 0.0 到 1.0 的 11 个离散值，评分器拒绝步长不符或越界的输入。每维五项相加后乘该维满分并除以 5，内部用整数十分位累计，避免浮点误差。细粒度分值是对话评审判断，不代表统计精度。

本次复用与文件内容指纹一致的逐条核查记录，重新评定各检查点，未调用外部裁判 API。保留评分与权重。完成 30 项评分后始终计算总分，核查提示记录在 issues 中，不再重复扣分。输入指纹错误或分值非法仍会报错。HTML 的三个研究方向归纳按栏目关联到卡片，卡片不是唯一施引论文，页面没有原始全文匹配日志。页面解析器只支持本次 Seed 模板。

在解压目录使用 PowerShell 执行下列命令。将原始输入放在该目录，输出路径应尚不存在。

## 新调查包

如需新的外部模型评审，可通过 JUDGE_BASE_URL 和 JUDGE_API_KEY 配置受信任的 OpenAI 兼容接口。仅在明确允许将调查材料发送给该接口时执行。此入口用模拟响应测试过，未连接真实服务。llmjudge_v2.py 复用于解析、标签核对和网络请求，不调用其项目评分器。

```powershell
python new_review.py new.zip --model "模型名称" --record new_record.json
python judge31.py new.zip --record new_record.json --out new_result
```

电子表格列名为中文，编码 UTF-8 BOM。
