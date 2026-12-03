# 实时路线与采集面板：验收步骤

路线图是草图，显示按时间估计的路段和计划点，不输出小车连续位置。路线图显示后台当前路线的 RunID；采集面板也能主动选历史 RunID。核对本趟结果前先确认两个面板是否指向同一趟，不用上一趟的读数补本趟缺点。

## 不用主板的复验

从仓库根目录运行。Node.js 22+；浏览器演练另需安装 Chrome。`CHROME` 换成自己的可执行文件路径。

```bash
node --test frontend/tests/acquisition.test.cjs frontend/tests/route-map.test.cjs
CHROME='/path/to/chrome' node frontend/tests/live-acquisition-browser.cjs
```

浏览器演练只启动一个新的本机回环服务，使用 [#4 软件回放](examples/timed-acquisition/README.md)已提交的 CSV 和清单；不用小车、已有浏览器配置或真实令牌，不接受任何写请求。预期最后打印 `PASS SOFTWARE_FIXTURE`。它在真实 Chrome 中核对：

1. 刷新后仍从服务器确认原 RunID。模拟未封存的正式定时运行不能下载最终文件。
2. 断网后两个面板保留最后一次收到的记录并明确标记；路线图不再高亮当前位置，采集和导出按钮禁用。
3. 模拟断网期间换趟，重连后两个面板显示新的 RunID。表格区分触发时间和 DHT11 发布时间；失败不显示温湿度或发布时间。
4. 新一趟显示已封存后，浏览器下载该 RunID 的 CSV 和清单。测试逐字节核对两个文件，且不发送写请求。

## 现场留证（随 #10）

不要为了做断网演示打断正在驾驶的小车。由现场组员在合法、可控的一趟测试中记录：路线图出现至少一个新点、采集状态前后变化、两个面板的 RunID，以及停车并封存后下载两份文件。要演示刷新或断网，安排在车已停稳并且无正在保存的操作时。保留截图或短录像、采集版本和同一 RunID 的原件；含身份的证据留在组内。

网页下载名为 `run_manifest_<RunID>.json`。在单独的本趟目录里，把它的**副本**命名为 `run_manifest.json`，与同一 RunID 的原始 CSV 放在一起，文件字节不改，再交给 [#3 位置核验](TIMED_POSITION_REVIEW.md)。同一趟的哈希核对以清单的 `raw_csv_sha256` 为准。
