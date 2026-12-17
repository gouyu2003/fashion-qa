# Docker 独立部署与迁移指南

本文档说明如何使用单容器镜像（多阶段构建 `frontend/dist`，由后端 `backend.app` 托管静态资源并做 SPA 回退）部署完整的多智能体问答平台。

## 1. 准备工作与环境变量

在项目根目录复制模板并填写真实配置：

```powershell
Copy-Item .env.example .env
```

### 1.1 本机 Docker 验证配置（`local-demo` 模式）

在 `.env` 中确认或补充以下关键项：

```dotenv
DEEPSEEK_API_KEY=<你的真实模型 Key>
DEEPSEEK_BASE_URL=https://ws-vnpe8xe3sz4rh6zx.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
DEEPSEEK_MODEL=deepseek-v4.1-flash-1017

MAQA_AUTH_MODE=local-demo
# 允许宿主机浏览器通过 Docker 网桥访问容器内 local-demo（仍校验 Host 为 localhost/127.0.0.1）
MAQA_LOCAL_ALLOW_CONTAINER_ACCESS=1

# 联网搜索二选一：
# 1) 连接宿主机已运行的 SearXNG：
SEARXNG_BASE_URL=http://host.docker.internal:8080
# 2) 使用本仓库 docker-compose.yml 的 search profile 一并拉起 SearXNG：
# SEARXNG_BASE_URL=http://searxng:8080
```

> 安全说明：只有当 `MAQA_AUTH_MODE=local-demo` 且显式设置 `MAQA_LOCAL_ALLOW_CONTAINER_ACCESS=1` 时，才放行来自容器网桥/私网 IP 的本地测试请求；`enterprise` 模式会忽略该开关，并继续强制要求 HTTPS `MAQA_AUTH_ORIGIN`、强密码与 `Secure` Cookie。

### 1.2 企业生产环境配置（`enterprise` 模式）

正式部署到企业服务器时，需配合外层 HTTPS Nginx 反代使用，并在 `.env` 中关闭本机容器放行、启用 `enterprise` 模式：

```dotenv
MAQA_AUTH_MODE=enterprise
MAQA_AUTH_ORIGIN=https://qa.example.com
MAQA_LOCAL_ALLOW_CONTAINER_ACCESS=0
MAQA_BOOTSTRAP_ADMIN_PASSWORD=<8-128位管理员强密码>
MAQA_BOOTSTRAP_DEMO_PASSWORD=<8-128位成员强密码，必须与管理员密码不同>
```

> 如果复用了曾在本机以默认密码初始化过的 `data/runtime/runs.sqlite3`，请先在本机网页端账号菜单或导入前修改 `admin` 和 `user` 的默认密码，否则 `enterprise` 模式启动会拒绝弱密码。

---

## 2. 构建与启动容器

### 方式 A：只启动平台容器（连接宿主机 SearXNG 或使用外部搜索 API）

```powershell
docker compose build
docker compose up -d
```

### 方式 B：一并启动平台与内置 SearXNG（`search` profile）

先将 `.env` 中 `SEARXNG_BASE_URL` 改为 `http://searxng:8080`（生产环境建议同时修改 `docker/searxng/settings.yml` 中的 `secret_key`），再执行：

```powershell
docker compose --profile search up -d --build
```

查看运行状态与日志：

```powershell
docker compose ps
docker compose logs -f app
```

停止服务（数据保存在宿主机 `./data`，不会丢失）：

```powershell
docker compose down
```

---

## 3. 跨电脑 / 上服务器迁移 `./data` 与 `.env`

Git 仓库仅包含代码与配置模板，以下运行数据默认被 `.gitignore` 忽略且不打入镜像：

- `data/systems/`：系统草稿、已发布版本（`systems.sqlite3`）
- `data/knowledge/`：上传的原始材料、切分语料、BM25/向量索引、知识库数据库（`knowledge.sqlite3`）
- `data/protocols/`：自定义协作协议与发布版本
- `data/runtime/`：用户账号、会话记录、API Key、调用日志与运行历史（`runs.sqlite3`）
- `data/evaluations/`：批量评测任务数据
- `.env`：模型密钥与环境配置

### 迁移步骤

1. **在原机器停止运行中的服务**（确保 SQLite 事务与 WAL 落盘，避免拷贝到半截事务文件）：
   - 本机直接运行：`Ctrl+C` 停止 `uvicorn`；
   - Docker 运行：`docker compose down`。
2. **打包并复制 `./data` 目录与 `.env`**：
   - 将原机器的整个 `data/` 目录（含子目录与 `.sqlite3` 文件）完整复制到目标机器项目根目录 `./data`；
   - 参考 `.env.example` 在目标机器创建或调整 `.env`（例如切换为 `SEARXNG_BASE_URL=http://host.docker.internal:8080` 或 `http://searxng:8080`）。
3. **跨系统路径说明**：
   - 历史上在 Windows 下保存的绝对路径（如 `C:\Users\...\data\knowledge\...`）在 Linux 容器读取时会自动归一化映射到容器 `/app/data/...`；
   - 后续新保存的系统草稿与新发布的系统版本会优先保存相对路径（如 `data/knowledge/...`），不再绑定单机盘符与用户名。
4. **在目标机器启动验证**：
   ```bash
   git pull
   docker compose up -d --build
   ```

---

## 4. 企业运维：外层 Nginx 反向代理配置模板

当企业服务器已有外层 HTTPS Nginx（如独立域名或后续嵌入场景）时，`docker-compose.yml` 默认将平台绑定在 `127.0.0.1:8100`。可参考如下配置模板（请将 `qa.example.com` 与证书路径替换为实际值）：

```nginx
server {
    listen 443 ssl http2;
    server_name qa.example.com;

    ssl_certificate     /etc/nginx/certs/qa.example.com.fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/qa.example.com.key;

    # 支持最大 100 MiB 多文件知识源批量上传（留出 multipart 封装余量）
    client_max_body_size 110M;

    location / {
        proxy_pass http://127.0.0.1:8100;
        proxy_http_version 1.1;

        # 透传真实 Host、协议与客户端链路头
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host  $host;
        proxy_set_header X-Forwarded-Port  $server_port;

        # 保留 Bearer 鉴权头；禁止 Nginx 缓冲以保证 SSE 流式实时输出
        proxy_pass_request_headers on;
        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;

        # 长耗时多智能体推理与流式输出超时（秒）
        proxy_connect_timeout 60s;
        proxy_send_timeout    300s;
        proxy_read_timeout    300s;
    }
}
```

> 若外部仅通过 HTTP 80 端口访问，建议配置 301 跳转至 `https://$host$request_uri`，以匹配 `MAQA_AUTH_MODE=enterprise` 对 HTTPS 同源与 `Secure` Cookie 的要求。
