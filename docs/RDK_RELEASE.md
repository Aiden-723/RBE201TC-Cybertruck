# RDK 发布：打包、预检、切换与回退

适用于已经运行 `rbe201tc-monitor.service` 和 `rbe201tc-sensors.service`、使用 `~/rbe201tc-sensor-studio/readonly-current` 发布指针的 RDK X5。它不是首次装机工具。已通过离线演练；板端服务、硬件和现场操作还需负责人验收。不要用历史固定哈希脚本 `tools/deploy_web_acquisition.py` 安装此版本。

## 1. 在电脑上打包

以下示例用 Bash、Git 和 Python 3.10+。在干净检出的仓库根目录运行；Windows 上若 Python 命令叫 `python`，把电脑端的 `python3` 换成 `python`。`origin/main` 只是示例起点；把 `REV` 固定为组内已经核对、同意上车的那个提交。更新远端分支不会自动打包或部署。

```bash
git fetch origin
REV=$(git rev-parse origin/main)
git show --no-patch --oneline "$REV"
PKG="rbe201tc-${REV:0:12}.zip"
python3 -I -B tools/deploy_release.py --build "$REV" --output "$PKG"
unzip -p "$PKG" release-manifest.json
```

保留命令输出中的完整 `commit`、`sha256` 和 ZIP。打包只读该提交的 Git 对象，不会混入本地修改。包内清单列出每个运行文件的 SHA-256；同一提交重复构建的 ZIP 字节相同。包只收录 `backend/` 顶层 Python、`frontend/` 顶层网页资源、`deploy/start_monitor.py` 和 `deploy/imu_route.json`。不包含测试、Git 历史、凭据、原生 DHT11 程序、systemd/udev 安装文件或已有实验数据。

改动后端、前端或车端启动和路线配置时，从审核后的新提交生成新包。只改 MATLAB、说明或测试时，现场可继续用已验证的旧包。ZIP 哈希应取自可信的打包输出，不要把从未知来源收到的 ZIP 和它附带的哈希当作可信发布。

## 2. 传到板上，先预检

使用组员本人已经配置并核验主机密钥的 SSH 别名。示例的 `BOARD` 和 `SSH_CONFIG` 按实际配置替换；脚本不找密码、私钥或 SSH 配置。只把脚本和 ZIP 传进新建的暂存目录，不传进正在运行的发布目录。

```bash
BOARD=rbe201tc-wifi
SSH_CONFIG="$HOME/.ssh/config"
INBOX=$(ssh -F "$SSH_CONFIG" "$BOARD" 'mktemp -d "$HOME/rbe201tc-inbox.XXXXXXXX"') &&
  scp -F "$SSH_CONFIG" tools/deploy_release.py "$PKG" "$BOARD:$INBOX/" &&
  printf '板端暂存目录：%s\n' "$INBOX" &&
  ssh -F "$SSH_CONFIG" "$BOARD"
```

登录后用既有服务账户 `sunrise` 执行，**不要对整段脚本用 `sudo`**。把下面三处示例值替换为第一步和上传命令的实际输出。如果板端已有 `DEVICE_CONSOLE_TOKEN`，只用可信的组内方式把相同令牌放进当前 shell 的环境；不要把它写进命令行参数、发布记录或 GitHub。

```bash
INBOX='/home/sunrise/rbe201tc-inbox.实际后缀'
PKG="$INBOX/rbe201tc-实际提交短号.zip"
ZIP_SHA='打包命令输出的完整64位sha256'
python3 -I -B "$INBOX/deploy_release.py" --check "$PKG" --sha256 "$ZIP_SHA"
```

`--check` 不安装、不重启、不请求 `sudo`。它核对 ZIP、当前发布指针、监控进程实际工作目录和参数、两项服务及待处理的 systemd 作业，也检查当前网页、相机、循线、DHT11、IMU、15 弯、自动 PWM 650 和 34 站定时采集。只接受明确解除使能、输出为零、无正在进行或已准备的采集。当前目录若是旧版而没有发布清单，结果会显示 `legacy` 和 `commit: null`；不要用目录名猜提交号。若现有服务参数或采样器与本方案不符，先查清板端安装，不能跳过预检。

核对并记录 `release.directory`（旧目录）、`candidate_commit`、`package_sha256` 和 `sensors_id`。这个检查不证明电机物理停稳、时钟已与录像对齐，或路线能在实车上完整跑完。

## 3. 切换并核对结果

由现场负责人操作。先停车、结束并导出采集，关闭控制台及其它能发控制或采集请求的客户端，确保只有一人在维护。用现场认可的方法隔离运动（例如固定车体并让驱动轮离地），保持板端和 USB 设备连接，不要插拔电机或 IMU USB、改动服务或并行操作。USB 重连服务可能触发监控重启；脚本能拒绝已看到的竞争作业，但不能锁住其它人的终端、USB 事件或物理设备。无法满足这些条件就不加 `--confirm-isolated`。

`--apply` / `--rollback` 需要现有账户能用非交互式 `sudo -n` 启停监控服务。没有此权限时交给板端管理员，不为本工具另开通用权限。下面的命令会改变板端运行版本：

```bash
python3 -I -B "$INBOX/deploy_release.py" --apply "$PKG" --sha256 "$ZIP_SHA" --confirm-isolated
python3 -I -B "$INBOX/deploy_release.py" --check "$PKG" --sha256 "$ZIP_SHA"
```

脚本把候选版放到 `releases/git-<完整提交>`，不覆盖老目录。板端 DHT11 程序从当前目录原样复制，另记哈希；采样进程沿用原实例。如果包里的采样脚本与板上当前脚本不同，本工具会拒绝部署，应另做采样服务的升级方案。切换前再查一次空闲和进程身份；确认监控停止后才原子替换 `readonly-current`，再通过原 systemd 服务启动。脚本不改 Wi-Fi、设备别名、服务定义或持久数据，也不打开设备或发控制请求。监控仍按原有逻辑下发停车指令，并在启动时把历史上未正常结束的循线试验标记为中断。

成功后保存输出，核对以下字段，再用原 SSH 转发打开控制台，**先不开车**：

- `release.commit` 和 `candidate_commit` 都是打包时的完整提交；`previous_release` 是原目录名。版本核对用当前进程工作目录、清单和运行文件，不只看包有没有传到板上。
- `monitor_id` 已更换，前后 `sensors_id` 相同，`dht_publication_advanced: true`，网页能加载，传感器读数持续更新。
- `turns: 15`、`autonomous_pwm: 650`、`timed_stations: 34`，新监控的 `drive_commands_sent: 0`。这是程序计数，不是轮速测量。不要为验证部署而使能或发非零指令。
- 核对已有 CSV 和 `run_manifest.json` 仍可查看。若为课程留证，可对同一份已封存文件在切换前后分别运行 `sha256sum`，比较哈希，不上传真实数据或认证信息。

## 4. 回退或排查异常

启用候选版后若健康检查失败，脚本会尝试确认其未运行或明确空闲，安全停止后恢复原指针，再验证旧监控。出现 `previous release restored and verified` 表示新版**没有**部署成功，旧版已恢复；本次命令仍以非零退出。出现 `manual inspection required` 时不要重复安装：保持运动隔离，核对当前指针、服务状态和日志。活着但无法读出空闲状态、有控制或采集、或有竞争服务作业时，不会盲目改指针或再启动一份监控。断电、SSH 断开或手动中断也不能假定已回退。

在同样的维护条件下，可显式回到已验证、仍保留的旧目录。用前一步保存的 `previous_release`（如果没有成功输出，用预检记录的 `release.directory`），不要填任意路径：

```bash
PREVIOUS='预检记录的实际旧目录名'
python3 -I -B "$INBOX/deploy_release.py" --rollback "$PREVIOUS" --confirm-isolated
```

显式回退也要通过空闲和服务检查，且不会删除候选目录或采集文件。若无法满足前提，现场负责人先只读检查，不手动另启第二个监控或采样器：

```bash
readlink /home/sunrise/rbe201tc-sensor-studio/readonly-current
systemctl show rbe201tc-monitor.service rbe201tc-sensors.service -p ActiveState -p MainPID -p InvocationID -p WorkingDirectory -p ExecStart
journalctl -u rbe201tc-monitor.service -n 50 --no-pager
```

## 离线复验

```bash
python3 -B -m unittest discover -s tools/tests -p 'test_deploy_release*.py'
python3 scripts/check_all.py
```

Linux 下测试使用临时发布目录、真实符号链接和模拟的 systemd/HTTP 状态，不连小车。覆盖可复现构建、哈希错误、只读预检、活动控制/采集拒绝、安装失败、健康不达标后的恢复、无法确认安全时拒绝回退，以及原实验文件哈希不变。现场验收另记预检和切换后报告；本地测试结果不能填作实车证据。
