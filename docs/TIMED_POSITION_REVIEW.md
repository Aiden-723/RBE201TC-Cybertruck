# 定时测点：按 DHT11 发布时间核对位置

采集 CSV 的 `X_m/Y_m` 是本趟校准表里**站点**的位置，不是车辆定位。要判断一条读数是否靠近计划点，需要另一份能对时的现场证据，定位的是车上 **DHT11 探头**，不是车头。`Sampled_at` 是发布时刻，并非传感器内部的物理采样瞬间。

## 不到现场就可以做的演练

在仓库根目录，用自带的中断回放走一次完整命令。下面是 Bash 命令；两个输出文件须尚不存在。

```bash
CSV=docs/examples/timed-acquisition/interrupted/room_moving/20261202T000000000000Z_c13ffeaa/temperature_points_20261202T000000000000Z_c13ffeaa.csv
python tools/review_timed_positions.py "$CSV" --worksheet practice-observations.json
python tools/review_timed_positions.py "$CSV" --review practice-observations.json --output practice-review.json
```

预期：工作表只有两条待观察的成功记录 S03、S07；报告仍列全 34 站。两点标为 `software_fixture_only`；另 32 点没有有效读数（S02 超时、S08 取消、30 点未记录）。即使填写模拟坐标也不会得到米制误差或正式位置结论。无需主板、MATLAB 或联网。

## 现场开始前：确认车端版本与采集入口

位置核验和 MATLAB 在分析电脑上运行，不需要把这两个工具装进小车。**车端需要包含 PR #12 的自动定时校准绑定**（`main` 自 `e805c46` 起）。此前已经部署的 PWM 定时采集版不一定包含它。现场负责人应按既有发布方式核对运行目录和版本，不要用 `tools/deploy_web_acquisition.py` 给现行 PWM 版升级：它只适用于历史固定哈希的速度模式。此步骤不要求切换串口、启动第二个监控进程或改动已保存的数据；新版安装与回退的现场核验另见 #9。

如果车端缺少 #12，只需准备含该改动的车端源码，不必部署分析分支。操作者可从完整检出按同一个提交打包，先在本地检查文件；此命令不连车：

```bash
git archive --format=tar.gz --prefix=rbe201tc-e805c46/ -o rbe201tc-e805c46-source.tar.gz e805c46 backend frontend deploy
```

这是可复现的**源码包**，不是整机镜像：保留现有依赖、原生 DHT11 程序、设备别名和持久数据。切换运行目录之前，由现场负责人记录当前发布目标，确保已停车、未使能、没有进行中的采集，再按现场已验证的发布方案安装；无法确认可回退时不切换。不要把源码包直接覆盖到活动目录。#9 的安装和自动回退验收不在本次软件测试范围内。

现场负责人可先在 RDK 上只读核对监控服务实际用的目录（不重启）：

```bash
systemctl show rbe201tc-monitor -p MainPID -p WorkingDirectory -p ExecStart
```

在运行目录若有 Git 元数据，用 `git rev-parse HEAD` 核对提交号；若按发布包安装，就核对发布清单。只有网页一次显示版本或磁盘上有新版文件，不代表当前服务已经加载它。

不开车先确认控制台能选择「自动房间定时采集」、输入预期校准编号并选择校准 JSON。用已填写并经 `tools/timed_station_calibration.py --validate` 检查的实测表，点「新建自动采集」，看到本趟 RunID 和「等待自动驾驶」才开始。若只有无坐标联调入口、校准绑定失败或显示了错误的房间/版本，先停在预检；不要拿联调记录当正式数据。

## 谁必须在现场做什么

你可以在家完成后面的对时、读帧和计算，只要现场组员留下这些资料：

1. **运行前测绘。** 在同一房间米制坐标系内记下原点、轴方向、站点和探头高度，保留能从画面还原坐标的地面标记或标尺。提前选定位置容限并写明测量依据；不要看完结果再放宽。正式建趟要求完整的 34 站校准 JSON，不能用示意坐标补齐。若只量了少数点，可以先演练拍摄与对时，不算正式采集。
2. **先拍短路线。** 至少有一个成功读数。录制前后各留一个可辨识的时间锚点，例如拍到一台已和板端时钟核对过的电脑显示带时区的时钟；保存两次核对值、视频时间码，估计显示刷新、同步偏差和拍摄帧间隔带来的不确定度。用原始视频时间码换算 `frame_at`，不要用聊天软件转发后的片段时间或网页上读数出现的时刻。画面要能用已量过的地面参照定位探头，而不只是拍到小车经过。按帧间隔、时钟对齐误差和车速，预先说明能接受的最大帧时间差；若无法定位或对时，留空，不猜测。
3. **封存后交接。** 停车后等控制台显示本趟「已结束」，从同一个 RunID 下载原始 CSV 和 `run_manifest.json`；清单应有 `closed_at`、`raw_csv_sha256`、`metadata.calibration`，且 `association_mode` 为 `automatic_timed`。组内连同米制校准表、测绘资料和带时间索引的原始视频一起保存，记下车端版本、完成弯数和运行条件。工具离线读取封存文件，不连车、不改写原件。含身份的素材不要上传公共仓库。

## 核对一条正式读数

1. 将上面命令的 `CSV` 换成正式的 `temperature_points_<RunID>.csv`（旁边须是原始 `run_manifest.json`）。用 `--worksheet observations.json` 新建本趟工作表。它绑定两份原件的 SHA-256、RunID、房间、校准号及布局，不能挪给另一趟。
2. 填 `clock_alignment_ref`（对时依据的资料编号，包含共同事件和允许帧差的依据）、`max_frame_offset_s`（秒）。在要核对的站填写 `frame_at`（从独立证据换算出的带时区时刻）、`observed_x_m/observed_y_m`（该帧中探头的米坐标）和 `evidence_ref`（如组内视频编号、帧号和地面参照）。不要把预填的 `sampled_at` 抄作 `frame_at`，不要把站点坐标抄作观测坐标。其他没有证据的站保留空值。
3. 用 `--review observations.json --output position-review.json` 生成独立报告。它按站号和发布时间关联，不按填写顺序关联。`publication_delay_s` 是从计划触发到发布的时间差；`frame_offset_s` 是观测帧时间减去发布时间。二者不是同一段延迟。

| `position_status` | 人工复核时如何解释 |
|---|---|
| `within_tolerance` / `outside_tolerance` | 帧时间通过检查后，在相同米制坐标系里计算观察点与测绘站点的平面直线距离 `error_m`。等于位置容限算范围内。超差保留原值，不能改成计划坐标。 |
| `missing_observation` / `missing_time_alignment` | 缺独立观测或对时依据，不得把计划位置标作已核验。 |
| `time_mismatch` | 所选帧与发布时间相差超过约定范围，不用该帧评定位置。 |
| `no_reading` / `software_fixture_only` | 分别表示没有成功读数、只来自软件回放。看 `capture_status` 和 `capture_note` 区分未记录、超时、取消等；不推断未记录的具体原因。 |

`within_tolerance` 只说明**给出的**帧时间和位置在约定范围内。软件不鉴定视频真伪，不估算探头响应滞后，也不能替人判断标尺和对时是否可靠。组员应能按 `evidence_ref` 找到同一帧，独立复核。正式出图时把 `position-review.json` 与同趟原始 CSV、清单放在同一目录；MATLAB 会从原件和观测重新核验，再决定哪些测点可用。见 [MATLAB 定时导入](../matlab/README.md)。生成位置报告不意味着 #3 已完成实车验收。
