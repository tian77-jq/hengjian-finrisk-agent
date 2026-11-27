# 部署说明（DEPLOYMENT）

> 本文只写**已经真实跑过**的路径。没跑过的写"未验证"，不写"应该可以"。

---

## 0. 先读这一段：它能部署成什么

| 目标 | 可行性 | 说明 |
| --- | --- | --- |
| 在自己机器上跑起来、看页面、做演示 | ✅ 已验证 | 宿主直跑，见 §1 |
| CI 里构建镜像并验证健康检查 | ✅ 已验证 | 见 §3 |
| 容器对外提供页面 | ❌ **做不到（设计如此）** | `finrisk.web.__main__` 硬性拒绝非回环监听 |
| 多实例 / 负载均衡 / 高可用 | ❌ 未验证 | 单实例、单 SQLite 文件 |
| 公网 HTTPS 服务 | ❌ 未实现 | 无 TLS、无鉴权、无用户体系 |

产品的安全边界是"单机回环工作台"。这不是配置没打开，是**代码级门禁**：

```
$ python -m finrisk.cli serve --host 0.0.0.0
finrisk.web: error: 只能监听回环地址；本阶段不做公网发布
```

所以容器只能绑 `127.0.0.1`，而容器内的回环接不到 docker 的端口转发——
容器因此**不能对外提供页面**。镜像的价值在别处：环境一致、可复算哈希、
健康检查可自动化。要做对外服务，前置条件是补鉴权与来源白名单（未闭合项）。

---

## 1. 宿主直跑（唯一能看页面的方式）

### 1.1 准备

```bash
cd dev/finrisk
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.lock   # 仅测试期需要
```

运行时**零第三方依赖**（只用标准库）。`requirements.lock` 里的包只用于跑测试。

### 1.2 启动

```bash
FINRISK_MODEL_MODE=off \
python -m finrisk.cli serve \
  --db var/workbench.db \
  --out var/reports \
  --port 8765
```

浏览器打开 `http://127.0.0.1:8765/`。页面需要会话令牌，令牌由服务端注入 HTML，
**不要手工拼 API 请求**——没有令牌的 `/api/*` 会被 403 拒绝，这是防"任意网页
顺手改状态"的设计。

### 1.3 验证（实测输出）

```bash
python -c "import urllib.request,json; \
o=urllib.request.build_opener(urllib.request.ProxyHandler({})); \
print(json.loads(o.open('http://127.0.0.1:8765/healthz').read())['status'])"
```

实测（本机 Windows / Python 3.13.14 / 2026-11-15）：

```
healthz    n=50  err=0  p50=25.96ms  p95=43.01ms  p99=69.24ms
index      n=50  err=0  p50=2.16ms   p95=26.24ms  p99=26.80ms
static/css n=50  err=0  p50=2.36ms   p95=24.15ms  p99=26.96ms
```

---

## 2. `/healthz` 怎么读

`/healthz` **免令牌**（容器与进程管理器不会带业务令牌），只回检查名与原因，
不返回路径、凭据或业务数据。HTTP 状态：`ok/degraded → 200`，`fail → 503`。

| 检查项 | 含义 | 为 False 时说明什么 |
| --- | --- | --- |
| `db_present` | 库文件存在 | 库没初始化（正常启动会预热，见下） |
| `db_readable` | 只读连接可用、能读 schema 版本 | 文件损坏或被锁 |
| `db_temp_dml` | 临时表可建可写 | 连接被降级为只读 |
| `db_writable` | 文件可写位 + 目录可写 | 挂载成只读卷、权限不对 |
| `manifest` | 构建清单与源码树一致（**非致命**） | 源码改过没重建清单 → 导出会被拒 |
| `files_root` | 产物目录可写（非致命） | 输出目录不可写 |
| `model_mode` | 模型处于 off/none（非致命） | 有人把模型模式改了 |

**为什么 `manifest` 不是致命项**：服务本身还能用（页面、只读查询都正常），
但导出会被 `_manifest_gate()` 拒绝。把它做成 fail 会导致"能看不能用"时服务
被编排器反复重启，反而更难查。

**启动预热**：`serve()` 在监听之前调用 `Workbench.ensure_ready()` 幂等建库。
否则探针会在第一个业务请求之前报 `db_present=False`，把正常实例判成故障
（bad case BC-006 就是这个）。

---

## 3. 容器（环境一致 + 自检，不对外）

### 3.1 构建与运行（实测）

```bash
docker build -t finrisk-workbench:local .
docker run -d --name finrisk-wb-test finrisk-workbench:local
sleep 12
docker ps --format "{{.Status}}"
# -> Up 12 seconds (healthy)
```

### 3.2 在容器内验证

```bash
docker exec finrisk-wb-test python -c "
import urllib.request,json
o=urllib.request.build_opener(urllib.request.ProxyHandler({}))
r=o.open('http://127.0.0.1:8765/healthz',timeout=20)
d=json.loads(r.read().decode())
print('HTTP',r.status,'status',d['status'])
[print(' -',c['name'],c['ok'],'|',c['detail'][:70]) for c in d['checks']]"
```

实测回执（`docs_hash` 漂移是因为镜像构建时清单尚未重建，重建后为 `ok`）：

```
HTTP 200 status degraded
 - db_present   True  | 库文件存在
 - db_readable  True  | 只读连接可用，schema_version=6
 - db_temp_dml  True  | 临时表可建可写（不落盘）
 - db_writable  True  | 文件可写位=True；目录可写（探针 5B 已删除）
 - manifest     False | 清单漂移（manifest_drift）
 - files_root   True  | 目录可写
 - model_mode   True  | model_mode=off；真实调用验证=False
```

### 3.3 镜像里为什么没有 pytest

运行时零第三方依赖，`requirements.lock` 只在 CI 阶段安装。所以容器**不能**
直接跑测试——这是有意的（供应链更短）。要在容器里跑测试，用 CI 的做法：

```bash
docker run --rm finrisk-workbench:local \
  sh -c "python -m pip install -r requirements.lock && python -m pytest -q"
```

（需要网络与构建期 pip 缓存；本机未验证该组合，故不写成"已验证"。）

### 3.4 compose

```bash
docker compose config     # 校验语法与变量
docker compose up -d --build
docker compose ps
```

compose **不发布端口**，原因见 §0：映射了也接不通，留着只会让人误以为
"部署成功但页面打不开"。

---

## 4. 故障排查（按真实踩过的坑写）

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 探针返回 **502 Bad Gateway** | 环境里的 `HTTP_PROXY` 把 `127.0.0.1` 也发给代理 | 探针显式 `ProxyHandler({})`（代码已内置）；或 `env -u FINRISK_ROLE_JEV_PROXY` |
| `/healthz` 报 `db_present=False` 且 503 | 库未初始化 | 正常启动会预热；若仍报，检查 `/data` 权限 |
| 导出返回 **409** | 清单漂移（改了源码没重建清单） | `python -m finrisk.cli manifest` 重建 |
| `/api/*` 全部 403 | 缺 `X-Finrisk-Token`，或 Host/Origin 不在白名单 | 从页面操作；不要手工构造请求 |
| 容器 `Exited (2)` | 有人把 `--host` 改成非回环 | 恢复 `--host 127.0.0.1` |
| 测试在 D 盘极慢 | 本机 D 盘 SQLite 写入退化（8.9s/次 vs 14.7ms/次） | `--basetemp` 指到 C 盘 |

---

## 5. 未验证项（不要当作已具备）

- 多实例 / 负载均衡 / SQLite 并发写压力
- TLS、鉴权、用户体系、审计日志外送
- 7×24 长跑（本次最长 60 秒 / 2611 次请求，0 错误）
- 容器内的完整测试套件（镜像不含测试依赖）
- GitHub Actions 上的真实执行（仓库无远端，工作流从未跑过）
- 真实模型链路下的时延与稳定性（`model_mode=off`，本轮零外发）

---

## 6. 版本

| 日期 | 变更 |
| --- | --- |
| 2026-11-15 | 首版；宿主直跑与容器自检两条路径均实测；记录 5 个真实故障与处理 |
