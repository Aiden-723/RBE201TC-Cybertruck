# 房间米制底图：测量、预检和出图

用这份格式给 #7 准备实测墙线、可达范围和路线，供 MATLAB 温湿度双图复用。它复用 #3 定时站点校准表里的房间、布局、原点和轴方向。同一个房间若重新定了原点，不能不换校准表就把底图挪过去。网页路线草图和 #4 回放的坐标都不是米，不能用来推算实际房间尺寸。

## #10 到现场时一起量

1. 先定原点和 X/Y 正方向，留一个别人也能找到的地面标记。用同一套坐标记录 **34 站位置和探头高度**，以及**墙内边界**和**探头实际可达到的区域边界**。记录量尺、参考标记和房间条件；室内障碍或车体限制使某块不可达时，不把那块算进可达区。照片和量测记录留在组内，JSON 填短证据编号。如果要在图中叠加路线，在同一坐标系下复量路线拐点，按行进顺序记录，并留测绘依据；不要拿网页草图或把站号连起来代替。
2. 另核对至少三个**不共线**的已测站点。底图和站点表各留一次读数，用它们检查有没有把厘米当成米、交换轴、量反方向或选错原点。提前定允许的差值和依据；不要看完结果才修改容限。参考点要分布得足够开：如果对调 X/Y 或反转轴向后，所有参考点仍在同一容限内，预检会拒绝。此时应补测能区分轴向的站点（例如选离对角线较远的点），不要为了通过预检临时改容限。这个容限和 #3 的车辆位置容限用途不同。
3. 记录这一次底图的 `floorplan_id`、`survey_ref` 和原始校准 JSON。站点校准版本或房间布置变动时重新核对，不把两个版本的面积或覆盖拿来直接比较。

## 生成模板、填表和预检

在分析电脑上运行。`timed-calibration.json` 须是已测量并通过站点模板检查的文件；输出路径要尚不存在。

```bash
python3 tools/timed_station_calibration.py --validate timed-calibration.json
python3 -I -B tools/room_floorplan.py --template timed-calibration.json --output room-floorplan.json
# 用现场数据填写 room-floorplan.json，再执行：
python3 -I -B tools/room_floorplan.py --check room-floorplan.json --calibration timed-calibration.json --output floorplan-preflight.json
```

| 字段 | 填写方式 |
|---|---|
| `calibration`、`coordinate_system`、`calibration_sha256` | 由模板从同一份站点校准填好。除身份、原点和轴方向外，还核对校准内容指纹；即使沿用校准编号，内容改过也要重新生成模板、复核底图。不要手改指纹。 |
| `floorplan_id`、`survey_ref` | 本次底图编号，现场量测记录或图纸的证据编号。 |
| `input_unit` | 边界顶点和参考点输入用 `m` 或 `cm`，同一份表只用一种。以厘米输入时程序统一换算到米。误差容限始终填米。 |
| `wall_boundary`、`reachable_boundary` | 分别按沿边界走一圈的次序填 `[[x,y], …]`，无需把第一个点再抄到结尾。可画凹多边形，不可自交；可达区域必须在墙内。此版每种边界只支持一个简单多边形。不支持用一条跨过墙或障碍的线连接不相通区域，也不支持内洞；遇到这种布局保留原测量，先不要用这个版本给覆盖率。 |
| `reference_points` | 每项填写站号 `station_id`、独立复量的 `xy` 和 `evidence_ref`。至少三个不共线点，并能在声明的容限内区分对调或反向后的坐标轴。 |
| `reference_tolerance_m`、`tolerance_basis` | 两份测量允许的平面距离差及理由。 |
| `surveyed_route` | 可填 `{"vertices": [[x1,y1],[x2,y2], ...], "evidence_ref": "路线测量编号"}`。折线必须全在探头可达区内，末端不自动接回起点；只供叠图，不是可执行轨迹。若未量路线，用 `null` 或省略，图上会注明。 |

结果中 `wall_boundary_m` 和 `reachable_boundary_m` 共用已测站点的米制坐标；各参考点的误差单独列出。房间面积和可达面积都是**几何面积**，不是实测温湿度覆盖面积。若站点落在可达区外，应回到测绘证据核对，程序不会把点挪进边界。检查通过也不证明量测真实性，仍须同行复核原始记录。

## 用 #4 的夹具演练比例与方向

```bash
python3 tools/replay_timed_acquisition.py --output software-fixture
python3 -I -B tools/room_floorplan.py --fixture software-fixture --output floorplan-fixture-check.json
python3 -B -m unittest discover -s tools/tests -p 'test_room_floorplan.py'
```

结果用 `SOFTWARE_FIXTURE` 和 `fixture_units_not_metres` 标识。程序先核对封存的正常回放，再对照路线草图重新计算全部 34 点，验证原点、Y 轴翻转和比例。输出包含两条只为演练而构造的示例边界，均是夹具单位，不是米制墙线。测试另覆盖厘米转米、参考点翻向、凹口越界和错误校准身份。

## 用 #5 的正式记录出图

在每趟原始 CSV 旁放原始 `run_manifest.json` 和按 [#3 位置核验说明](TIMED_POSITION_REVIEW.md)生成的 `position-review.json`。把现场填写的 **`room-floorplan.json` 原件**作为第四个参数，不传上面生成的预检结果；出图时程序会再次从封存采集清单读出并比对校准。

```matlab
addpath('matlab');
result = map_room("实测/定时原始记录", "分析/底图双图01", ...
    "room_moving", "实测/room-floorplan.json");
```

输出目录须新建，不能和任何原始目录重合。不加第四个参数时，原有停稳、横线和不带底图的定时出图方式不变。某个已经通过 #3 的观测或某站汇总坐标落到可达区外时，带底图分析会停止并报出站号，不会移动坐标或悄悄删掉该点。先核对测绘和位置证据；如果同站的不同趟都在边界内，但跨凹口取均值后落在外面，分趟出图。

### 图和表怎样对照

- 两张 PNG 和 FIG 共用同一套米制 X/Y 轴、墙内边界、探头可达区、测绘路线及站点。彩色圆点是各站的**发布时观测位置均值**，叉号是没有合格读数的**测绘站位**。打开 FIG 可点选站位查看站号和读数，完整对照见 `floorplan_stations.csv`。彩色面是估计；可达区内灰色未估计，墙内白色在实测可达区外。
- `floorplan_stations.csv` 区分 `accepted`（至少一趟有合格读数）、`no_accepted_point`（存在同校准下已验证的记录但没有合格读数）和 `no_verified_event`（未找到已验证记录，可能是未触发或整份证据未通过）。后两者不补造读数；已有 CSV 行的排除原因见 `excluded_rows.csv`。
- `coverage.json` 记录底图原件及校准指纹、采用的 RunID、房间面积、可达面积和插值支撑面积。支撑比例的分母是**探头实测可达面积**。计算时对有效站点观测位置均值做平面三角剖分，以可达区裁切每个三角形后取面积并作线性插值，既不向凸包外推，也不填凹口。少于三个非共线有效站时只画点，`points_only` 表示无二维插值，不能把 `0` 解读为“没有采过样”。
- 比例不代表探头实际走遍的面积、预测精度或可通行性。裁切只限制哪里着色，边界两侧的点仍可能共同影响估计；不把凹口当传热模型。多趟数据按站等权，`N_runs` 和趟间 SD 见 `station_summary.csv`；同站漂移、发布时间和对时误差仍影响估计。`coverage.json` 的最大误差是已接受记录的汇总，不是定位精度上界。

### 复现与验收

最小可运行示例由测试脚本生成。它用四个非共线的合成观测、一个带凹口的简单边界和一条合成路线覆盖完整接口，名称标为 `UNIT_TEST_ONLY_NOT_FIELD_DATA`。示例不复制到现场数据目录。

```bash
# 把 /新的临时路径/... 替换为检出目录之外、尚不存在的子目录。
python3 -I -B matlab/tests/prepare_timed_room.py /新的临时路径/survey-demo floorplan
```

```matlab
addpath('matlab');
map_room("/新的临时路径/survey-demo", "/新的临时路径/survey-demo-maps", ...
    "room_moving", "/新的临时路径/survey-demo/room survey & test.json");
```

该例的已知几何答案是：房间 `80 m²`、可达 `42 m²`、支撑 `20 m²`；凹口和凸包外应无着色。把生成命令的场景换成 `floorplanPoints` 可复现无路线、只有两个有效点的情况（另用新目录）。`run_offline_tests()` 会检查 FIG 中两图是否共用同一组裁切网格、凹口是否留白、点和值是否正确，以及错误校准摘要、预检 JSON 或边界外观测是否被拒绝。

现场验收时，用 #10 的原件运行上述正式命令。在同一组输入上另开目录生成不带底图的 #5 双图，核对两版 `accepted_events.csv`、`station_summary.csv` 一致，再比对墙内留白、叉号、路线和 `coverage.json`。两种模式的插值方法不同，不要求颜色逐像素一致。请另一名组员按同样命令复跑，对照站表和面积；组内保留命令、输入指纹、两张正式图、站表和对照结果。**测试示例不替代 #10 的正式图和复核。**
