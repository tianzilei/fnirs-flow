# fnirs-flow v1.3.0 API 核心层只读审计

- 范围：`fnirs_flow/api/` 顶层 `.py`（`app.py, middleware.py, jobs.py, exceptions.py, error_responses.py, models.py, concurrency.py, transaction.py, projects.py, project_use_cases.py, project_bundle.py, portability.py, uri.py, static.py, svg_sanitizer.py, router_dependencies.py, __init__.py`）。
- 方法：逐行阅读 + 依赖链核对 + 在 `.tmp/audit/` 下用 `.venv/bin/python` 做小型 ASGI/线程探针（未跑 pytest、未联网、未修改仓库、未做 git 操作）。
- 结论：10 条真实缺陷，按严重度排序。除第 2 条中标注的窄窗口外，其余现象均已用探针实测复现；不能稳定复现的推断已标「疑似」。

---

## 1. 【高危·安全】“本地才免 key”校验可绕过：UDS 的 `client=None` 直接放行，且完全不校验 Host（DNS rebinding）

**位置**：`fnirs_flow/api/middleware.py:123-124`、`fnirs_flow/api/middleware.py:28-31`

**触发**：
1. 默认 `FNIRS_API_KEY=""`，服务器仅监听回环地址；
2. 以 `uvicorn --uds`（或以 Unix socket 接本地反向代理）部署时，uvicorn 的 `get_remote_addr()` 对 UDS 返回 `None`（uvicorn 0.54 `protocols/utils.py:13-22`），`request.client` 为 `None`，`is_loopback_host(None)` 返回 `True`；
3. 浏览器恶意页面用 DNS rebinding（`evil.com` → 127.0.0.1）访问本机端口：TCP peer 仍是 127.0.0.1，`Host` 为 `evil.com:8000`，服务端没有 `TrustedHostMiddleware` 或任何 Host/Origin 校验。

**实际后果**：LocalOnly 中间件不是认证而是 peer-IP 判断。上述任一条件下，远程（经 socket/代理）或网页中的攻击者可无认证调用全部 API：创建项目、改 flow、compile/execute、导入本地包、读取结果与 SSE 进度。带 `client=None` 的 ASGI 探针访问 `/api/projects` 返回 200；换成 `("203.0.113.10", 1234)` 才返回 403。

**最小修复**：以 `Host`（必要时加 `Origin`/`Sec-Fetch-Site`）而不是 peer IP 判定来源：配置 `TrustedHostMiddleware(allowed_hosts=["127.0.0.1","localhost","[::1]", ...])`；`request.client is None` 一律按“远程”处理；Host 非回环时强制 `FNIRS_API_KEY`。

```python
host = request.client.host if request.client else None   # middleware.py:123
if not is_loopback_host(host):                          # 124
...
if not host:                                            # 30
    return True                                         # 31
```

---

## 2. 【高危·数据完整性】API 启动会无条件删除其他进程正在使用的 staging 目录

**位置**：`fnirs_flow/api/app.py:59-62`（触发点）；根因：`fnirs_flow/application/project_use_cases.py:281-300`、`fnirs_flow/infrastructure/transaction.py:33-51`

**触发**：CLI（`compile/run/import...`）或另一个 API 进程正在 `ProjectTransaction` 中（`.staging/<project>-<tx>` 存在、项目跨进程锁已被持有），此时启动本 API —— lifespan 的 `get_store()` 构造 `ProjectStore` → `_recover_staging()` → `recover_staging_directories()` 对 `.staging/*` 逐个 `shutil.rmtree`，不读取 `.locks`。反向同样成立：任何 CLI 命令构造 `ProjectStore` 也会清掉运行中 API 的 staging。

**实际后果**：活动事务在 commit 时得到 `ProjectTransactionError("No staging directory to commit")`，耗时很长的编译/执行成果全部丢失；由于事务回滚，canonical bundle 通常保留旧版本，但用户会收到莫名错误。若删除发生在 zip 已写完、`os.replace` 已换 bundle 而 `shutil.move(staging→workspace)` 尚未完成之间，可能留下 bundle 比 workspace 新的不一致状态（**疑似**，窗口窄）。这与代码里专门实现的跨进程锁设计直接冲突。

**证据**：探针中先在线程里开启 `ProjectTransaction` 并写入 staging，再构造第二个 `ProjectStore(base)`，日志出现 `Recovered 1 stale staging directory(ies)`，随后首个事务提交失败。

**最小修复**：staging 目录写 owner PID + heartbeat（或项目 ID）；清理时先尝试获取该项目跨进程锁，或跳过“锁被持有 + mtime 未过期”的目录；只清理超过 stale 阈值且锁空闲的目录。

```python
for entry in sorted(staging_root.iterdir()):   # transaction.py:43
    ...
    shutil.rmtree(entry, ignore_errors=True)   # 47
```

---

## 3. 【高危·正确性】cancel 与 commit 竞态：已经提交的成果被报告为 cancelled / result=None

**位置**：`fnirs_flow/api/jobs.py:192-193`、`208-216`、`240-256`

**触发**：`runner` 返回后 `tx.commit()` 正在压缩整包（大项目可达数秒）时，客户端调用 `POST /api/projects/{id}/attempts/{attempt}/cancel`。`cancel()` 中 `future.cancel()` 返回 False（任务已开始），于是只置 `cancel_event` 和 `cancelling`；`_run` 在 192 行已经提交成功，到 210 行仍检查 `cancel_event`，走 `_mark_cancelled`。

**实际后果**：job 终态是 `cancelled`、`result=None`，但 workspace/bundle 已包含本次执行的输出（探针确认 `committed.txt` 存在）。客户端按“已取消”重试会重复执行并覆盖输出；`GET /attempts` 与磁盘实际状态矛盾。

**最小修复**：提交阶段不可逆——在 `tx.commit()` 之前做最后一次 cancel 判定；一旦进入 commit，终态只允许 `completed`（可保留 `cancel_requested=True` 并附说明）；或引入 `committing` 状态，此时 cancel 返回 409。

```python
tx.commit()                              # jobs.py:192
...
if cancel_event.is_set():                # 210
    self._mark_cancelled(job)            # 211
    return
```

**证据**：探针中 cancel 返回 `cancelling`，最终 `status=cancelled/result is None`，同时输出文件已在 workspace。

---

## 4. 【高危·可用性/部署】设置 `FNIRS_API_KEY` 后内置 WebUI 完全打不开

**位置**：`fnirs_flow/api/middleware.py:144-148`（配合 `PUBLIC_PATHS`，第 19 行）、`fnirs_flow/api/static.py:33-44`

**触发**：按 CLI 的设计以 `--host 0.0.0.0` + `FNIRS_API_KEY` 启动（`cli.py:994-997` 强制非回环绑定必须设 key），浏览器打开 `http://host:8000/`。

**实际后果**：`PUBLIC_PATHS` 只有 `/api/health`、`/docs`、`/openapi.json`、`/redoc`，因此 `/`、`/index.html`、`/assets/*.js` 全部 401；浏览器加载静态资源时无法附 `x-api-key`，`webui` 的 axios 也从不发送该头（`webui/src/api/client.ts:9-13`），所以即使静态页放行，前端 API 调用仍全部 401。`/docs` 虽可打开，但 `app.openapi()` 的 `securitySchemes` 为 `None`，Swagger “Try it out” 也无法认证。也就是说，README/CLI 宣称的“远程 WebUI”模式实际不可用。

**附带缺陷**：第 146 行把 header 的 `str` 直接传给 `hmac.compare_digest`；`x-api-key: é`（latin-1 解码后非 ASCII）会抛 `TypeError: comparing strings with non-ASCII characters is not supported`，未认证请求得到 500 而非 401（已实测）。

**最小修复**：只对 `/api` 前缀（减去 PUBLIC_PATHS）做 key 校验，静态与 SPA 放行；在 OpenAPI 注册 `APIKeyHeader` security scheme 并给路由加 dependency；如必须浏览器会话，提供 cookie/session 或服务端注入 bootstrap token；比较前统一 `.encode("latin-1")` 并捕获类型错误。

```python
if not api_key or request.url.path in PUBLIC_PATHS:              # 144
    return await call_next(request)
if not hmac.compare_digest(request.headers.get("x-api-key", ""), api_key):  # 146
```

**证据**：key=secret 时 `/` 401、`/assets/app.js` 401、`/docs` 200、`/openapi.json` 200、带 key 的 `/api/projects` 200。

---

## 5. 【中高·生命周期】JobManager 从不 shutdown：Ctrl+C 挂住、排队任务在关闭后仍执行

**位置**：`fnirs_flow/api/app.py:68-69`（shutdown 为空）、`fnirs_flow/api/jobs.py:258-259`

**触发**：任务运行/排队时正常停止 uvicorn，或 TestClient 退出。`_job_manager` 是模块全局，只在首个使用 `bind_router_context` 的请求里懒创建，lifespan 既不创建也不关闭它。

**实际后果**：`executor.shutdown(wait=False, cancel_futures=False)` 不取消排队任务，也不通知运行中任务；`ThreadPoolExecutor` 工作线程非 daemon，解释器 atexit 会 join，因此 Ctrl+C 后进程会一直等到所有分析任务结束（探针：3 秒任务使退出额外耗时 3 秒；真实 fNIRS 任务可能数分钟）。排队任务在 shutdown 之后仍全部执行（探针：3 个 queued 全部 completed）。进程退出后没有把 running 标成中断，下次启动 recovery 会重跑。

**最小修复**：lifespan 的 `finally` 中关闭已创建的 manager：先对所有非终态 job `set()` cancel event 并持久化 `cancelled`（或新增 `interrupted`），再 `executor.shutdown(wait=False, cancel_futures=True)`；`_load_persisted` 对 `interrupted` 状态不要自动重跑，需人工确认。

```python
yield
# Shutdown (nothing to do)                        # app.py:68-69
...
self._executor.shutdown(wait=wait, cancel_futures=False)  # jobs.py:259
```

---

## 6. 【中·正确性/资源】状态持久化失败会让 job 变“幽灵”或重复执行；持久化还在事件循环里做整包压缩

**位置**：`fnirs_flow/api/jobs.py:151-156`、`169-171`、`208-216`、`94-109`

**触发**：磁盘满、权限错误、临时目录异常，或 `store.commit_project()` 抛 `ProjectBundleError`（例如 workspace 出现绝对路径/符号链接）。

**实际后果**：
1. `create()` 在 `_persist(job)` 之前就把 job 放进 `_jobs`，且 `_submit` 在其后；`_persist` 抛错时接口 500，但 job 在进程生命周期内永久留在内存里状态 `queued`、没有 Future、永远不会执行（已实测复现），`GET /attempts` 会一直显示它，进程重启后消失。
2. `_run` 的 171、216 行 `_persist` 都在 `try` 之外；失败会让 worker 线程带异常退出，job 在内存/磁盘上卡在 `running`，重启后 recovery 会把已提交完成的 attempt 当成未完成重跑，产生重复输出。
3. `_persist` 在持有 `self._lock` 时调用 `store.commit_project()`，对整个项目做 zip（105-109）；`create()` 由 async 路由直接调用（`routers/execution.py:89`），会同步阻塞事件循环并等待 store 全局锁，期间 SSE/health/其他请求全部卡住。
4. 该 recovery 在 manager 构造时执行（`bind_router_context` 每个项目路由都会触发 `job_manager_provider()`）；若 recovery 中的 `_persist` 失败，manager 构造失败，所有项目路由 500，而 `/api/health` 仍 200。

**最小修复**：先成功持久化再入表并 submit（失败则回滚并不返回 job）；所有 `_persist` 调用包 try 并降级为 `failed/error`；bundle commit 移出管理器锁，最好后台执行；只对终态提交 bundle，且把持久化/提交放到 `run_in_threadpool` 或队列。

```python
with self._lock:
    self._jobs[key] = job
    self._cancel_events[key] = threading.Event()
    self._persist(job)        # 154 抛错 → job 幽灵
    self._submit(key)
```

---

## 7. 【中·安全/纵深防御】SVG 黑名单净化器可绕过，API 会返回带事件处理器的标记

**位置**：`fnirs_flow/api/svg_sanitizer.py:28-39`（属性正则要求 `\s+` 前缀）、`69-74`（只做替换）

**触发**：结果目录 `outputs/derivatives/group/*.svg` 中存在 HTML5 tokenizer 合法但黑名单正则不匹配的写法，例如 `<a/onmouseover="alert(1)">`（`/` 紧贴属性名仍会被解析为属性）、未闭合的 `<script>…</svg>`。`GET /api/projects/{id}/results/group` 会原样返回。

**实际后果**：`sanitize_svg()` 文档承诺 “inert inline SVG”，但对上述输入原样返回（已实测三例）。内置 WebUI 会在客户端再用 DOMPurify 净化（`webui/src/utils/sanitizeSvg.ts:78-82`），所以自带 UI 不易被利用；但任何信任该字段并直接 `innerHTML` 的 API 消费者会遭 XSS，而结果图通常来自导入包或项目输出，属于不可信内容。

**最小修复**：不要用黑名单正则；用 XML/HTML 解析器（defusedxml/允许列表）重建只含 `svg/g/path/...` 与 `d/fill/stroke/...` 的树，解析失败返回空串；至少补上 `<tag/attr>`、无空白属性、未闭合标签的测试。

```python
_EVENT_HANDLER_ATTR_RE = re.compile(r"\s+on[a-zA-Z]+\s*=...")   # 28：要求空白
...
sanitized = _EVENT_HANDLER_ATTR_RE.sub("", sanitized)          # 71
```

**证据**：`sanitize_svg('<svg><a/onmouseover="alert(1)">x</a></svg>')` 原样返回；`'<svg><image/onerror="alert(1)" href="#x"/></svg>'` 原样返回；`'<svg><script>alert(1)</svg>'` 原样返回。

---

## 8. 【中·资源】job/Future 状态无界增长，无保留与分页

**位置**：`fnirs_flow/api/jobs.py:85-88`、`158-159`、`233-238`

**触发**：长期运行、反复执行（每次 execute 都新增 attempt 和 `job.json`）。

**实际后果**：`_jobs`、`_cancel_events`、`_futures` 每个 attempt 一条且从不清理；`_futures[key]` 永久保留已完成的 Future；`_jobs` 保留完整 `ExecuteResult`（所有 artifact）。`GET /attempts` 深拷贝该项目全部历史并逐 artifact 做 `is_file()` 同步调用，响应随历史线性增大；`_load_persisted()` 在 manager 首次构造时（任意项目路由触发）扫描所有项目 attempts 并逐个读 `job.json`，首个请求变慢；`outputs/attempts/*/job.json` 永久累积，无 retention。

**最小修复**：Future 加 done callback 并从 `_futures` 移除；对终态 job 设保留上限（如每项目最近 N 条）；`GET /attempts` 加 `limit/cursor`；attempts/job.json 纳入 retention；`list()` 避免全量深拷贝。

```python
self._jobs: dict[tuple[str, str], ExecutionJobRead] = {}       # 85
...
self._futures[key] = self._executor.submit(self._run, key)     # 159
```

---

## 9. 【中·契约】两套互不兼容的错误包络；OpenAPI 未声明任何错误模型

**位置**：`fnirs_flow/api/error_responses.py:19-25`、`50-63`（handler 返回顶层 `code/message`）、`28-47`（`api_error` 经 FastAPI 包成 `{"detail": {...}}`）、`108-114`

**触发**：项目 revision 冲突（走注册的 handler）返回 `{"code":"PROJECT_REVISION_CONFLICT",...}`；同一保存链路的 flow version 冲突也是顶层；而 execute/compile/export 等走 `api_error()`，返回 `{"detail":{"code":...}}`。

**实际后果**：客户端需两套解析逻辑；测试已经分裂（`tests/test_flow_versions.py:29` 断言顶层 `code`，`tests/test_api.py:644` 断言 `detail.code`）。OpenAPI 的 responses 未声明 409/408/500 及包络，生成的 client 无法处理；handler 里 `stage` 固定为 `"save"`（lock/busy/transaction 也发生在 compile/execute），`ProjectLockTimeoutError` 映射到 408（语义是“等请求超时”，不是锁超时）且 500 的 transaction 错误标成 `recoverable: True`，都可能误导重试。

**最小修复**：统一包络（推荐 handler 也返回 `{"detail": {...}}`，或全部改成显式 `response_model`）；`stage` 由抛出点传入；为 409/408/500 定义共享错误模型并在 routes 的 `responses` 中声明。

```python
return JSONResponse(status_code=409, content={"code": ..., "message": ...})  # handler:21
...
return HTTPException(status_code=..., detail={...})                        # api_error:38-47
```

**证据**：同一 app 上 handler 响应顶层 keys 为 `code,current_revision,...,suggested_action`，`api_error` 经 FastAPI 后顶层只有 `detail`。

---

## 10. 【中低·契约】SPA catch-all 把未知 `/api/*` 返回 200 HTML，并污染 OpenAPI

**位置**：`fnirs_flow/api/static.py:33-44`（`app.py:186` 最后注册）

**触发**：`GET /api/does-not-exist`、拼错的 API 路径，或客户端请求被删除的端点。

**实际后果**：返回 `200 text/html` 的 `index.html`，把 404 失败伪装成成功；axios 等 JSON 客户端解析失败；OpenAPI 里真的出现 `GET /{full_path}`（声明 200 JSON、422），与实际的 HTML/403/503 完全不同，生成客户端会多出一个吞掉所有未知路径的操作。已实测 `/api/does-not-exist` → 200 `text/html`；`app.openapi()["paths"]` 含 `/{full_path}`。

**最小修复**：`@router.get(..., include_in_schema=False)`；catch-all 内对 `full_path == "api"` 或 `full_path.startswith("api/")` 返回 404 JSON；只有非 API、无扩展名的 GET 才回落到 `index.html`。

```python
@router.get("/{full_path:path}")            # 33，未加 include_in_schema=False
...
index = dist_dir.joinpath("index.html")
if index.is_file():
    return Response(content=index.read_bytes(), media_type="text/html")   # 42-44
```

---

## 附：探针脚本

均在 `.tmp/audit/`：`asgi_harness.py`、`asgi_harness2.py`、`nonascii_probe.py`、`staging_probe.py`、`cancel_race_probe.py`、`ghost_probe.py`、`exit_probe.py`、`job_probe.py`。所有临时 store 位于 `.tmp/audit/`，`HOME` 指向 `.tmp/home`。
