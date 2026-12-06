# 个人学术写作风格档案（严格限定正式已发表作品）

> **语料范围声明**：本档案严格且仅基于王樵之正式同行评议已发表作品提炼，**不混入任何未发表手稿、重构草稿或他人论文**。  
> 随时可将正式发表 PDF 放入 `/opt/drover/research_engine/styles/published_papers/` 并运行 `research_engine distill-style` 升级为全文级风格档案。

## 纳入统计的正式已发表作品
1. **IEEE GLOBECOM 2023（一作）**：*Variational Message Passing Receiver Design for Integrated Sensing and Massive Connectivity*（DOI: `10.1109/GLOBECOM54140.2023.10437561`，当前已读官方完整摘要）
2. **IEEE Wireless Communications Letters 2023（一作）**：*A Bayesian Approach to Communication-Driven SLAM Based on Diffuse Reflection Model*（DOI: `10.1109/LWC.2023.3271321`，当前已读官方完整摘要）
3. **Physical Communication 2025（共一）**：*ADMM-RMCBF-Net: A neural network decision for distributed robust multi-cell beamforming*（Vol. 70, Article 102620, DOI: `10.1016/j.phycom.2025.102620`，当前已核实题录与框架定位；放入 PDF 后可补全文句法特征）

---

## 核心个人写作 DNA（提炼自真实已发表文本）

1. **开篇直接立价值与核心矛盾，零宏大空话**
   - 典型节奏：第 1 句用精准系统收益定锚（如 *"...can potentially provide not only ..., but also ..."* 或 *"...can provide high-precision ... based on ..."*），第 2 句紧接具体物理/系统约束转折（*"However, due to ..., ... is a natural choice ... In this case, ... is clearly a challenging problem."*），直接落到具体研究问题。
   - **禁忌**：禁止 *"With the rapid development of..."*、*"In recent years, ... has witnessed tremendous progress..."* 等空洞开场。
2. **问题建模优先：先数学/概率重构，再清晰模块化拆解**
   - 习惯先交代底层模型重构（如 *"by introducing auxiliary variables properly, we reconstruct the probability model of the system"*），再以干净的 3–4 步递进或显式模块列表展开（*"We first ..., then ..., and finally ..."* 或 *"consisting of four modules, namely ..., designed based on ..., respectively"*）。
   - 每个模块必须锚定其背后的数学/算法原理，**绝不写工程流水账或技术报告式堆砌**。
3. **适用边界显式化、实验结论极度克制**
   - 主动写清覆盖的场景与前提（如 *"applied to both planar and non-planar ..., as well as single-user and multi-user scenarios"*）。
   - 结果陈述平实客观（*"Numerical/Simulation results show/demonstrate that the proposed design can obtain high-accuracy ... as well as improved performance of ..."*），**不使用浮夸形容词**（禁 `groundbreaking`, `revolutionary`, `seamlessly`, `dramatically`, `unprecedented`, `delve`, `tapestry`, `pivotal`, `underscores`）。
4. **句法密度与节奏**
   - 句式紧凑、因果链显式（`due to / in this case / by introducing / respectively / as well as`），段落内部严格按「物理背景 → 瓶颈约束 → 数学重构 → 分步机制 → 场景边界 → 实证结果」推进。

---

## 融合使用规则（每次写作强制执行）
- **本档案负责**：作者声音、逻辑密度、数学建模推进节奏、边界诚实度与反 AI 味克制感。
- **同方向范文风格（动态蒸馏）负责**：目标会议与细分领域的叙事习惯、摘要/引言信息编排、Related Work 流派归类、必做消融结构与审稿防线。
- **二者必须同时输入写作阶段，缺一不可**。

## 严禁写成实验报告（顶会论文体裁红线）
0. **RSS 2027 假设驱动与主线叙事铁律（2026-12-05 结合新版 Overleaf `_RSS2027_RoboRAS.pdf` 与王哲雄转发 RSS 评审风向修订）**：
   - 按 **Extended Abstract / Letter（5–6 页双栏，`--layout two`）** 节奏撰写：**先写大格局与领域根本矛盾，再顺滑收拢到具体可验证的小问题并给出实证**，全篇服务单一主线。
   - 引言中用醒目、可证伪的 **1 条（最多 2 条）`核心假设（Hypothesis）`** 块收口，**不列传统“主要贡献 1/2/3”清单**，改为用一段连贯文字说明如何检验该假设。
   - 标准二图节奏：**图 1（全链路说明图）放第 2 页，图 2（核心结果图）放实验结果部分**；绝不把结果图放第 1 页顶部。
   - **除实验结果节外，摘要、引言、相关工作、方法与结论不批量堆具体数值**，改用物理现象叙述；实验优先用真实数据集对比，有真 insight 再写不硬凑；`结论` 与 `局限与未来工作` 分节收尾。
   - **彻底清除中文 AI 腔**（禁用“为此，本文提出”“这直指……根本科学问题”“围绕上述追问”“清晰地勾勒出”“极具说服力”“颇具启发性”“一举归零”“全面崩塌”“彻底根除”“严丝合缝”“有机统一”等套话），行文平实克制。
1. **禁止工程/项目报告头**：正文开头严禁出现 `Target Track:`、`Open-Source Backend:`、`Stage-X`、`Scope Statement:` 或内部版本号。
2. **紧凑有力摘要（150–230 词）**：只讲清痛点矛盾 → 核心数学机理 → 最硬核代表性结论，严禁把全量消融数字和括号免责塞进摘要。
3. **连贯学术叙事散文，拒绝报告体清单**：Related Work 必须写成 2–3 段按技术流派评述的完整散文（配充分真实文献引用，≥25 篇），绝不只放“一句话 + 一张表”；实验节围绕科学问题命名与分析，**严禁用 `(E1)/(E2)` 编号小节或 `Key takeaways: 1. 2. 3.`**。
4. **纯数学与算法表达**：严禁正文泄漏 `.py` 文件名、`_kernel` 函数名、CLI 参数或 pytest 路径；伪代码用数学符号书写。
5. **诚实自信不碎嘴道歉**：局限与适用边界在 Limitations 自然段客观交代一次即可，严禁每两句话插一句 `*Scope note*` 或括号免责声明。
