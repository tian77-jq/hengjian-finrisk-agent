# 单机回环工作台镜像。
#
# 它解决什么：把"运行环境"固定下来（Python 3.13、无第三方运行时依赖、可复算的
# 源码哈希），并提供容器级的健康检查。
#
# 它不解决什么：**不做对外暴露**。工作台自带 origin 白名单（见 web/server.py
# 的 `_guard`），只认 127.0.0.1 / localhost。要做多用户对外服务，需要先补鉴权
# 与白名单机制，不能靠 `--host 0.0.0.0` 硬顶。
FROM python:3.13-slim

# PYTHONPATH 指向源码树：本项目零第三方运行时依赖，不需要 pip install，
# 也就不需要构建 system 包、不需要编译缓存（镜像更小、供应链更短）。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    FINRISK_MODEL_MODE=off

RUN groupadd --system --gid 10001 finrisk \
 && useradd --system --uid 10001 --gid finrisk --home-dir /app --shell /usr/sbin/nologin finrisk

WORKDIR /app

# 清单校验会重算 src+tests+tools+docs 的哈希，所以四棵树都要进镜像；
# 少拷一棵，/healthz 就会永远报 manifest 漂移（那不是误报，是构建漏了东西）。
COPY --chown=10001:10001 pyproject.toml build_manifest.json requirements.lock ./
COPY --chown=10001:10001 src ./src
COPY --chown=10001:10001 tests ./tests
COPY --chown=10001:10001 tools ./tools
COPY --chown=10001:10001 docs ./docs
COPY --chown=10001:10001 badcases ./badcases

RUN mkdir -p /data/reports && chown -R 10001:10001 /data

USER 10001
EXPOSE 8765

# 显式绕过代理：基础镜像/宿主若注入 HTTP_PROXY，回环探针会被劫持成 502，
# 编排器会把健康实例误判为故障。503 时 urlopen 抛异常 -> 非 0 -> unhealthy。
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys;o=urllib.request.build_opener(urllib.request.ProxyHandler({}));r=o.open('http://127.0.0.1:8765/healthz',timeout=4);sys.exit(0 if r.status==200 else 1)"]

# 必须绑回环：`finrisk.web.__main__` 会拒绝任何非回环 host（"只能监听回环地址；
# 本阶段不做公网发布"），这是产品层的有意门禁，不是部署配置项。
#
# 由此产生一个必须讲清的后果：容器**不能**通过 `-p` 对外提供页面——容器内
# 127.0.0.1 接不到 docker 的转发流量。本镜像的定位是「环境一致 + 自检」：
# 用于 CI 里跑测试、验证健康检查、复现同一份源码，不承担对外服务。
# 要做对外服务，前置条件是补鉴权与来源白名单（仍未闭合）。
CMD ["python", "-m", "finrisk.cli", "serve", \
     "--db", "/data/workbench.db", \
     "--out", "/data/reports", \
     "--host", "127.0.0.1", \
     "--port", "8765"]
