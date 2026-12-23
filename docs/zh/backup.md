# 在线备份与恢复演练

语言：[English](../backup.md) | [中文](backup.md)　·　[返回 README](../../README.zh.md)

## 每天至少备份一次，升级前另备一份

请在已安装项目环境的 Unix 主机上指定实际库路径。SQLite 在线备份以只读方式打开已有数据库，
能读到 WAL 中已提交的变更。保留运行库及其配套文件，单独复制主文件可能漏掉订单。

先挂载**另一块已加密的磁盘**，每个库单独建一个备份目录。请使用服务用户拥有的可信路径，
目录权限为 `0700`，文件为 `0600`，不要使用符号链接。文件系统须支持硬链接和目录同步。
工具只比较设备号，无法确认磁盘是否物理独立、是否已加密。`--allow-same-device` 仅供同盘测试。
工具本身**不加密**。快照包含设置、凭据和交易授权，备份盘和解密密钥应分开保管。
另行加密备份 `.env` 等外部配置。

在项目目录运行以下命令，先把示例路径换成实际路径。

```bash
uv run --no-sync python -m advisor.backup create /srv/example/data/advisor.sqlite3 /mnt/encrypted/advisor
uv run --no-sync python -m advisor.backup drill /mnt/encrypted/advisor --max-age-hours 36
```

工具先检查仅自己可读写的临时副本，验证通过后原子发布独立快照，不覆盖已有文件。
文件名包含备份开始时间（UTC）和 SHA-256 校验和，请保留原名。校验和可发现意外损坏，
有权改文件的人也能改名，因此只使用可信介质。

演练将最新快照还原到备份盘上的临时目录，核对校验和，执行 SQLite 的 `quick_check` 和
`foreign_key_check`，结束后移除临时副本。请对照创建和演练时的 JSON 日志，核对关键表行数及
`last_order_update`。该时间仅表示本地最后一次更新订单状态的时刻，可能为空，不能证明券商已成交。
所有命令均不加载服务设置、不迁移数据库、不启动服务、不联系券商。

## 定时运行与监测

[systemd 示例](../systemd/)默认未安装、未启用。手动验证后，按需修改两个服务的工作目录
（默认为 `%h/QuantPixie`，项目需已安装到 `.venv`）。创建权限为 `0600` 的
`~/.config/quantpixie/backup.conf`，仅填入两个绝对路径。

```ini
SOURCE=/srv/example/data/advisor.sqlite3
VAULT=/mnt/encrypted/advisor
```

决定启用时，将四个文件复制到 `~/.config/systemd/user/`，依次执行
`systemctl --user daemon-reload` 和
`systemctl --user enable --now quantpixie-backup.timer quantpixie-drill.timer`。
默认按本地时间每天 02:15 备份、周日 04:15 演练，定时器激活时会补跑错过的任务。
确保用户服务管理器在无人登录时仍运行，备份盘保持挂载。用 `systemctl --user list-timers` 检查计划，
用 `journalctl --user -u quantpixie-backup.service -u quantpixie-drill.service` 查日志。
演练失败不会自动退回旧快照。

手动完成第一次备份后，可在服务的环境变量中把 `ADVISOR_BACKUP_DIR` 设为备份目录并重启。服务每小时查看一次
最新快照的文件名，超过 36 小时没有新快照就发一条一般提醒，未恢复时每周再提醒一次。
这项检查不读取快照内容，演练是否通过仍需查看日志。

备份或演练失败时，请保留可疑文件，检查挂载点、权限、是否有额外一份完整副本所需的空间，以及数据库锁。

如果无法接受损失一天的订单记录，请缩短间隔。建议至少保留最近 7 份日备份、4 份周备份和升级前快照。
请监控剩余空间，另行安排保留策略。命令不会自动删除已发布的快照。

## 隔离恢复

在加密盘上新建私有空目录，把 SNAPSHOT 换成完整文件名。

```bash
uv run --no-sync python -m advisor.backup restore /mnt/encrypted/advisor/SNAPSHOT /mnt/encrypted/recovery
```

此操作仅生成 `recovered.sqlite3`，请保持副本与服务和券商隔离。切换前先停止写入，保全当前库、
WAL 和配套文件，在隔离副本上验证程序和库结构兼容性。旧版不保证兼容。只有确认升级后没有新写入、
没有券商活动，才考虑回到升级前快照。否则先按券商原始回执核对订单、审批和成交，优先在新版修复。
不要直接覆盖运行库，不要依据快照补发订单或恢复交易。重新连接前须复核凭据、未结订单及交易授权。

报告列出数据库结构版本。无版本号的旧库按 0 处理，本版在迁移成功后写入版本 1，
遇到更高版本时会在改动数据库前停止。过去没有版本检查的旧程序无法提供此保护。
演练和恢复都**只在恢复副本中**清除看板登录会话、关闭下单相关开关，原快照保留原有设置。
副本会关闭事件监测及其付费开关，停用尚在等待的预授权、公告盯守和持续授权，暂停未结日内订单的自动处理，待发提醒改为待核实。
快照里缺少回执，无法证明订单或提醒没有发出。请先到券商逐一核对订单和持仓，并核实收件记录，
再决定是否重新授权或手动补发。这些本地操作不会撤销券商挂单，也不会替你管理退出。
