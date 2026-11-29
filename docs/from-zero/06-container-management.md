# 06　在一台 Linux 虚机上用容器统一管理实验室

本章可直接在有 Docker Engine 和 Compose 插件的 Linux 上复现。主机只需提供一个 Docker 引擎，商品 API、Redis、Nginx、Prometheus、Grafana、node_exporter、cAdvisor 和管理器分别在容器中运行。管理器负责初始化或恢复活动槽、拉起监控、运行自愈进程，并在统一停机时按顺序收尾。K3s 的部署和生命周期见[第二章](02-k3s-monitoring.md)。

## 1. 准备主机、目录和配置

新机器先按[第一章的第 1–4 节](01-linux-compose.md)安装 Docker、取得源码并生成私有 `.env`。在虚机的 root Bash 进入项目目录，确认管理脚本来自当前源码。如果采用 Release 附件，解包方法见[教程首页](README.md)。以下命令假设安装目录是 `/opt/sre-failure-lab`。

```bash
cd /opt/sre-failure-lab
docker version
docker compose version
test -S /var/run/docker.sock
ss -lnt
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}'
systemctl is-active sre-lab.service sre-lab-healer.service || true
```

若此机原来由本项目 systemd 单元管理，在决定迁移后执行 `systemctl disable --now sre-lab.service`；若自愈单元仍然活动，执行 `systemctl stop sre-lab-healer.service` 并确认停止。停机将短暂中断原商品入口。沿用原项目目录、`.env`、`runtime/`、已固定的镜像和数据卷。管理器与宿主机自愈进程同时运行，会重复探测或相互争抢操作锁。新装机器直接选容器管理模式即可。

| 配置 | 含义 |
| --- | --- |
| `LAB_TOKEN`、`GRAFANA_ADMIN_PASSWORD` | 第一章生成的本机凭据，分别用于实验接口、Grafana 初始管理员。用 `stat -c '%a %n' .env` 确认权限为 600。 |
| `RUNTIME_BIND_HOST` | 建议在 `.env` 设为 `127.0.0.1`，让商品入口 18000 和 Grafana 3000 仅在虚机本地监听。 |
| `METRICS_HOST_GATEWAY` | 填 Docker 默认 bridge 的实际网关地址，供主机指标抓取；node_exporter 监听该地址的 9100。 |
| `RUNTIME_PROMETHEUS_PORT` | 真实栈的 Prometheus 宿主机端口，监听 127.0.0.1。默认 9090；135 上 9090 已有监听，使用 19091。容器网络中 Prometheus 仍用 9090，Grafana 的内部数据源地址沿用原配置。 |
| `API_CPUS`、`API_MEMORY_LIMIT` | 每个 API 容器的 CPU 和内存上限，默认 1 核、256 MiB。 |
| 真实栈配置和状态 | [业务及监控清单](../../compose.runtime.yaml)、[管理容器清单](../../compose.manager.yaml)、镜像中的 [ops](../../ops)。`runtime/state.json`、`runtime/images.env`、`runtime/healing.json` 和 `runtime/events.jsonl` 分别保存活动槽及发布阶段、镜像引用、自愈预算和事件。Prometheus 与 Grafana 使用命名卷；Redis 是临时商品缓存。 |

在 `.env` 中设置或更新希望使用的端口，每个变量保留一条生效的赋值。示例为 `RUNTIME_PROMETHEUS_PORT=19091`。如果 API 槽 18001/18002、商品入口 18000、Grafana 3000 或网桥的 9100 已被占用，先核对占用者及本项目已有实例，再选择部署位置。

## 2. 构建，并从一个入口启动服务

在项目根目录执行。首次需要取得镜像。先准备已带 Python 的商品镜像，然后构建管理镜像；构建器会在目标 Linux 主机准备匹配其架构的 Docker CLI 和 Compose 插件。管理器通过宿主机的 Docker socket 对两个 Compose 项目执行操作；能修改管理器、它加载的代码或这个 socket 的用户可以控制该主机的 Docker 引擎。请使用管理员拥有的项目目录和本机 socket。

```bash
cd /opt/sre-failure-lab
docker compose -f compose.runtime.yaml --profile slots config --quiet
docker compose -f compose.runtime.yaml pull redis edge prometheus grafana node-exporter cadvisor
docker image inspect sre-lab-api:0.3.0 >/dev/null 2>&1 ||
  docker build --build-arg APP_VERSION=0.3.0 -t sre-lab-api:0.3.0 .
bash scripts/manage_container.sh build
install -m 0644 ops/sre-lab-container.service /etc/systemd/system/sre-lab-container.service
systemctl daemon-reload
systemctl enable --now sre-lab-container.service
systemctl is-active sre-lab-container.service
bash scripts/manage_container.sh status
```

这个 [systemd 单元](../../ops/sre-lab-container.service) 运行统一启停脚本，工作目录为 `/opt/sre-failure-lab`。`active (exited)` 是 oneshot 单元成功完成启动时的正常状态；管理器和自愈进程在容器里继续运行。`bash scripts/manage_container.sh status` 还会查询实际容器，正常时业务报告显示 `phase: idle` 和 `all_running: true`。纯 Docker 管理方式可将上述四条 systemd 安装与启动命令替换为 `bash scripts/manage_container.sh start`。日常选用同一个入口启停，以便单元状态和容器状态一致。

`sre-lab-manager` 项目负责管理器本身，`sre-lab` 项目负责业务和监控。首次启动建立 blue 活动槽，部署过候选版本后还可能有 green。审核两个项目的服务列表，可用下面的只读命令。

```bash
for project in sre-lab-manager sre-lab; do
  docker ps -a --filter "label=com.docker.compose.project=$project" \
    --format '{{.Names}} {{.Image}} {{.Status}}'
done
curl -fsS http://127.0.0.1:18000/health/ready
curl -si http://127.0.0.1:18000/products/2
curl -si http://127.0.0.1:18000/products/2
curl -fsS http://127.0.0.1:3000/api/health
```

应看到 Redis 就绪、商品两次均返回 200、第二次为 `X-Cache: HIT`，Grafana 返回 `database: ok`。检查 Prometheus 时使用本机实际配置的端口；135 的示例是 `curl -fsS http://127.0.0.1:19091/-/ready`。在个人电脑上将下面命令中的 `user@VM_IP` 换成虚机登录账号和地址并保持终端打开，浏览器可访问 `http://127.0.0.1:18000/docs` 和 `http://127.0.0.1:3000`。

```bash
ssh -NT -o ExitOnForwardFailure=yes -L 18000:127.0.0.1:18000 \
  -L 3000:127.0.0.1:3000 user@VM_IP
```

## 3. 验证真实自愈

选择专用实验窗口，先确认商品查询正常、发布阶段为 idle。下面只定位并停止当前 `sre-lab` 项目的 Redis 容器。自愈探测会自动重启这个容器；事件保存在宿主机，可在另一个终端用 `tail -f runtime/events.jsonl` 看新事件。

```bash
cd /opt/sre-failure-lab
(
  set -eu
  redis_id=$(docker ps -q --filter label=com.docker.compose.project=sre-lab \
    --filter label=com.docker.compose.service=redis)
  test "$(printf '%s\n' "$redis_id" | grep -c .)" -eq 1
  old_lines=$(wc -l < runtime/events.jsonl)
  docker stop "$redis_id"
  for attempt in $(seq 1 90); do
    if tail -n "+$((old_lines + 1))" runtime/events.jsonl | grep -q healing_recovery_verified; then
      break
    fi
    sleep 1
  done
  tail -n "+$((old_lines + 1))" runtime/events.jsonl | grep healing_recovery_verified
  docker exec "$redis_id" redis-cli ping
  curl -fsS http://127.0.0.1:18000/health/ready
)
```

验收时核对新事件的 `service` 为 `redis`，响应依次为 `PONG` 与 Redis 就绪。演练中若无恢复事件，先查 `runtime/healing.json` 和管理器日志，区分自愈预算耗尽、正在发布、镜像丢失和 Docker socket 不可用。需要立即恢复原服务时，从刚才核对过的项目容器启动 Redis，再查就绪接口。

## 4. 启停、发布和回滚

| 操作 | 在项目根目录运行 |
| --- | --- |
| 整栈状态、管理器日志 | `bash scripts/manage_container.sh status`、`bash scripts/manage_container.sh logs` |
| systemd 统一启停 | `systemctl stop sre-lab-container`、`systemctl start sre-lab-container`、`systemctl restart sre-lab-container` |
| systemd 状态和启停记录 | `systemctl status sre-lab-container --no-pager`、`journalctl -u sre-lab-container -b --no-pager` |
| 纯 Docker 模式启停 | `bash scripts/manage_container.sh stop`、`bash scripts/manage_container.sh start`、`bash scripts/manage_container.sh restart` |
| 发布已经构建的候选镜像 | `bash scripts/manage_container.sh deploy sre-lab-api:0.3.1` |
| 回到上一可用槽 | `bash scripts/manage_container.sh rollback`，需已成功发布并保留上一槽 |

停服验收会中断服务。在演练窗口执行下列步骤，结束后让整栈保持就绪。

```bash
cd /opt/sre-failure-lab
(
  set -eu
  systemctl stop sre-lab-container.service
  test -z "$(docker ps -q --filter label=com.docker.compose.project=sre-lab)"
  test -z "$(docker ps -q --filter label=com.docker.compose.project=sre-lab-manager)"
  test -s runtime/state.json
  systemctl start sre-lab-container.service
  bash scripts/manage_container.sh status
  curl -fsS http://127.0.0.1:18000/health/ready
)
```

发布前在主机查看候选镜像及其版本。首次准备 `0.3.1` 时运行 `docker build --build-arg APP_VERSION=0.3.1 -t sre-lab-api:0.3.1 .`。发布和回滚后分别查询 `/version` 与响应头 `X-Deployment-Slot`，核对接流量的镜像与槽。发布观察、活动槽及重试预算等原理见[第四章](04-operations.md)。

## 5. 135 实机验收记录

2026-11-29，在一台 ARM64 Rocky Linux 10.2 虚机上使用 Docker Engine 29.10.1 和 Compose 5.8.1 完成了以下验收。

| 操作 | 实际结果 |
| --- | --- |
| 通过 systemd 停止、启动、重启整栈 | 停止后两个 Compose 项目运行容器数均为 0，发布状态文件仍在。启动和重启后商品 API 与 Redis 均就绪，单元已启用开机自启。 |
| 停止 Redis，继续查商品 | 故障期间商品返回 HTTP 200、`X-Cache: BYPASS`。从停止 Redis 至控制器自动重启并验证恢复为 23.37 秒。 |
| 发布，再回滚 | 发布后 green 槽接流量并返回 `0.3.1`。回滚后 blue 槽接流量并返回 `0.3.0`。这两个版本号属于演练用商品镜像。 |
| 查看回滚后的状态与监控 | 1 个管理容器健康，8 个业务与监控容器运行。Prometheus 的 5 个抓取目标全部为 UP，主机 CPU、内存、磁盘和容器 CPU 均有样本，Grafana 数据库健康。 |
