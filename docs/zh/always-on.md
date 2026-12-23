# 让 Advisor 一直运行

[English](../always-on.md) · [返回 README](../../README.zh.md)

把服务放在另一台不断电、不会休眠的机器上，日常用的电脑关机后，Advisor 还能检查价位和消息。只保留一台机器执行同一账户的预授权。迁移前先核对原来的授权和券商挂单。桌面版选「连接服务器」，不要再开本机实例。以下步骤供自托管试用，镜像尚未完成实机构建、重启和订阅登录验证。

- **旧电脑**。装好 Docker 和 Compose，接通电源，关闭自动休眠，检查合盖后的行为。确认 Docker 能随系统启动，有些桌面系统要先登录。
- **NAS**。确认支持 Linux 容器和 Compose。用本机磁盘上的命名卷存放数据，别把运行中的 SQLite 库放在 SMB 或 NFS 共享盘。发布流程构建 x86-64 镜像，ARM 设备须自行构建并验证依赖。
- **小型云主机**。选能长期运行的 Linux 主机，启用磁盘加密和私有网络。防火墙不要开放 8600。主机管理员能读取容器配置和数据，券商凭据和订阅都只放在可信主机上。

## 启动并检查

在可信版本的仓库根目录，用 Bash 执行下列命令。密码至少 8 个字符，请用密码管理器生成长密码。容器固定使用这个密码，改密码后要重建容器。不要把密码写进命令历史或公开 Compose 展开的配置。

```bash
read -rsp 'Advisor password: ' ADVISOR_PASSWORD && echo
export ADVISOR_PASSWORD
docker compose up -d --build
docker compose ps
docker compose exec advisor python -m advisor.health /var/lib/advisor
```

先在主机上打开 <http://127.0.0.1:8600>，确认要登录。远程主机可以先用 `ssh -L 8600:127.0.0.1:8600 user@host` 转发。数据留在 `advisor-data` 卷里。重启主机后，先用 `docker compose ps` 确认容器自动恢复并显示 healthy，再核对自选股、最近报价和券商回执。主动停止的容器不会自己启动。心跳检查不能证明行情及时或模型可用，单纯显示 unhealthy 也不会触发 Docker 重启。

## 连接模型和手机

镜像按桌面版锁定的版本安装 OpenCodex。在「模型」页选「看板自带的独立实例」，在主机终端执行以下命令。按服务商提示在浏览器完成订阅授权，再核对状态。订阅和用量按各家的规则计算。

```bash
docker compose exec -e ADVISOR_PASSWORD= advisor advisor opencodex login codex
docker compose exec -e ADVISOR_PASSWORD= advisor advisor opencodex status
```

容器不会沿用主机的登录。登录资料存放在卷内的 `opencodex/home/`。有些登录方式要求浏览器回调到容器内的本机地址，这时可能无法完成授权。优先用服务商支持的设备码方式。如果没有可用方式，请改用[主机安装](models.md)。不要公开 OpenCodex 的端口，也不要把个人配置目录直接挂进容器。

手机和主机加入同一私有网络，例如 Tailscale。仅授权自己的设备访问。在主机上用 Tailscale Serve 把 `http://127.0.0.1:8600` 转为私网 HTTPS 地址，不要启用 Funnel。将这个根地址设为 `ADVISOR_PUBLIC_URL`，导出变量后重新运行 `docker compose up -d`。用手机打开地址，确认能登录，再断开私网确认无法访问。提醒会使用这个地址。

## 备份和升级

每天和升级前，按[备份指南](backup.md)挂载另一块加密磁盘。示例中的目录须由容器用户（默认 UID 10001）拥有，权限为 0700。先核实挂载点，再执行下列命令。

```bash
docker compose run --rm --no-deps -v /mnt/encrypted/advisor:/vault --entrypoint python advisor -m advisor.backup create /var/lib/advisor/advisor.sqlite3 /vault
docker compose run --rm --no-deps -v /mnt/encrypted/advisor:/vault --entrypoint python advisor -m advisor.backup drill /vault
```

另行保管密码和外部配置。只在隔离环境恢复，不能拿快照里的授权继续下单。升级时在同一目录检出可信版本，重复启动检查。已有 GHCR 镜像时，也可以把 `ADVISOR_IMAGE` 设为并导出 `ghcr.io/quantpixie/advisor:sha-完整提交号`，执行 `docker compose pull` 和 `docker compose up -d --no-build`。不要执行 `docker compose down -v`，它会删除数据卷。
