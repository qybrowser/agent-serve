# 服务启停脚本

统一管理脚本支持 `backend`、`frontend`、`opensearch` 三项服务，并可分别执行 `start`、`stop`、`status`。

## Linux

在项目根目录运行：

```bash
bash scripts/service.sh backend start
bash scripts/service.sh frontend start
bash scripts/service.sh opensearch start

bash scripts/service.sh backend status
bash scripts/service.sh frontend stop
```

OpenSearch 默认目录为 `/data/soft/opensearch-3.8.0`。如安装在其他位置，可通过 `OPENSEARCH_HOME` 指定：

```bash
OPENSEARCH_HOME=/opt/opensearch-3.8.0 bash scripts/service.sh opensearch start
```

## Windows PowerShell

在项目根目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 backend start
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 frontend start
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 opensearch start

powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 backend status
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 frontend stop
```

OpenSearch 默认目录为 `D:\soft\opensearch-3.8.0`。如安装在其他位置，可在当前 PowerShell 会话设置 `OPENSEARCH_HOME`：

```powershell
$env:OPENSEARCH_HOME = 'E:\tools\opensearch-3.8.0'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\service.ps1 opensearch start
```

服务均绑定 `127.0.0.1`：后端端口 `8001`、前端端口 `6173`、OpenSearch HTTP 端口 `9200`（Transport 端口 `9300`）。日志写入 `var/log/`，PID 记录写入 `var/run/`。`stop` 只会停止由对应脚本启动并记录的进程。若 OpenSearch 目录或启动器不存在，脚本会提示默认路径及 `OPENSEARCH_HOME` 覆盖方式。
