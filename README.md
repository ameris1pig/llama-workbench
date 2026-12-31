# llama-workbench

Windows 上的本地大模型控制台：网页里选模型、GPU、上下文，启停 llama.cpp / DSpine / Strata / Magnitude，走 OpenAI 兼容接口。

本仓库是**控制台源码**，不含引擎二进制、不含模型权重。当前版本 **v0.9.7**。

详细迁移步骤（解压包、局域网入口、测速）见 [`info.md`](info.md)。

## 第一次安装需要什么

| 项 | 说明 |
| --- | --- |
| 系统 | Windows 10/11 x64 |
| Python | **3.9+**，从 [python.org](https://www.python.org/downloads/) 安装，勾选 Add to PATH。不要用微软商店那个假 `python.exe`（WindowsApps 桩）。控制台本身是标准库，**不用 pip 装依赖**。 |
| 显卡驱动 | 用 CUDA 引擎时要有能跑 CUDA 12.x 的 NVIDIA 驱动。本仓库不带驱动。 |
| VC++ 运行库 | llama.cpp / DSpine 常见缺： [VC++ 2015–2022 x64](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) |
| 磁盘 | 控制台很小。引擎各几百 MB～1.5 GB；模型按量化另算，建议模型库单独一个可写目录。 |
| 网络 | 第一次装引擎、下模型需要能访问对应发布源（GitHub / Hugging Face 等）。 |

可选：仓库旁放一份便携 `python\python.exe`，启动脚本会优先用它。

## 怎么跑起来

```text
git clone https://github.com/ameris1pig/llama-workbench.git
```

或从 [Releases](https://github.com/ameris1pig/llama-workbench/releases) 下 `Workbench-Console-*.zip`，解压到**本地可写目录**（不要在压缩包里直接双击）。

1. 双击根目录 `启动控制台.bat`。
2. 脚本会找真实 Python，起 `workbench\server.py`，端口 **8090**，等 `/api/health` 后打开 `http://127.0.0.1:8090/`。
3. 第一次应出现设口令页（约 12–128 字符，不含空格）。口令哈希在当前用户 `LocalAppData\LlamaWorkbench`，按安装路径隔离，**不要从旧电脑拷过来**。
4. 关于页指定**模型库目录**。查找顺序：环境变量 `WB_MODELS` → 已保存路径 → 工作台旁 `MODELS` → 工作台内 `MODELS`。点确认才下载，已有文件不覆盖。
5. 关于页四张引擎卡：llama.cpp / DSpine 用本机已放好的运行时，或在页面里安装；Strata、Magnitude 一般在关于页一键安装（要联网）。
6. 先用一个小模型试启动，再谈测速和局域网。

已装过控制台、只升级代码：

- **第一次**（还没有「更新到 v x.x.x」按钮）：用 [Workbench-Console-0.9.2.zip](https://github.com/ameris1pig/llama-workbench/releases/tag/v0.9.2) 覆盖同名文件，**不要覆盖** `workbench/config.json`，不要动引擎目录和模型库。重启 8090。
- **之后**：首页/关于页出现新版本时点「更新到 v x.x.x」，从本仓库拉控制台并重启 8090，不用再下 zip。模型进程不动。

未知 GGUF 会扫进列表：读文件头填上下文上限，同目录有 `mmproj` 则打开视觉。引擎默认只有 llama.cpp，不会自动猜 Strata / Magnitude / DSpine。

## 环境变量（可选）

| 变量 | 作用 |
| --- | --- |
| `WB_MODELS` | 模型库目录，优先于配置文件 |
| `WB_BIND` | 默认绑 `0.0.0.0` 给局域网；只本机用可设 `127.0.0.1` |
| `WB_TOKEN` | 若已设置，可能跳过首次设口令页（排查「没有设置页」时先看这个） |

默认端口 8090。改口令后热重载，一般不用重启；`/api/restart` 或关掉后端窗口后，浏览器会话要重新登录。

## 第一次会踩的坑

**找不到 Python / 一闪而过**  
商店版 `python.exe` 不能跑后端。装 python.org 的 3.9+，或把便携解释器放到仓库旁 `python\`。脚本实际要求 3.9+（报错文案若仍写 3.8 以检测为准）。

**8090 打不开、30 秒超时**  
已有旧进程占 8090：任务管理器结束 `python` 里的 `server.py`，或看 `logs\workbench\backend.log`。脚本发现端口已在听会只开浏览器、不再起一份。

**引擎能装、模型起不来**  
- llama.cpp：驱动、CUDA 12.4 的 DLL、VC++ x64。  
- DSpine：共用 llama.cpp 目录里的 CUDA DLL；现成运行时多按 RTX 30 系列编，别的卡要自己试。  
- Strata：Qwen4 Ultra 不能拿普通 GGUF 凑合，需要模型库里完整 pack / 视觉 / 专家文件。  
- Magnitude：首次加载可能很久（规划/编译）；扫描目录要指到当前模型库。工作台就绪超时偏短时，引擎自己其实还在起来。

**登录页出不来 / 一直 401**  
别拷旧机的 `config.json`、日志、私钥、AppData。口令在 LocalAppData，不在 git 里。服务重启后要重新登录。局域网请用 `生成局域网入口.cmd` 做出的入口或 HTTPS，**裸 HTTP 登录会被拒**。

**页面能登、推理客户端连不上**  
管理端口令不保护各模型自己的推理接口。Base URL 以**这台安装机**控制台页面上显示的为准（接入方式 / 关于 / 运行实例上的「复制局域网 API」），不要套别人机器的 IP、端口或路径。只在可信内网放行，不要把工作台丢公网。

**更新引擎失败 / 0 字节**  
Strata 不要指望坏掉的「只传本地空清单」路径；用页面检查更新或官方 feed。llama.cpp 更新若缺 `cudart` 应直接报错，不要当成功。

**测速乱跳、结果对不上**  
测速中不要切引擎、启停模型、改模型目录。聊天速度和 Embedding（tokens/请求耗时）不是同一量纲。上下文档是启动上限，测速不会把窗口填满。

**Windows 拦 `局域网工作台.exe`**  
未签名正常。只把生成成功的 exe 拷到可信客户端，不要分发 `.key`。主机换 IP 或证书更新后要重新生成入口。

## 目录里什么该动、什么不该提交

| 有 | 没有（也不该进 git） |
| --- | --- |
| `启动控制台.bat`、`workbench\server.py`、`index.html` | 模型权重、`.gguf` |
| 引擎安装/清理的控制台逻辑 | `llama-b*`、`dspine-runtime`、`Strata` 等引擎目录 |
| `models_extra.json` 启动配置（无密钥） | `workbench/config.json` 口令与本机路径 |
| | `logs\`、证书私钥、浏览器数据 |

关掉控制台：关最小化窗口 `llama-workbench-backend`，或结束对应 Python 进程。不要用任务管理器乱杀正在加载的推理进程，除非你知道那是哪张卡上的哪个实例。

## 局域网

工作台和模型 API 的地址都由**安装控制台的那台电脑**当场探测（本机网卡 IPv4 + 该实例实际端口 + 该引擎的路径）。换电脑、换网段、DHCP 变了，页面上的地址会变。文档和示例里不要写死某一台的 `http://某网段:某端口/v1`。

用法：在主机打开控制台 → 启动模型 → 在「接入方式」或实例旁点「复制局域网 API」。本机客户端用 `127.0.0.1` 和本机端口；其他设备只用刚复制的那串。llama.cpp / DSpine 一般是 `/v1`，Magnitude 是 `/inference/v1` 且局域网可能要 Bearer。工作台页面本身走 HTTPS（关于页里的局域网地址），裸 HTTP 登录会被拒。

给老人用：主机跑起来后双击 `生成局域网入口.cmd`，只把生成成功的 `局域网工作台.exe` 拷到可信 Windows 客户端（要本机 .NET Framework 4.x + 现代浏览器）。手机打开关于页里那条工作台局域网地址，信任该机证书。主机换 IP 或证书更新后重新生成入口。建议路由器固定主机地址。账号能装引擎、启停、改口令，只给可信的人。

## 许可与范围

个人自用控制台。引擎、模型各跟上游许可证。公开日志前请去除路径、地址和凭据。Issues 请带：Windows 版本、Python 版本、`logs\workbench\backend.log` 尾部、是否商店版 Python、8090 是否已被占用。

## v0.9.5 在线更新与恢复

首次升到此版建议使用 Release 中的离线升级工具。工具需解压，保留模型配置。旧版本的内置更新器仍按旧逻辑运行。

登录后在关于页点「检查更新」，再点目标版本。下载模型、测速、安装引擎时请先等待任务结束。更新器只接受官方同版本 Console 包，使用 GitHub 附件摘要和固定清单校验。后端重启后可能需要重新登录。

在线更新完成后，关于页可查看结果和恢复上一版。启动验证失败时自动尝试回退。备份位于 workbench/.update-online，启动日志位于 logs/workbench/update-start.log。断电或回退失败请保留备份，不要反复覆盖。

## v0.9.7 开发与测试

源码模式请保留整个 workbench 目录，运行启动脚本后通过浏览器访问控制台。index.html 是模板，样式和脚本在 ui_* 文件中。server.py 负责服务装配和引擎管理，主机探针、模型预设、推理采样、用量统计和路由分别在 host_probe、builtin_models、inference_metrics、usage_store、web_routes。

Windows 下从仓库根目录运行 `python -B -m unittest discover -s workbench -v`。用 `python -B workbench/pack_console.py` 生成升级包；source_bundle.py 将分模块源码合并为兼容 v0.9.5 的独立运行文件。不要手动向 ZIP 添加模块。

## 模型排名和容量

用量页按模型合并各引擎与配置，可切换八项指标和五个时段。排名与「历史推理表现」共用时段，但不受单模型筛选限制。没有有效样本的指标不参与排名。首页容量按模型库最近一次扫描结果计算，共用文件只计一次，手动增删文件后点击「刷新模型库」。
