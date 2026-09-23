# 基于国标分区衰减、有限断层几何与多源不确定度的地震预警烈度估算方法

**作者**：　　**单位**：　　**日期**：2026-08-02

---

## 摘要

地震预警系统中，烈度是用户判断灾害程度的核心指标，但不同平台对同一地震给出的烈度往往差异显著，其根源在于衰减模型、震源处理、场地校正与不确定度表达的口径不一致。本文提出一套面向工程应用的地震预警烈度估算方法：以现行国家标准 GB 18306—2015《中国地震动参数区划图》四分区地震动衰减关系为物理先验，采用"点源—线源"smoothstep 连续过渡的震源几何模型；断层几何取自 GEM 全球活动断层库（2603 条折线），按距离似然、滑移率与俯冲逆冲先验对多候选做概率加权，并逐候选计算地震动、在对数域混合（lgY_mix=ΣpᵢlgYᵢ，叠加最坏候选保守约束）；USGS 震源机制解延迟更新（50 km/10 min/0.5 级容差）采用高权重融合并输出走向冲突标记，配套方位不确定度椭圆兜底；场地效应采用 Vs30 四级回退与 PGA/PGV 独立放大（实测钻孔约束 2024 版 → 全球混合模型 → 地貌代理 → 默认基岩）；配套深源连续过渡修正、震级更新抖动控制、**震源分区** 40 km 缓冲混合、远场连续感知淡出与近场 1.2g 饱和；最终按 GB/T 17742—2020 映射为仪器烈度，并以一阶误差传播合成多源标准差 σ 与超越概率 P(I≥T)。验证表明：墨江 M4.9 远场 375 km 处烈度为 0（与主流平台一致）；漾濞 M6.4 近场 8.6 km 计算烈度 8.7（官方仪器烈度 8.4）；汶川 M8.0 引入线源包络后北川烈度由点源的 5.2 提升至 8.1、青川由 3.8 提升至 6.6；土耳其 2023（两次）、尼泊尔 2015、东日本 2011 四个特大地震的 GEM 加权走向全部通过构造校验，16 个城市 15 个通过（博卡拉为已知保守高估）；基于 1494 个实测台站、1559 条 PGA/PGV 记录（含芦山 51BXD、玛多大武、汶川清平、泸定 T2471 等新扩充的中国强震台网文献样本）的残差对照表明，PGA 事件平均对数偏差 +0.03、PGV 系统性偏低 +0.21（区域×距离残差模型修正后），主要误差源为场地效应与中远场路径。系统单点热调用 0.47 ms、M8 网格（约 1.3 万点，warm）14.6 ms，满足地震预警实时性要求。

**关键词**：地震预警；仪器烈度；有限断层；活动断层库；概率加权；场地效应；不确定度合成；GB/T 17742—2020

## Abstract

Intensity is the core indicator for users to perceive earthquake damage in an early warning system, yet different platforms often report inconsistent intensities for the same event due to divergent attenuation models, source treatments, site corrections, and uncertainty representations. This paper proposes an engineering-oriented instrumental-intensity estimation method for earthquake early warning. It adopts the four-zone ground-motion attenuation relations of the Chinese national standard GB 18306—2015 as the physical prior and introduces a point-source to line-source continuous transition model based on the smoothstep weighting function. Fault geometry is taken from the GEM Global Active Faults Database (2,603 polyline segments) with probabilistic weighting over multiple candidates using distance likelihood, slip-rate prior, and a subduction-thrust prior for large events; per-candidate ground motions are mixed in log space with a conservative worst-case bound; delayed USGS focal-mechanism updates (tolerances: 50 km / 10 min / 0.5 magnitude) are fused at high weight with source-conflict flags, alongside an azimuth-uncertainty ellipse fallback. Site effects are handled by a four-level Vs30 fallback chain (borehole-constrained 2024 model, global hybrid model, geomorphology proxy, and default bedrock). The pipeline further includes continuous deep-event correction, magnitude-update jitter control, a 40 km source-zone boundary blending buffer, continuous far-field perception fade (replacing hard truncation), and a near-field 1.2g saturation cap. Ground motions are finally mapped to instrumental intensity following GB/T 17742—2020, with a first-order error-propagation total standard deviation σ and exceedance probabilities P(I≥T). Validation shows that the intensity of the Mojiang M4.9 event at 375 km is 0, consistent with mainstream platforms; the near-field (8.6 km) intensity of the Yangbi M6.4 event is 8.7 versus the officially reported 8.4; for the 2008 Wenchuan M8.0 earthquake, the line-source envelope raises the estimated intensity at Beichuan from 5.2 (point source) to 8.1 and at Qingchuan from 3.8 to 6.6. Weighted strikes from the GEM database pass tectonic checks for four great earthquakes (Turkey 2023×2, Nepal 2015, Tohoku 2011), and 15 of 16 city checks pass. Residual analysis on 1,559 PGA/PGV records from 1,494 stations (including newly added China strong-motion records from the 2013 Lushan 51BXD, 2021 Maduo Dawu, 2008 Wenchuan Qingping, and 2022 Luding T2471 stations) yields an event-averaged log-PGA bias of +0.03 and a systematic PGV underestimation of +0.21 after a region/distance residual-model correction, with site effects and mid-to-far-field path as the dominant error sources. The system costs 0.47 ms per point (warm) and 14.6 ms for an M8 grid of about 13,000 points (warm), meeting real-time early-warning requirements.

**Keywords**: earthquake early warning; instrumental intensity; finite fault; active fault database; probabilistic weighting; site effect; uncertainty propagation; GB/T 17742—2020

---

## 1 引言

地震预警（Earthquake Early Warning, EEW）利用震源附近台网先于破坏性地震波到达目标区域的时间差，在震动来临前发布警报。烈度是衡量地面震动强弱与破坏潜力的物理量，预警消息中"预估烈度"直接决定用户是否采取避险行动，因此其计算口径的科学性与一致性至关重要。然而，不同平台对同一地震给出的烈度往往差异明显。例如，2026 年 7 月 31 日云南普洱市墨江县 M4.9 地震，第三方平台对震中距约 375 km 的四川攀枝花给出的烈度为 0（无感），而若干经验公式给出约 1.2，这一差异直接影响预警触发与用户信任。

传统烈度估算主要有两类途径：一是宏观烈度衰减关系，通过震级与距离直接回归烈度（如汪素云等，2000），优点是直观，缺点是无法反映场地差异与有限断层几何；二是仪器烈度，将衰减模型预测的峰值加速度（PGA）、峰值速度（PGV）按国家标准映射为仪器烈度（GB/T 17742—2020），物理含义明确，但依赖可靠的地震动衰减模型。国内外研究与实践表明（明小娜等，2021），仪器烈度与宏观烈度在多数台站吻合，偏差在 ±1 度以内的比例可达 93.75%，适合作为预警系统的烈度计算依据。

针对上述问题，本文构建了一套"物理先验—震源几何—场地效应—不确定度—国标映射"五层烈度估算管线，主要贡献包括：

（1）以 GB 18306—2015 四分区地震动衰减关系为物理先验，**按震中所在构造区**自动选择衰减系数，并支持可配置的高频介质吸收项、远场连续感知淡出（取代硬截断）与近场物理饱和；

（2）将震源几何从"固定走向示例库 + 固定 2 倍包络"升级为"GEM 全球活动断层库多候选概率加权 + 震级相关包络系数 κ(M) + USGS 机制解延迟更新 + 方位不确定度椭圆兜底"，并用 smoothstep 实现点源到线源的连续过渡，避免固定阈值切换造成的烈度场突变；

（3）引入 Vs30 四级回退（实测钻孔约束 2024 版优先）、深源修正连续过渡（60～100 km 主修正、30～120 km 不确定度标记）、震级更新抖动控制（0.2/0.3 阈值）与分区边界 40 km 缓冲混合，提升结果稳定性；

（4）将不确定度从单一衰减标准差升级为一阶误差传播的多源 σ 合成，并输出超越概率 P(I≥T)；同时建立实测台站 PGA/PGV 对照库（10 事件、1494 台站、1559 条记录），形成"预测—实测"残差闭环。

## 2 方法

### 2.1 总体架构

系统接收多源地震事件（中国地震预警网/日本气象厅经第三方通道、P2P、USGS 等），解析震级、震中、深度后，对每个监控目标点依次执行：震级口径归一化 → 震级更新抖动控制 → 震源几何建模（点源/线源，GEM 断层候选概率加权）→ **震源（震中）分区判定**（含边界缓冲混合）→ Vs30 分级回退与场地放大 → PGA/PGV 衰减预测 → 深源修正与近场饱和 → 远场连续感知淡出 → 仪器烈度映射 → 多源 σ 合成与超越概率。网格场景先按震级与破裂包络确定动态剪枝范围，再以 NumPy 向量化批量计算。全管线部署于单台 1 GB 内存服务器，实测满足单点 <3 ms、数万点网格 <50 ms 的性能指标。

### 2.2 物理衰减基底：GB 18306—2015 四分区模型与远场处理

本文采用《中国地震动参数区划图》（GB 18306—2015）编制过程中建立的衰减关系（俞言祥等，2006）：

$$\lg Y = A + B M + C\lg(R + D e^{E M}) \qquad (1)$$

式中：Y 为地震动参数（PGA，cm/s²；PGV，cm/s）；M 为面波震级；R 为震中距（km）；A、B、C、D、E 为回归系数，按震级分段（M≤6.5 与 M>6.5 采用不同的 A、B）并按分区与长/短轴分别给定。官方建议适用范围为 M=4.5~8.0（中强地震区 4.5~7.0）、R=0~200 km、基岩场地（Vs30≥500 m/s）。模型按地震区带将中国大陆划分为四个构造区：东部强震区、中强地震区、新疆区与青藏区，本文采用内置近似多边形自动判定分区，并允许配置覆盖。表 1 给出四分区烈度衰减标准差，表 2、表 3 给出四分区 PGA 与 PGV 长轴系数（震中距近似采用长轴，俞言祥等，2006）。

**表 1 四分区烈度衰减标准差 σ（GB 18306—2015 表 1）**

| 分区 | 长轴 σ |
|---|---|
| 东部强震区 | 0.5826 |
| 中强地震区 | 0.5200 |
| 新疆区 | 0.5924 |
| 青藏区 | 0.6636 |

**表 2 四分区 PGA 长轴衰减系数（M≤6.5 / M>6.5）**

| 分区 | A | B | A′ | B′ | C | D | E |
|---|---|---|---|---|---|---|
| 东部强震区 | 1.979 | 0.671 | 3.533 | 0.432 | −2.315 | 2.088 | 0.399 |
| 中强地震区 | 2.417 | 0.498 | 3.706 | 0.298 | −2.079 | 2.802 | 0.295 |
| 新疆区 | 1.791 | 0.720 | 3.403 | 0.472 | −2.389 | 1.772 | 0.424 |
| 青藏区 | 2.387 | 0.645 | 3.807 | 0.411 | −2.416 | 2.647 | 0.366 |

**表 3 四分区 PGV 长轴衰减系数（M≤6.5 / M>6.5）**

| 分区 | A | B | A′ | B′ | C | D | E |
|---|---|---|---|---|---|---|
| 东部强震区 | −0.363 | 0.791 | 1.437 | 0.513 | −2.103 | 2.088 | 0.399 |
| 中强地震区 | 0.093 | 0.621 | 1.640 | 0.382 | −1.889 | 2.802 | 0.295 |
| 新疆区 | −0.547 | 0.840 | 1.310 | 0.554 | −2.181 | 1.772 | 0.424 |
| 青藏区 | −0.064 | 0.766 | 1.714 | 0.491 | −2.205 | 2.647 | 0.366 |

注：A、B 为 M≤6.5 系数，A′、B′ 为 M>6.5 系数；C、D、E 两段共用；σ（PGA）=0.236，σ（PGV）=0.271。

（1）**高频介质吸收项**：为满足远场对数衰减连续平滑，支持在式（1）基础上叠加介质吸收项

$$Y' = Y \cdot 10^{-D_{\mathrm{abs}} R_{\mathrm{hyp}}} \qquad (2)$$

式中 R_hyp 为震源距（km），D_abs 为吸收系数（dB/km），默认关闭（D_abs=0），可按区域标定后启用。

（2）**远场外推与连续感知淡出**：当 R>200 km 时模型超出官方标定范围，本文继续按式（1）外推衰减。产品层不将弱动硬置零，而是在强度空间对合成烈度 I 做 smoothstep 淡出：在 [FADE_I_MIN, NO_FEEL_INTENSITY]（默认 0.5～1.5）内 I_out=w·I，低于下限为无感（0）、高于上限原样输出，保证截断半径附近烈度连续、无跳变。远场 PGA/PGV 双低阈值（PGA<0.5 cm/s² **且** PGV<0.2 cm/s）仅作诊断标记 truncated，不再改变输出；阈值均可配置。

### 2.3 仪器烈度映射：GB/T 17742—2020

依据《中国地震烈度表》（GB/T 17742—2020）附录 A，仪器烈度由合成地震动的 PGA 与 PGV 分别计算后合成：

$$I_A = 3.17\lg(\mathrm{PGA}) + 6.59 \qquad (3)$$

$$I_V = 3.00\lg(\mathrm{PGV}) + 9.77 \qquad (4)$$

式中 PGA 单位为 m/s²，PGV 单位为 m/s。当 |I_A − I_V|≤1.0 时取两者平均值，否则核查后取较大值：

$$I = \begin{cases} (I_A + I_V)/2, & |I_A - I_V| \le 1.0 \\ \max(I_A, I_V), & |I_A - I_V| > 1.0 \end{cases} \qquad (5)$$

最终结果钳位于 [0, 12] 区间。注意模型输出的 PGA/PGV 单位为 cm/s²、cm/s，映射前需换算为 m/s²、m/s。

### 2.4 震源几何模型

#### 2.4.1 破裂长度与震级相关包络

采用 Wells & Coppersmith（1994）标定关系估计**地下破裂长度 RLD**（有限断层几何与 R_rup 用 RLD，而非地表破裂长度 SRL）。破裂类型未知时使用全类型 RLD：

$$\lg L = 0.59M - 2.42 \qquad (6)$$

由震源机制或断层库获得破裂类型时，按地下破裂长度 RLD 分类标定（表 4）；俯冲带专用关系（Blaser et al.，2010）系数暂为占位，待核实原文后启用。对 M>8 的 WC94 外推在 400 km 封顶，抑制包络爆炸。

**表 4 破裂长度标定系数（lg RLD = B·M + A，km）**

| 破裂类型 | A | B | 来源 |
|---|---|---|---|
| 全类型（地下破裂 RLD，默认） | −2.42 | 0.59 | Wells & Coppersmith (1994) |
| 走滑 | −2.57 | 0.62 | Wells & Coppersmith (1994) |
| 逆冲 | −0.76 | 0.45 | Wells & Coppersmith (1994) |
| 正断 | −1.14 | 0.50 | Wells & Coppersmith (1994) |
| 俯冲带界面/板内 | — | — | Blaser et al. (2010)，待启用 |

预警速报阶段震源机制与破裂方向未知，为覆盖单向、双向破裂的最坏情形，构造破裂包络：

$$L_{\mathrm{env}} = \kappa(M)\, L \qquad (7)$$

包络系数 κ 随震级连续变化（smoothstep），小震取下限 2.0，M≥8.5 取上限 2.5，中间在 [6.5, 8.5] 平滑过渡：

$$\kappa(M) = 2.0 + 0.5 \cdot s\big(\tfrac{M-6.5}{2.0}\big), \quad s(t)=3t^2-2t^3 \qquad (8)$$

该包络等价于以震中为中心、总长 2L 的线段，已数值验证与"单向 S、单向 S+180°、双向 L/2"三候选取最小值严格等价，工程实现仅需一个参数。

#### 2.4.2 点源—线源连续过渡

为避免固定震级阈值造成的烈度场突变，采用 smoothstep 连续权重：

$$w(M) = 3t^2 - 2t^3, \quad t = \frac{M - 6.0}{1.5}, \quad 0 \le t \le 1 \qquad (9)$$

$$R_{\mathrm{eff}} = w(M) R_{\mathrm{rup}} + (1 - w(M)) R \qquad (10)$$

式中 R 为震中距，R_rup 为目标点到破裂包络的最短距离。M≤6.0 时 w=0（纯点源），M≥7.5 时 w=1（完全线源），中间平滑过渡；smoothstep 在端点处一阶导数为 0，避免了线性过渡在 M=6.0、7.5 处的折角，从而避免震级小幅修正（如 5.99→6.01）引起的 PGA 空间梯度或时间演化阶跃。

#### 2.4.3 GEM 活动断层库与多候选概率加权

断层走向库已从示例方框库升级为 GEM 全球活动断层数据库（Global Active Faults Database，Styron & Pagani，2020），共 2603 条折线断层，覆盖中国大陆、欧洲/土耳其与日本等区域，每条记录含分段几何、走向、倾角、滑动类型与滑动速率。检索按震级相关搜索半径进行：M<7 用小震默认半径，M≥7 按破裂长度放宽（上限 300 km），以覆盖俯冲带等"震中距断层迹线较远"的场景。

多候选不做"只取最近"，而是概率加权。候选断层 i 的先验得分

$$s_i = \exp\!\Big(-\frac{d_i^2}{2\sigma_d^2}\Big) \cdot \mathrm{prior}(v_i) \cdot B_i \qquad (11)$$

式中 d_i 为震中到断层折线的最短距离，σ_d=40 km 为距离似然尺度；prior(v_i) 为滑动速率先验（高滑动速率断层更可能是发震构造，上限 3 倍）；B_i 为俯冲逆冲先验——当 M≥7.0 且候选为俯冲逆冲型（Megathrust）时取 20 倍，因为特大地震在俯冲带主要沿巨型逆冲破裂，而非附近小规模陆上断裂。得分归一化后得到候选概率 p_i（参与加权候选数 ≤5，概率下限 0.05），最终走向按轴向数据圆周平均得到（走向折半到 [0,180°) 消除 ±180° 歧义）：

$$\bar{s} = \frac{1}{2}\arg\!\Big(\sum_i p_i e^{\,2j\theta_i}\Big) \bmod 180^\circ \qquad (12)$$

加权走向用于展示与兜底；地震动预测则不再"先平均走向再算距离"：对每个候选断层分别计算其到目标点的有效距离 r_eff,i（式 10 的逐候选版本），代入衰减关系得到 rock 地震动 Y_i（PGA/PGV），再在对数域按概率混合：

$$\lg Y_{\mathrm{mix}} = \sum_i p_i \lg Y_i \qquad (13)$$

由于衰减非线性（f(R̄)≠E[f(R)]），该混合比"平均走向后取单一距离"更接近概率期望。考虑预警"宁过勿漏"口径且概率模型含启发式先验，进一步与最坏候选做保守混合：

$$\lg Y = \beta \lg Y_{\mathrm{mix}} + (1-\beta) \lg Y_{\max},\quad \beta=0.4 \qquad (14)$$

式中 Y_max 为各候选中的最大地震动，β 可配置（β=1 为纯概率期望）。同时输出候选离散度 σ_source,candidates²=Σpᵢ(Iᵢ−Ī)²（各候选烈度围绕期望的加权方差），并入 σ_source 分量（见 2.9 节），使多候选走向分散时不确定度自然增大。

#### 2.4.4 震源机制解延迟更新

速报阶段（0～10 s）无机制解，系统以断层库走向保守计算；USGS 震源机制产品延迟数分钟到位后，通过注册接口按 50 km / 10 min / 0.5 级容差匹配事件，机制解不再唯一覆盖断层库，而是以高权重 p=0.7（可配置）作为候选与 GEM 候选融合（MECH_FUSION_P=1 时退化为旧唯一覆盖行为），避免机制解误差或余震误匹配覆盖正确断层先验；当机制解走向与 GEM 加权走向偏差 >30° 时输出 source_conflict 标记供人工复核；机制解导致的烈度自动下降 >0.5 度需二次确认，且不自动撤销已发布预警。

#### 2.4.5 方位不确定度椭圆与径向兜底

当断层库未命中断层、但区域先验库给出参考走向时，不再直接采用纯径向保守近似，而是在参考走向 ±15°（方位不确定度）内采样 7 条候选线段，取目标点到各线段距离的最小值作为 R_rup（line_azimuth），在保留不漏报的前提下降低径向兜底的过度保守；无任何走向先验时才退化为纯径向：

$$R_{\mathrm{rup}} = \max(0,\; R - L_{\mathrm{env}}/2) \qquad (15)$$

即假定破裂可能沿任意方向延伸，取最不利距离。

### 2.5 场地效应

本文采用基于 Vs30 的 PGA 放大系数，参考点如表 5 所示（NEHRP/Borcherdt 类弱震动线性段），以对数线性插值获得连续放大系数：

**表 5 场地放大系数参考点（PGA / PGV 独立，对数线性插值）**

| Vs30/(m/s) | PGA 放大 | PGV 放大 |
|---|---:|---:|
| 1500 | 0.80 | 0.85 |
| 760 | 1.00 | 1.00 |
| 360 | 1.20 | 1.30 |
| 180 | 1.60 | 1.80 |
| 100 | 2.50 | 2.80 |

PGV 独立放大系数（EEW_PGV_SITE_AMP 可配置关闭）初值取自速度型地震动对软土更敏感的观测经验，待实测残差标定后修订；PGA 与 PGV 分别作用于衰减输出，避免速度型地震动放大不足。

**PGV 残差模型修正**：基于实测残差分解（§3.4），用 1325 条 R≥100 km 的日本/土耳其残差拟合独立 PGV 残差模型（工具 `tools/fit_pgv_model.py`，报告 `reports/pgv-model-fit-2026-08-02.md`）：

$$\delta = \mathrm{intercept} + \alpha_{\mathrm{JP}}\cdot\mathrm{JP} + \alpha_{\mathrm{TR}}\cdot\mathrm{TR} + \beta\cdot\max(0,\lg\tfrac{R_{\mathrm{eff}}}{100}) + \gamma\cdot\lg\tfrac{V_{s30}}{500}$$

系数：intercept=+0.146、α_JP=−0.103、α_TR=+0.248、β=+0.228、γ=−0.134（γ 的 t 值 −0.84，不显著，说明 PGV 低估并非场地驱动）。应用时乘以半修正系数 0.5（防过冲，留一事件 CV 显示全量修正会平均过冲 −0.16）。约束与表 6a 查表模式（EEW_PGV_CORR_MODE=table 时的回退/对照）一致：R_eff<100 km 不上调、深源（h≥60 km）不适用、中国/尼泊尔修正量为 0。

**事件级标定（影子模式）**：真实事件发生后，早期到达台站（R_eff≥100 km）的 PGV 实测残差均值 δ_event=mean(ΔlgPGV) 可注册为事件级修正（register_event_pgv_bias，ws_server 以事件 ID 透传），叠加到区域×距离模型之上。模拟评估（tools/calibrate_event_bias.py，reports/event-calibration-2026-08-02.md）显示：用早期 30% 台站标定后，晚期台站 ΔlgPGV bias 从 +0.29/+0.36/+0.51 降至 +0.20/+0.31/+0.15（东日本/土耳其 M7.8/M7.5）；标定必须排除 R_eff<100 km 的近场几何假象台站，否则事件修正会被近场反向偏差污染。

**表 6a PGV 对数分段修正 δ（默认半修正量）**

| 区域 | <60 km | 60~100 | 100~200 | 200~400 | ≥400 km |
|---|---:|---:|---:|---:|---:|
| 日本 JP | 0 | 0 | +0.10 | +0.25 | +0.20 |
| 土耳其 TR | 0 | 0 | +0.20 | +0.25 | +0.20 |
| 中国/尼泊尔/其他 | 0 | 0 | 0 | 0 | 0 |

Vs30 取值采用**四级回退**（表 6），优先使用 2024 版实测钻孔约束 30 弧秒 Vs30 网格（中国大陆 NewSCK 数据集），其次为 USGS 全球 30 弧秒混合 Vs30 模型（Wald & Allen，2007；Heath et al.，2020），再次为地貌分类代理值（盆地/平原/高原典型值），最后回退默认基岩 500 m/s。每次查询返回 (vs30, vs30_source) 供日志与 σ 标定使用。

**表 6 Vs30 分级回退链**

| 优先级 | 数据源 | vs30_source 标记 | σ_site |
|---|---|---|---|
| 1 | 实测钻孔约束网格（2024 版，30 弧秒） | local_borehole | 0.10 |
| 2 | USGS 全球混合 Vs30 模型（30 弧秒） | global_model | 0.15 |
| 3 | 地貌分类代理（盆地/平原/高原典型值） | geomorphology_proxy | 0.20 |
| 4 | 默认基岩 500 m/s | default_fallback | 0.30 |
| 用户指定 | 监控点配置 | user_override | 0.10 |

数据处理采用离线预处理（uint16 二进制网格 + 元数据），运行时整块载入内存、查表 O(1)，避免解析原生 GeoTIFF 大文件，峰值内存占用数十 MB，适配低配服务器。此外，对 M≥7.5 的近场 PGA 施加 1.2g（1176 cm/s²）物理上限（默认 clamp 硬截断，可配置 tanh 连续饱和模式，二者已做消融对比，默认保持 clamp），防止极软场地放大后近场 PGA 异常偏大：

$$\mathrm{PGA} = \min(\mathrm{PGA}, 1176\ \mathrm{cm/s^2}), \quad M \ge 7.5 \qquad (16)$$

### 2.6 深源修正与震级口径归一化

（1）**深源修正连续过渡**：GB 18306—2015 模型按浅源地震标定，对深源事件会系统性高估。本文不再使用 70 km 硬阈值，而是引入连续过渡：深度 h∈[60, 100] km 内，以 smoothstep 权重 s(h) 从源模型混合距离 R_eff（式 10）线性过渡到震源距，

$$R_{\mathrm{att}} = R_{\mathrm{eff}} + s(h)\big(\sqrt{R_{\mathrm{eff}}^2+h^2} - R_{\mathrm{eff}}\big), \quad s(h)=3t^2-2t^3,\ t=\tfrac{h-60}{40} \qquad (17)$$

深度 h≥30 km 的事件标记为深源事件（σ 附加 +0.10）；h≥120 km 完全采用震源距。

（2）**震级口径归一化**：不同数据源震级定义不同（USGS 为矩震级 Mw，日本气象厅速报为 Mj，中国速报为近震/面波震级），本文按数据源配置换算：USGS 直用 Mw；JMA/P2P 在 Mj>8.0 时上修 0.3（近似 Mw，经验值待历史事件标定）；CENC 默认不换算。换算规则可配置。

### 2.7 震级更新抖动控制

速报震级随信息更新会小幅波动（如 5.99→6.01），直接采用会引起烈度来回跳变。本文采用阈值控制（表 7）：早期报（≤3 报）、最终报、上修幅度 ≥0.2 级、下调幅度 ≥0.3 级一律采用；其余小幅抖动抑制（保持旧震级），从而在"及时反映真值"与"避免烈度跳变"之间折中。

**表 7 震级更新采用规则**

| 场景 | 判定 | 处理 |
|---|---|---|
| 早期报（报次 ≤3） | — | 采用 |
| 上修 | ΔM ≥ +0.2 | 采用 |
| 下调 | ΔM ≤ −0.3 | 采用（降级需更大证据） |
| 最终报 | is_final | 采用 |
| 其他小幅变化 | 其余 | 抑制（保持旧震级） |

### 2.8 分区边界缓冲混合

分区判定若为硬边界，跨过分区线时衰减先验会阶跃。GB 分区描述的是**震源构造区**的衰减特性，因此系数按**震中**所在分区选取，目标点只做 Vs30 场地放大。若震中落在分区边界两侧 40 km 缓冲带内，则对两套系数在对数域按震中到边界距离 smoothstep 混合：设震中距边界距离 d，自身分区权重 w_zone=0.5+0.5·s(d/40)，则

$$\lg Y = w_{\mathrm{zone}} \lg Y_{\mathrm{self}} + (1-w_{\mathrm{zone}}) \lg Y_{\mathrm{neighbor}} \qquad (18)$$

缓冲区外 w_zone=1（纯自身分区），保证远场连续性。

### 2.9 多源不确定度合成与概率烈度

烈度不确定度不再取单一衰减标准差，而按一阶误差传播合成：

$$\sigma_I^2 = \sigma_{\mathrm{att}}^2 + \Big(\frac{\partial I}{\partial M}\sigma_M\Big)^2 + \Big(\frac{\partial I}{\partial R}\sigma_R\Big)^2 + \sigma_{\mathrm{site}}^2 + \sigma_{\mathrm{source}}^2 + \sigma_{\mathrm{extra}}^2 \qquad (19)$$

式中：σ_att 提供三种口径（SIGMA_ATT_MODE）：zone（表 1 烈度标准差，默认）/ lgprop（由 lg(PGA) 与 lg(PGV) 对数标准差 0.236、0.271 传播得 σ_IA≈0.75、σ_IV≈0.81，取大者）/ max（两者取大）；∂I/∂M、∂I/∂R 用中心差分数值求导；σ_M 按报次动态化（第 1 报 0.35 / 第 2~3 报 0.25 / 第 4 报后 0.15 / 最终报 0.10，无报次信息时用速报默认 0.2）；σ_R 基础 15 km，深源（h≥120 km）附加 +10、远场（R>200 km）附加 +5、早期报（第 1 报）附加 +5，钳位 [5, 40] km；σ_site 按 vs30_source 分级（表 6）；σ_source 按源模型分级（点源 0.15 / 线源 0.20 / 方位椭圆 0.25 / 径向 0.35）并叠加候选离散度 σ_source,candidates（式 13 节）；σ_extra 为深源（+0.10）与远场外推（+0.15）附加项；合成上限 σ_max=1.5。各分量随结果输出（sigma_components），供日志与面板复盘。

基于合成 σ 输出超越概率（正态近似）：

$$P(I \ge T) = 1 - \Phi\Big(\frac{T-I}{\sigma_I}\Big) \qquad (20)$$

典型结果：汶川 M8.0 北川（σ=1.10）P(I≥6)=0.99、P(I≥7)=0.86；概率烈度当前仅作展示与辅助决策，触发判定仍按确定烈度阈值。

### 2.10 动态剪枝与性能优化

网格计算前先求剪枝半径：以震中所在分区与默认 Vs30 二分搜索"烈度衰减至 1.5 度"的半径。M≤6.0 采用圆形剪枝（以震中为圆心）；M>6.0 采用沿破裂包络两端膨胀的矩形剪枝，避免类似汶川地震东北向 300 km 极灾区被圆形剪枝误杀。所有计算以 NumPy 向量化实现（Haversine 距离、点到线段距离、分区射线法、衰减公式、场地放大），烈度低于 1.5 度的格点不参与计算并返回 0。

### 2.11 降级策略与链路日志

引擎输出 degraded 标记（vs30_fallback、source_radial/source_azimuth 等）与 engine_health() 健康检查（断层库条数、Vs30 网格、ML 模型状态），数据依赖缺失时自动降级而非崩溃；完整计算链路日志（震级归一化、分区、源模型、κ、断层候选、σ 分量、概率烈度等中间量）逐项记录，供排障与复盘。

## 3 验证与结果

### 3.1 基准事件验证

选取典型事件验证"无感口径、近场中强震、特大地震、深源"四类场景，结果见表 8。

**表 8 基准事件验证结果**

| 事件 | 计算烈度 | σ | 参考值 | 说明 |
|---|---|---|---|---|
| 墨江 M4.9，震中距 375 km（攀枝花） | 0.0 | 0.57 | 主流平台 0（无感） | 点源，远场连续感知淡出 |
| 漾濞 M6.4，震中距 8.6 km | 8.7 | 1.50 | 官方仪器烈度 8.4 | 连续权重+包络+多候选混合，偏差在 1σ 内（近场 σ 触上限） |
| 深源 M7.3，h=300 km | 2.42 | 0.70 | 应明显低于浅源同震级 | 震源距衰减，深源标记（σ_R 附加） |
| 汶川 M8.0→北川 | 8.1 | 1.11 | 宏观烈度 XI | 线源+包络+多候选混合，Reff≈47 km |
| 汶川 M8.0→成都 | 7.4 | — | 宏观烈度 VII | 线源，Reff≈59 km |

### 3.2 震源模型对比

表 9 对比点源（w=0，同一分区与场地口径）与线源+包络+多候选混合对汶川 M8.0 沿破裂带城镇的计算烈度。点源假设下北川仅 5.2（VI 度），与实际宏观烈度 XI 严重不符；线源+包络提升至 8.1，青川由 3.8 提升至 6.6，表明有限断层几何对特大地震烈度估计至关重要。

**表 9 汶川 M8.0 点源/线源对比**

| 点位 | 震中距/km | 点源I | 线源I | R_rup/km | 宏观烈度 |
|---|---:|---:|---:|---:|---|
| 北川 | 135.8 | 5.2 | 8.1 | 47.2 | XI |
| 青川 | 246.5 | 3.8 | 6.6 | 86.3 | IX |
| 成都 | 79.9 | 6.7 | 7.4 | 58.6 | VII |
| 攀枝花 | 519.4 | 2.1 | 4.0 | 273.4 | 无感~微有感 |

### 3.3 特大地震断层走向与城市烈度校验

对 GEM 断层库做四轮特大地震校验（土耳其 2023 M7.8 与 M7.5、尼泊尔 2015 M7.8、东日本 2011 M9.0），结果见表 10。加权走向全部落在期望构造区间（PASS），16 个城市校验点 15 个 PASS、1 个 FAIL（博卡拉：同纬度城镇被破裂包络覆盖导致的保守高估，属已知限制）。

**表 10 特大地震 GEM 走向与城市校验**

| 事件 | 加权走向 | 期望区间 | 走向结果 | 城市校验 |
|---|---|---|---|---|
| 土耳其 2023 M7.8（EAF） | 60.5° | 35~80° | PASS | 6/6 PASS |
| 土耳其 2023 M7.5（Sürgü 断裂） | 73.4° | 70~115° | PASS | 3/3 PASS |
| 尼泊尔 2015 M7.8（MHT） | 81.1° | 70~110° | PASS | 2/3 PASS（博卡拉 FAIL） |
| 东日本 2011 M9.0（日本海沟） | 10.6° | 0~25° | PASS | 5/5 PASS |

典型城市结果：加济安泰普 8.3（观测 7.5~10.0）、安塔基亚 7.7（8.0~10.5）、埃尔比斯坦 8.5（8.0~10.0）、加德满都 7.1（7.5~9.5）、仙台 6.7（6.0~7.5）、东京 6.9（4.5~6.0）。

### 3.4 实测台站 PGA/PGV 对照库

为量化"预测—实测"偏差并支撑残差标定，建立实测台站对照库（station_obs）：数据来源包括已核实公开文献（汶川卧龙台 957.7 cm/s²/51.7 cm/s；汶川绵竹清平台 824.1 cm/s²；东日本 MYG004 2933 cm/s²；长宁珙县中学 600/12.6；加德满都 KATNP 225.5 cm/s²）与新增中国强震台网文献样本（芦山 2013 51BXD 宝兴县防震减灾局 EW 向 1005.3 cm/s²，我国首次自由地表超 1g 记录，汪素云等 2013；玛多 2021 大武台震中距 175 km EW 向 45.5 cm/s²；泸定 2022 T2471 石棉县新民乡烈度计，震中距 28.4 km/破裂投影距 2.7 km，最大水平 PGA 634.1 cm/s²、仪器烈度 9.1，Zhou et al. 2023），以及 USGS ShakeMap stationlist 官方产品（东日本 2011 K-NET/KiK-net 1204 站、土耳其 2023 两次事件 337 站、尼泊尔 2015 NEIC 台站），共 10 事件、1494 台站、1559 条记录，其中 PGV 实测样本 1537 条，272 个土耳其台站附带 ShakeMap vs30。对照计算输出 ΔlgPGA=lg(实测)−lg(预测)、ΔlgPGV 与 ΔI，统计 bias/RMSE（表 11）。

**表 11 实测台站残差总览（事件等权平均）**

| 指标 | 样本数 | bias | RMSE |
|---|---:|---:|---:|
| ΔlgPGA | 1545 | +0.026 | 0.414 |
| ΔlgPGV | 1537 | +0.211 | 0.319 |
| ΔI | 11 | +0.118 | 1.157 |

分事件结论：

（1）**东日本 M9.0（1203 个 PGA 样本）**：ΔlgPGA bias=−0.17、事件内 std=0.73；ΔlgPGV bias=+0.15（残差模型修正后）。软土台站（MYG006、TCGH16、IBR003 等）ΔlgPGA 达 +1.0~+1.5，暴露基岩 GMPE + 线性场地放大对极端软土场地的短板；而整体 PGA 偏差接近零，说明此前小样本（4 条）得到的 +0.625 偏差是抽样假象。

（2）**土耳其 M7.8 / M7.5（75/258 个样本）**：ΔlgPGA bias=−0.16/+0.02，ΔlgPGV bias=+0.11/+0.26（分段修正后）。中距离 PGV 低估最为显著（如 3138 台 R_eff≈101 km，实测 PGV 215 cm/s vs 预测 5.7 cm/s，ΔlgPGV=+1.58）。

（3）**尼泊尔 M7.8**：KATNP 出现双源值（文献 225.5 vs ShakeMap 160.8 cm/s² 与 PGV 107.3 cm/s），记录级差异保留备查；ΔlgPGV bias=+0.51。

（4）**汶川卧龙台 / 绵竹清平台**：卧龙 ΔlgPGA=−0.08、ΔlgPGV=−0.25，清平 ΔlgPGA=+0.24（r_used=31.9 km，预测 I 8.7），近场饱和与线源几何下拟合极佳，验证了 1.2g 饱和的作用（中国区域不施加 PGV 修正）。
（5）**新增中国强震台网样本**：芦山 51BXD ΔlgPGA=+0.49（r_used=17.7 km，实测 1005.3 vs 预测 326.7 cm/s²，近断层地形/上盘放大）；泸定 T2471 ΔlgPGA=+0.24、ΔI=+0.94（预测 I 8.16 vs 实测 9.1，官方现场考察确认该台位于山包之上存在地形放大）；玛多大武台 ΔlgPGA=−0.89（r_used=82.7 km，实测 45.5 vs 预测 356.7 cm/s²，提示 M≥7 走滑线源对侧向中远场目标仍可能高估，n=1 暂不定标）。

总体来看，**PGA 事件平均偏差接近零（+0.03），残差以事件内散差（std≈0.5~0.75）为主，主要来自场地效应；PGV 事件平均偏差经分段修正后收窄至 +0.20（修正前 +0.28）**，残余偏差提示 PGV 标定仍需继续，ML 残差修正仍是下一阶段目标。

对 1537 条 PGV 残差按距离与区域分解（工具 `tools/analyze_pgv_residual.py`，报告 `reports/pgv-residual-2026-08-02.md`）显示：偏差**并非全局常数**——修正前按 R_eff 分段，<60 km 段平均 −0.69（高估，其中海沟迹线附近台站 r_used≈0 属线源几何假象）、60~100 km 接近零、100~400 km 为 +0.29~+0.46（低估）；按区域，土耳其 +0.54 明显高于日本 +0.21；中国 ΔlgPGA 样本由 2 条扩充至 6 条（新增芦山 51BXD/玛多大武/汶川清平/泸定 T2471），ΔlgPGA bias=+0.10，但含 PGV 的样本仍仅 2 条。典型反例是土耳其 M7.5 的 3138 台站（R_eff≈101 km，实测 PGV 215 vs 预测 5.7 cm/s，ΔlgPGV=+1.58）——它属于**中距离低估**而非近场；真正近场（R_eff<30 km）台站预测反而偏高（如 4618 台预测 40 vs 实测 16 cm/s，ΔlgPGV=−0.41）。基于该分解，本文落地了**区域×距离分段半修正**（表 6a，日本/土耳其 100 km 以上中远场按残差一半上调，近场与深源不上调）：修正后总样本中位数 +0.28、事件平均偏差 +0.211、日本 +0.15/土耳其 +0.37，特大地震城市校验无新增越界（东京 6.32 PASS，说明半修正避免了过冲）；中国区域因 PGV 样本不足保持修正量 0，待强震台网 PGV 样本扩充后标定。

### 3.5 性能

在单核 CPU 上（服务器内存 1 GB）实测：单点热调用（含 GEM 多候选检索、逐候选地震动混合、σ 合成、Vs30 查表）平均 0.47 ms；M8.0 汶川网格（5 km 分辨率，动态剪枝后约 1.3 万点，warm）14.6 ms（表 12），满足单点 <3 ms、数万点网格 <50 ms 的工程指标（首次冷调用约 0.2 s，主要为分区缓冲网格与断层库一次性加载）。

**表 12 性能指标**

| 场景 | 实测耗时 | 指标 |
|---|---|---|
| 单点热调用（含多候选混合+σ） | 0.47 ms | <3 ms |
| M8 网格（约 1.3 万点，含剪枝，warm） | 14.6 ms | <50 ms |
| Vs30 网格构建（一次性） | ~9 s | — |

### 3.6 回归测试

建立历史事件回归测试集 37 项，覆盖：墨江/漾濞/汶川/深源基准、smoothstep 连续性与端点导数为 0、κ(M) 与破裂长度分类、GEM 多候选概率与逐候选地震动混合、候选离散度 σ_source、PGV 独立场地放大与残差模型修正（table/model 双模式）、σ_M/σ_R 报次动态化、机制解高权重融合与走向冲突标记、饱和模式消融（clamp/tanh）、σ_att 传播口径、方位椭圆/径向兜底、远场感知淡出连续性与 truncated 诊断语义、震源分区选取与网格/单点一致、有感概率、多源 σ 分量、概率烈度、降级标记、震级抖动控制、链路日志字段、Vs30 分级回退、台站对照库 schema 与残差统计、预测快照追加等；本地与部署环境均全部通过，防止后续改动引入回归。

## 4 讨论

### 4.1 与主流平台口径的一致性

墨江事件的计算结果（0.0）与主流平台一致，说明"国标衰减 + 仪器烈度 + 远场感知淡出"管线能够复现"无感"口径；漾濞近场结果与官方仪器烈度偏差小于 1σ。汶川案例表明，若仅采用点源假设，特大地震沿破裂带的烈度将被严重低估，而引入线源与包络后北川、青川等城镇的烈度显著提升，更接近宏观烈度。

### 4.2 震源模型的价值与局限

GEM 断层库 + 概率加权使走向估计具备物理先验且可解释（加权走向、候选概率均输出至面板），四个特大地震校验全部通过。局限在于：①GEM 走向为断层迹线平均走向，与实际破裂段（如土耳其双主震分属 EAF 与 Sürgü 断层）存在偏差，机制解延迟更新可在数分钟级别修正；②俯冲带专用破裂长度关系（Blaser 等）与中国本土 M-L 关系尚未启用；③概率加权中的滑动速率先验与俯冲逆冲先验为启发式设定，需更多特大地震样本标定。

### 4.3 场地效应与 PGV 系统性低估

1559 条实测记录的残差分析表明，事件内 PGA 散差（std≈0.5~0.75）与软土台站极端值（ΔlgPGA 达 +1.5）主要由场地效应主导，当前线性对数放大对强震动下的软土非线性衰减无能为力；PGV 各事件修正前一致偏低（+0.20~+0.57）提示 PGV 衰减标定不足——引入 PGA/PGV 独立场地放大、逐候选地震动混合与区域×距离残差模型修正后，PGV 事件平均偏差已从 +0.32 收敛至 +0.21，且分解显示低估集中在中远场（100~400 km）而非近场。这两点共同指向下一阶段的两条技术路线：场地非线性放大（PGA/PGV 随幅值饱和）与基于"预测—实测"残差库的 ML 残差修正（引擎已预留 _ml_residual 钩子）。

### 4.4 工程化稳定性

震级抖动控制、震源分区边界缓冲混合、Vs30 分级回退、深源连续过渡、远场感知淡出与降级策略共同构成稳定性保障：震级小幅波动不再引起烈度跳变，边界附近不再阶跃，远场无感过渡连续，数据依赖缺失时明确降级并标记，计算链路全量日志可复盘。实测热调用 0.47 ms、warm 网格 14.6 ms 说明多层修正未牺牲实时性。

### 4.5 局限性

（1）**分区边界**：GB 18306—2015 未公开机器可读的衰减分区边界，本文采用近似多边形，实际应用中可通过官方区划资料与实测 Vs30 改进，并支持按监控点配置覆盖。

（2）**仪器烈度与宏观烈度差异**：GB/T 17742—2020 仪器烈度由 PGA/PGV 映射得到，本身难以达到宏观烈度 XI 级别（北川计算值 8.1 低于宏观 XI），宏观烈度还受方向性效应、震源机制与建筑破坏模式影响。本文方法用于预警触发时取"宁过勿漏"原则，不追求复现极端宏观烈度。

（3）**样本区域不平衡**：实测对照库以日本与土耳其为主，中国强震台网 PGA 文献记录已扩充至 6 条（芦山/玛多/汶川清平/泸定等），但含 PGV 的仅 2 条，区域标定需继续补充；博卡拉一类同纬度城镇被包络覆盖导致的保守高估仍待方向性/上下盘修正。

（4）**经验修正项**：高频介质吸收项（-D·Rhyp）与 ML 残差修正受限于实测数据积累，暂以默认关闭/零残差处理，待残差库扩充后标定。

### 4.6 未来工作

后续将：①按残差统计标定 PGV 系数与场地非线性放大，接入 ML 残差修正（特征：M、R_hyp、Vs30、深度）；②启用俯冲带专用破裂长度关系与中国本土 M-L 关系；③继续扩充中国强震台网实测样本（已新增芦山/玛多/泸定等 PGA 文献记录，PGV 样本仍缺，可申请 seismisite 泸定数据集补充），平衡区域样本；④引入方向性效应与上下盘效应，缓解博卡拉式高估；⑤输出加速度反应谱与场地类别国标映射。

## 5 结论

（1）以 GB 18306—2015 四分区衰减为物理先验、以 GB/T 17742—2020 为映射标准的烈度估算管线，能够复现主流平台"远场无感"口径（墨江 M4.9@375 km → 0），近场结果与官方仪器烈度偏差在 1σ 内。

（2）GEM 全球活动断层库多候选概率加权（逐候选地震动对数域混合 + 最坏候选保守约束） + 震级相关包络 κ(M) + smoothstep 点源—线源连续过渡，显著改善了特大地震沿破裂带的烈度估计（汶川北川 5.2→8.1、青川 3.8→6.6），四个特大地震走向校验全部通过，同时避免了固定阈值切换造成的烈度场突变。

（3）多源 σ 合成（σ_M/σ_R 按报次动态化、σ_source 含候选离散度）与超越概率输出使不确定度可解释、可审计；实测台站对照库（1559 条）给出的 PGA 事件平均偏差 +0.03 与 PGV 系统性偏低 +0.21（残差模型修正后），为后续标定提供了量化依据。

（4）工程化设计（Vs30 分级回退、动态剪枝、NumPy 向量化、震级抖动控制、分区边界混合、降级策略、链路日志）使系统在 1 GB 内存服务器上满足单点 <3 ms、数万点网格 <50 ms 的实时性要求。

（5）方法的主要局限在于分区边界近似、仪器/宏观烈度差异、样本区域不平衡与速报阶段震源机制缺失，可通过实测数据回馈、场地非线性与 ML 残差修正逐步改进。

## 参考文献

[1] 中华人民共和国国家质量监督检验检疫总局, 中国国家标准化管理委员会. GB 18306—2015 中国地震动参数区划图[S]. 北京: 中国标准出版社, 2015.

[2] 国家市场监督管理总局, 国家标准化管理委员会. GB/T 17742—2020 中国地震烈度表[S]. 北京: 中国标准出版社, 2020.

[3] 俞言祥, 汪素云. 中国东部和西部地区水平向基岩加速度反应谱衰减关系[J]. 震灾防御技术, 2006, 1(3): 206-217.

[4] 汪素云, 俞言祥, 高阿甲, 等. 中国分区地震动衰减关系的确定[J]. 中国地震, 2000, 16(2): 99-106.

[5] WELLS D L, COPPERSMITH K J. New empirical relationships among magnitude, rupture length, rupture width, rupture area, and surface displacement[J]. Bulletin of the Seismological Society of America, 1994, 84(4): 974-1002.

[6] BLASER L, KRÜGER F, OHRNBERGER M, et al. Scaling relations for earthquake rupture properties and magnitude[J]. Geophysical Journal International, 2010, 182(1): 48-66.

[7] STYRON R, PAGANI M. The GEM Global Active Faults Database[J]. Earthquake Spectra, 2020, 36(1_suppl): 160-180.

[8] WALD D J, ALLEN T I. Topographic slope as a proxy for seismic site conditions and amplification[J]. Bulletin of the Seismological Society of America, 2007, 97(5): 1379-1395.

[9] HEATH D C, WALD D J, WORDEN C B, et al. A global hybrid VS30 map with a topographic-slope-based default and regional map insets[J]. Earthquake Spectra, 2020, 36(3): 1570-1584.

[10] BORCHERDT R D. Estimates of site-dependent response spectra for design (methodology and justification)[J]. Earthquake Spectra, 1994, 10(4): 617-653.

[11] 明小娜, 崔建文, 杨建强, 等. 2021 年云南漾濞 MS6.4 地震仪器地震烈度与宏观地震烈度对比分析[J]. 地震研究, 2021, 44(3).

[12] AOI S, KUNUGI T, SUZUKI W, et al. Strong motion characteristics of the 2011 Tohoku-Oki earthquake[J]. Zisin (Journal of the Seismological Society of Japan), 2012, 64(3): 169-180.

[13] LI X, ZHOU Z, HUANG M, et al. Preliminary analysis of strong-motion recordings from the magnitude 8.0 Wenchuan, China, earthquake[J]. Bulletin of the Seismological Society of America, 2010, 100(5B): 2394-2403. (USGS Publ. 70000193)

[14] 尼泊尔 2015 年 MS8.1 地震加德满都台站（KATNP）强震动记录[J]. 地球物理学报, 2017. doi:10.6038/cjg20170914.

[15] United States Geological Survey. Vs30 models and data[EB/OL]. (2022-09-28). https://earthquake.usgs.gov/data/vs30/.

[16] United States Geological Survey. ShakeMap stationlist products（东日本 2011 / 尼泊尔 2015 / 土耳其 2023 实测台站数据）[DB/OL]. https://earthquake.usgs.gov/.

[17] China Mainland VS30 NewSCK 30arcsec Ver2024（实测钻孔约束 30 弧秒 Vs30 数据集, 2024）[DB].
