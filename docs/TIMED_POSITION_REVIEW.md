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

## 谁必须在现场做什么

你可以在家完成后面的对时、读帧和计算，只要现场组员留下这些资料：

1. **运行前测绘。** 在同一房间米制坐标系内记下原点、轴方向、站点和探头高度，保留能从画面还原坐标的地面标记或标尺。提前选定位置容限并写明测量依据；不要看完结果再放宽。正式建趟要求完整的 34 站校准 JSON，不能用示意坐标补齐。若只量了少数点，可以先演练拍摄与对时，不算正式采集。
2. **先拍短路线。** 至少有一个成功读数。用画面中可辨认的共同事件，把视频时间对应到采集器的带时区时钟；保留对应时刻、视频帧率、换算方法和同步不确定度。拍到探头经过可识别地面参照的位置。按帧间隔、时钟对齐误差和车速，预先说明能接受的最大帧时间差；若无法定位或对时，留空，不猜测。
3. **封存后交接。** 组内保存原始 CSV、同趟 `run_manifest.json`、测绘资料和带时间索引的原始视频。记下代码提交号和运行条件。工具离线读取这两份封存文件，不连车、不改写原件。含身份的素材不要上传公共仓库。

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
