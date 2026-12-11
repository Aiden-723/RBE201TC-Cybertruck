# #11 提交总包：证据索引与复核

组内由一人收齐材料，另一人独立复核。此页是整理顺序，不是课程提交回执；课程要求及日期以[课程验收清单](COURSE_ACCEPTANCE.md)和课程平台通知为准。真实资料和组员姓名放组内私有包，不提交公共仓库。

## 先锁版本，再收证据

给复核者两条完整提交号：**上车提交**（以实际进程工作目录与发布清单为准）和**分析/提交源码提交**（以重跑 MATLAB 和打包为准）。两者可以不同：例如只修出图不需要重部署，但必须能从同一 RunID 查到车端版本、布局、校准和分析版本。保留可部署 ZIP 的 SHA-256、原始 CSV/清单指纹、结果目录、命令和软件版本；不要只写 `main`。

| 项目 | 可复用的软件证据 | 提交前还要收到什么 |
|---|---|---|
| #2 / #9 版本与部署 | [#9 发布手册](RDK_RELEASE.md) · [PR #14](https://github.com/Aiden-723/RBE201TC-Cybertruck/pull/14) | 组员从固定提交重跑、板端只读预检、实际安装或回退结果（仅在按计划操作时记录），并核对既有原件没有变化。 |
| #3 / #4 / #10 循线与采集 | [位置核验](TIMED_POSITION_REVIEW.md) · [34 站回放](examples/timed-acquisition/README.md) · [现场交接](FIELD_ACCEPTANCE_HANDOFF.md) | 同一米制校准下的现场测绘、短路线和全程自主运行、终点实际停车、干预/缺测记录、封存原件和对时定位证据。#4 回放只证软件。 |
| #5 温湿度双图 | [MATLAB 复现命令](../matlab/README.md) · `matlab/analyze_recorded_run.m` · `tools/analyze_recorded_run.py` | 实测记录 CSV、温度和相对湿度 PNG/FIG、热环境派生指数图（露点与 Thom 热不适指数）、采样 QC 与发布延迟分析、站点汇总与局限说明，至少一人独立复跑。 |
| #6 网页扩展 | [刷新/断线复验](LIVE_ACQUISITION_CHECK.md) · [PR #15](https://github.com/Aiden-723/RBE201TC-Cybertruck/pull/15) | 同一正式 RunID 的网页状态、更新、封存和下载证据。软件回环演练不算实车。 |
| #7 底图扩展 | [米制底图、覆盖定义与对照命令](ROOM_FLOORPLAN.md) · [合成底图的真实 MATLAB 回归](https://github.com/Aiden-723/RBE201TC-Cybertruck/actions/runs/47099013342/job/144227509866) | 正式的墙线、可达区、路线和测绘锚点；基于 #5 同批有效记录的两张底图、站表、`coverage.json` 及对照，明确插值支撑不是实测面积。 |
| #8 CAD 与制造 | [#8 的结构交付要求](https://github.com/Aiden-723/RBE201TC-Cybertruck/issues/8) | 实际 SolidWorks 零件与装配、制造文件、实车和制造照片、材料和质量来源、装配说明。由非建模组员试开、核对实物；没有的材料不要估成实测。 |

## 建议包结构

若课程指定命名或目录，以课程规定为准。对每个目录在包内 `README` 清楚写版本、输入与运行命令，并标明哪些附件是合成软件验证。

```text
RBE201TC_GroupSubmission_GroupNumber.zip
├── RBE201TC_GroupProject_GroupNumber.pdf          # 正文 15–25 页，必含附录 A 正式个人贡献声明
├── RBE201TC_GroupSelfAssessment_GroupNumber.pdf   # 含字母等级与分数、全员签名
├── RBE201TC_ProjectIntroduction_GroupNumber.mp4   # 2–5 分钟；录制 PPT 时另附同名 .pdf
└── RBE201TC_GroupProject_GroupNumber_Package/
    ├── README.md                                  # 版本、复现命令、各文件入口及证据对应表
    ├── software/                                  # 固定提交的源码、车端配置、MATLAB
    ├── mechanical/                                # SolidWorks、制造文件与装配证据
    ├── field/                                     # 私有实测原件、RunID 索引及现场记录
    └── results/                                   # 双图、热环境指数、延迟/QC 分析、站表与复跑结果
```

在包内 README 为每批成果留一条索引：`成果/路径｜类型（软件夹具/正式实测/制造原件）｜提交或版本｜RunID/校准｜复现入口｜复核结果`。不要把报告或视频只留一个组外人员打不开的链接。个人 PDF 按要求另交，不用小组 ZIP 替代。

## 第二个人按这个顺序收口

- [ ] **解包**：用可信来源拿到最终 ZIP 后先测完整性，例如 `python3 -m zipfile -t 'RBE201TC_GroupSubmission_GroupNumber.zip'`，再解到一个新目录。确认命名用实际组号替换 `GroupNumber`，且无密码、密钥、令牌、无关实名材料或失效链接；按课程规定保留必交实名材料至私有包。ZIP 能解开不代表证据完整。
- [ ] **重跑**：从包内给出的同一提交跑 `python3 scripts/check_all.py` 或 `tools/analyze_recorded_run.py`，在真实 MATLAB 重跑 `analyze_recorded_run` / `map_room`，并核对图、站表、排除表、输入指纹及 RunID。结构资料打开装配查相应零件；播放 MP4、打开小组报告和自评互评 PDF。
- [ ] **对报告**：小组报告按规定 LaTeX 模板和 15–25 页正文复核，确认附录 A 包含每位成员的正式贡献声明且与互评表一致；五人组至少留两项不同扩展的证据（可同方向，跨方向更有优势）。引用和获准的 AI 辅助按规定说明；评分视频、脚本、旁白和评分幻灯片由组员制作且不使用生成式 AI。
- [ ] **对个人材料**：每人独立撰写、核对模板、正文 6–10 页、至少 2 图 2 表 10 个正文引用来源、含 LCA、局限和可测试改进；并在最后一次课/实验按规定交回**纸质签字封面**（漏交扣 2 分）。不要代写或用小组报告替交。
- [ ] **提交与回执**：组长通过指定 Box 交小组 ZIP；个人到 LM Core 交个人 PDF 并交回纸质签字封面。按照课程平台正式通知核对截止（课件列 **12 月 18 日 23:59，中国时间**）；保存私有上传回执。若需报销，单独核对课件列的 **12 月 4 日 16:00**，不要把它误当成果提交时间。
