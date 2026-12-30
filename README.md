# AICG3D-Basalt

**Basalt 本地大模型推理引擎的图形启动控制台** —— 清爽、前卫、有科技感。一键启停引擎、实时查看加载进度与显卡/显存/内存/功耗占用、按模型能力选择上下文长度，顶部还提供 **模型库**（官方 / 社区模型下载）、**API 接入地址**（一键复制给其它智能体）、**Agent 一键配对**（DeepSeek Harness / WorkBuddy）与「打开浏览器」入口，并在同一个**更新中心**里分别更新内核与界面。

- 内核更新：跟随上游 [jesdga95/basalt](https://github.com/jesdga95/basalt) 的作者发布，下载官方 zip 直接替换当前内核；
- 界面更新：跟随本项目的开源仓库 [JGRFW/AICG3D-Basalt](https://github.com/JGRFW/AICG3D-Basalt)，检查并更新启动器自身。
- 发布版为单文件 **`AICG3D-Basalt.exe`**，双击即用，不再弹出 CMD 窗口，也不会自动拉起浏览器或弹窗。

> 源码版仅使用 Python 3.10+ 标准库（可选 `pywebview` 获得无边框原生窗口），界面为原生 HTML/CSS/JS，无需 Node 构建；发布版 exe 已内置 Python 运行时、窗口组件与 PyYAML，无需安装任何依赖。

> ⚠️ 使用前请阅读 [声明与免责（DISCLAIMER.md）](DISCLAIMER.md)：本项目是 Basalt 的第三方启动控制台，与上游作者无隶属关系；模型权重与生成内容由使用者自行负责。

---

## 功能一览

| 模块 | 说明 |
| --- | --- |
| **引擎控制** | 启动 / 停止 / 重启 Basalt 服务，自动识别 `starting → loading → running`，**加载进度条实时显示 0% → 100%**（来自内核 `/health` 的 `percent`，未上报时显示不确定动画），实时健康检查，捕获 stdout/stderr 到日志面板 |
| **模型与上下文** | 自动扫描 `models/` 目录中的 `.basalt` 模型（含子目录，自动忽略分卷包 `-02` 之后的卷）；下拉选择模型即可启动；**上下文长度按模型原生上限生成选项**（模型上限 512 只有 512，上限 1M 才有 1M 档位，超限会被拒绝） |
| **多显卡协同** | 自动读取 `basalt doctor --json` 的显卡列表，支持多选显卡、选择 `peer / split / tensor / pool` 协同模式并按显卡填写占比（如 `3,1`）；配置按模型保存，写入内核的 `gpu`、`gpu-mode`、`gpu-share`。仅 1 张显卡时显示单卡提示；`tensor` 仅支持 2 张显卡，主卡需为 Blackwell（sm_120） |
| **工作监视** | GPU 利用率环形仪表、实时功耗（`功耗 / 上限`）、核心温度、显存 VRAM 分段条（引擎 / 其它）、内存 RAM 分段条、GPU 负载与功耗历史曲线、本机其它占用（显存 / 内存 / CPU），并可显示引擎进程树的内存与显存归属 |
| **API 接入条** | 顶栏下方常驻显示 OpenAI 兼容接口地址（如 `http://127.0.0.1:8080/v1`）、API Key（`12345678`，可一键复制）与对外模型 ID，一键复制给其它智能体；引擎运行中可点击「打开浏览器」显式打开 Basalt 网页控制台 |
| **Agent 一键配对** | 点一下即可把当前 API 地址、模型 ID 与上下文长度写入 **DeepSeek Harness**（`~/.dsh/profiles/*/cordis.patch.yml`）与 **WorkBuddy**（`~/.workbuddy/models.json`），自动备份原配置、幂等、不触碰其它 provider 与自定义模型 |
| **模型库（顶栏）** | 内置「官方 Basalt 模型」（Hugging Face 作者 `jesdga`）与「社区非官方模型」两个标签页，展示量化规格、分卷、大小、热度与本地安装/可更新状态；支持搜索、分卷整包下载、进度/取消/断点续下、下载完成自动识别为已安装。默认走国内镜像 `hf-mirror.com`（可在设置中关闭） |
| **更新中心（同一框左右两列）** | **Basalt 内核**更新与**启动器界面**更新位于同一张卡片内、左右并排（窄屏自动堆叠），各自独立检查、独立更新：内核更新下载官方 zip 并直接替换当前内核（保留模型、配置、虚拟环境，自动 `uv sync`，支持回滚）；界面更新用 zip 替换 `ui/`、`app/`、`launcher.py` 等程序文件（保留 `data/`、`kernel/`、`models/`） |
| **系统诊断** | 调用 `basalt.exe doctor --json`，逐项展示 GPU、驱动与 CUDA、cuBLAS、内存、Python 环境、配置文件状态；异常项给出修复入口 |
| **配置向导** | 首次使用可依据所选模型自动生成 `kernel/basalt_config.json`，并把所选上下文长度与稳定的 API 模型 ID（`alias`）写入该模型条目 |
| **无自动弹窗** | 运行期间只使用内置 WebView 无边框窗口，不再自动打开系统浏览器或弹出网页；所有外部浏览器/外链只在用户主动点击时打开 |
| **零残留** | 本地服务只监听 `127.0.0.1` 随机端口，单实例接管，退出即清理；所有用户数据集中在 `data/` |

---

## 系统要求

- **Windows 10 / 11 x64**（Basalt 官方仅提供 `windows-x64` 发行包）
- **WebView2 Runtime**（Win11 自带；Win10 通常随 Edge 已安装）——发布版 exe 的唯一界面运行依赖
- **发布版 exe**：无需安装 Python / Node / PyYAML 等任何依赖（已全部内置）
- **源码版**：Python 3.10+，若需原生窗口则 `pip install pywebview`（Agent 配对写 YAML 需 `pip install pyyaml`），若打包 exe 还需 `pyinstaller pythonnet pillow`
- [`uv`](https://docs.astral.sh/uv/)（用于内核依赖环境）：**单文件 EXE 已内置 `uv.exe`**，源码版/界面包运行时会优先使用软件目录下的 `bin\uv.exe`，无需系统预装；也可自行安装或在设置中填写路径。未找到 `uv` 时启动器仍可运行，但内核更新后需手动同步依赖
- NVIDIA 显卡与驱动（Basalt 推理所需，可先点「诊断」自检；工作监视面板依赖 `nvidia-smi`，缺失时自动降级为仅显示内存/CPU）

---

## 快速开始

### 方式 A：直接运行 EXE（推荐）

1. 把 `dist\AICG3D-Basalt.exe` 放到你的 Basalt 控制台目录（与 `kernel\`、`models\` 同级；目录为空也可以，程序会自动创建 `data\`）。也可以直接双击仓库里的 `dist\AICG3D-Basalt.exe`：当它发现上级目录是带 `models\` 的控制台根目录时，会自动使用上级目录作为数据、内核与模型根目录，不会把模型隔离在 `dist\` 里。
2. 把 `.basalt` 模型放进该目录的 `models\`（也可以在界面顶部「模型库」里直接下载官方/社区模型）。
3. **双击 `AICG3D-Basalt.exe`**：只出现无边框控制台窗口，不再弹出 CMD 黑框，也不会自动打开浏览器。首次没有内核时点「安装内核」，启动器会自动从 `jesdga95/basalt` 下载并部署。
4. 窗口打开后：
   - 「**启动配置**」会自动列出扫描到的模型，在下拉框中选择模型；
   - 「**上下文长度**」下拉框只显示该模型支持的档位，最高档标注「上限」；
   - 「**显卡协同**」可选择参与推理的显卡与协同模式（`peer` 最通用、`split` 按层切分、`tensor` 仅 2 卡、`pool` 每卡各加载一份完整模型），多卡时可填写占比；仅检测到 1 张显卡时默认单卡运行；
   - 点击「**启动引擎**」：进度条从 0% 走到 100%，右侧「工作监视」实时显示 GPU 利用率、功耗、温度、显存与内存占用；
   - 就绪后顶部 API 接入条会显示 `http://127.0.0.1:<端口>/v1` 与模型 ID，可复制给其它智能体；点击「**打开浏览器**」进入 Basalt 网页控制台对话。

### 方式 B：使用完整源码目录（Python 启动）

1. 解压完整目录（含 `launcher.py`、`ui/`、`app/`、`kernel/`）到任意位置，例如 `D:\AICG3D-Basalt\`
2. 把 `.basalt` 模型文件放入 `models/` 目录（**不是** `kernel/models/`；模型体积大，不随仓库分发）
3. 双击 `AICG3D-Basalt.bat`，或在该目录执行 `python launcher.py`（源码方式仍会显示命令行窗口）
4. 后续操作同方式 A。

### 方式 C：从开源仓库克隆（不含内核与模型）

```bat
git clone https://github.com/JGRFW/AICG3D-Basalt.git
cd AICG3D-Basalt
python launcher.py
```

仓库不包含 `kernel/`、`models/` 与 `data/`（见 `.gitignore`）。首次打开后在「更新中心 → Basalt 内核」点击「**安装内核**」，启动器会从 `jesdga95/basalt` 的最新 Release 下载 `basalt-vX.Y.Z-windows-x64.zip`，解压到 `kernel/` 并执行 `uv sync`；随后把模型文件放入 `models/` 并点击刷新按钮即可。

### 命令行参数

| 参数 | 作用 |
| --- | --- |
| （无） | 仅使用内置 pywebview（WebView2）无边框原生窗口，支持拖拽窗口四边与四角缩放；启动失败时弹出系统消息框提示，不会静默回退到浏览器 |
| `--browser` | 显式用系统默认浏览器显示界面（仅调试用） |
| `--port 8765` | 指定本地界面服务端口（默认随机空闲端口） |
| `--restart` | 内部参数：界面更新或点击「重启启动器」后由程序自行调用 |

---

## 界面导览

界面采用「上二下一」栅格：顶部是品牌与快捷导航，其下为常驻 API 接入条；第一行左侧为引擎卡片、右侧为工作监视卡片（等高），第二行为占满整宽的更新中心，其下为三列系统检查，最后为运行日志。

- **顶部**：品牌标识、**模型库**、**Agent 配对**（带已配对数量徽标）、当前界面版本 `启动器 v1.1.9`、内核版本 `内核 v0.12.0`、设置（齿轮）
- **API 接入条**（顶栏下方常驻）：闪电图标 +「API 接入地址」+ OpenAI 兼容地址（`http://127.0.0.1:<端口>/v1`）与「复制地址」；「API Key」+ 固定值 `12345678` 与复制按钮；「模型 ID」+ 模型名（稳定 alias）与复制按钮 + 上下文长度标签；右侧服务状态（服务就绪 / 加载模型中 / 启动中 / 引擎未启动 / 引擎异常）与「打开浏览器」按钮（引擎运行中可用）
- **模型库弹窗**（顶栏「模型库」）：两个标签页「官方 Basalt 模型」与「社区非官方模型」；右上角显示当前使用的是 `hf-mirror.com 镜像` 还是 `huggingface.co`，带搜索框、刷新目录与打开模型目录按钮；每行展示名称、官方/社区徽标、已安装/有更新/已下载 n/N 状态、规格、仓库、文件、协议、下载量、更新时间、大小与热度排名，操作按钮为「页面」与「下载 / 继续下载 / 更新 / 已安装」；下载任务在任务弹窗中展示进度并支持取消，完成后返回模型库并自动识别为已安装
- **Agent 配对菜单**（顶栏「Agent 配对」）：显示 DeepSeek Harness 与 WorkBuddy 的安装/配对状态、当前指向的地址与模型 ID，各自有「一键配对 / 重新配对」按钮；配对时会一并写入 API Key `123456`，菜单底部说明会先自动备份原配置、不改动其它设置、配对后重启对应客户端生效
- **01 ENGINE · 引擎状态**
  - 六边形能量核心随引擎状态变化（已停止 / 启动中 / 加载中 / 运行中 / 异常）
  - **运行时速度**：标题行右侧并排两张加宽小指标卡显示「解码速度」与「预填充速度」（单位 `tok/s`，数值为四舍五入后的实际整数，如 `43`、`3072`，不使用 `k` 缩写与小数点；带左侧发光竖条，实时值高亮）；生成/读取阶段取内核实时速率，空闲时取最近一次请求的解码速度与预填充速度（未命中缓存 token ÷ 预填充耗时），无请求时显示 `—`
  - **加载进度条**：待机 0% → 启动中（不确定动画）→ 加载中显示实时百分比与已用时 → 运行中 100%（完成态）；加载过程中模型与上下文选择被锁定，停止按钮旁显示进度提示
  - **启动配置框**：模型下拉（显示模型名与体积）+ 上下文长度下拉（选项按模型上限生成，最高档标注「上限」）+ 显卡协同区（显卡多选、协同模式、可选占比输入），右上角为模型数量、重新扫描与打开模型目录
  - 提示行随状态变化：未启动时「启动引擎时将加载 … · 上下文 …」；运行中「当前运行：… · 上下文 …」；若所选配置与正在运行的配置不同，提示点击「重启」切换
  - 操作按钮：未运行时为「启动引擎 / 诊断」；运行中为「停止引擎 / 重启」，浏览器控制台入口统一保留在顶部的 API 接入条中，避免重复按钮
- **02 MONITOR · 工作监视**（每 2 秒刷新）
  - GPU 利用率环形仪表（≥90% 变热色）
  - 2×2 信息块：功耗（含上限）、核心温度、CPU·本机（整机处理器负载）、引擎内存（引擎所有子进程工作集之和 + 进程名）
  - 显存 VRAM 分段条：已用 / 总量 / 百分比，并分「引擎 / 其它」两段；内存 RAM 同理（引擎 / 其它）
  - **上下文占用 / 读取占比**：读取内核 `/slots` 与 `/metrics`，显示当前槽位上下文 `已用 / 上限`（百分比，≥85% 预警、≥95% 危险）；读取占比显示上次请求未命中缓存的实际读取比例与缓存命中率，提示词 prefill 阶段显示实时读取进度
  - GPU 负载曲线与功耗曲线（最近 48 个采样点）
  - 底部「本机其它占用」：显存、内存、CPU 芯片，其它显存进程可在悬停提示中查看
- **03 UPDATES · 更新中心**（同一张卡片、左右两列并排，窄屏自动堆叠）
  - **Basalt 内核**（`jesdga95/basalt`）：当前版本 → 最新版本、更新说明、立即更新 / 安装内核、检查更新、发布说明、回滚
  - **启动器界面**（`JGRFW/AICG3D-Basalt`）：当前版本 → 最新版本、更新说明、立即更新界面、检查更新、发布说明 / 查看提交
  - 卡片右上角为「上次检查」时间与「全部检查」
- **04 SYSTEM · 运行环境**：显卡、驱动 / CUDA、cuBLAS、内存、Python 环境、配置文件六项，三列排布
- **05 LOGS · 运行日志**：引擎与启动器实时日志流，支持自动滚动 / 复制 / 清空
- **设置抽屉**：界面仓库、内核仓库、GitHub 加速前缀、GitHub Token、自动检查更新、内核目录、模型目录、配置文件路径、`uv.exe` 路径、**模型库镜像开关（`hf_mirror`）**；底部为常用外链快捷入口

> 启动时若开启「自动检查更新」，会静默检查两个通道并在有更新时点亮徽标。

---

## API 地址、打开浏览器与 Agent 一键配对

### API 接入地址与模型 ID

- 地址取自当前 Basalt 配置/运行实例的 `server.port`，格式为 `http://127.0.0.1:<端口>/v1`（OpenAI 兼容），例如 `http://127.0.0.1:8080/v1`；上下方显示 `http://127.0.0.1:<端口>/` 为网页控制台。
- API Key 固定显示为 `12345678`（本机内核默认不校验 Key，任意非空值均可通过；界面提供一键复制，方便填入其它智能体客户端）。
- 写配置时启动器会给所选模型条目补上稳定的 API 模型 ID（`alias = 文件名去掉 .basalt 后的规范化名称`，如 `Qwen4-35B-A3B-Uncensored-NVFP4`，冲突时加 `-2`），因此无论引擎是否已启动，界面都能给出一致的模型 ID。
- 引擎运行中，启动器会优先探测 `GET /v1/models` 获取内核实际对外提供的模型 ID 与上下文长度；未启动时按「配置 alias → 由配置模型名派生 → 当前所选模型」依次回退。
- 复制按钮使用系统剪贴板 API；在 WebView 内不可用时自动降级为兼容复制方式。

### 「打开浏览器」按钮

- 仅在用户主动点击「打开浏览器」时，才会调用系统默认浏览器打开 Basalt 网页控制台。
- 引擎未启动时按钮禁用并提示；启动中会提示稍候；运行中点击后在浏览器中直接进入对话界面。
- 程序启动、刷新与监控过程**不会**自动打开任何浏览器窗口或网页。

### Agent 一键配对

| Agent | 写入文件 | 写入内容 | 说明 |
| --- | --- | --- | --- |
| **DeepSeek Harness** | `~/.dsh/profiles/{desktop,web}/cordis.patch.yml` | `llm-pi-ai` 节点中 basalt provider 的 `baseURL`、`models[0]`（`id` / `name` / `contextWindow` / 保留原有 `maxOutputTokens`、`input`、`reasoningEfforts`）与 `agent-default-model` 的 `provider` / `model`；同时在 `~/.dsh/.env` 写入 `BASALT_API_KEY=123456`，若 `~/.dsh/.credentials.yaml` 的 `refs` 中已有 `BASALT_API_KEY` 也同步更新为 `123456` | 保留文件顶部注释、其它 provider（如 `strata`）与其它插件节点；写入真实可用的 API Key，配对后 Agent 可直接调用 |
| **WorkBuddy** | `~/.workbuddy/models.json` | 标记 `_basaltConsoleManaged: true` 的自定义模型条目：`id`、`name`、`url`、`apiKey: "123456"`、`maxInputTokens`（取 `min(上下文, 524000)`）、`maxOutputTokens`、推理档位等 | 合并并替换旧的托管条目，保留非托管自定义模型；WorkBuddy 重写文件丢掉托管标记时，仍按本机地址 + 模型 ID/API 地址识别已配对并避免重复写入 |

- 每次写入前在同目录生成 `*.bak-YYYYMMDD-HHMMSS-mmm` 备份；重复配对结果一致（幂等）。
- 可通过环境变量 `DSH_HOME`、`WORKBUDDY_HOME` 重定向配置目录（便于测试或多用户隔离）。
- 配对完成后请重启对应客户端使配置生效。

---

## 模型库（官方 / 社区）

- 数据源：Hugging Face API（默认镜像 `https://hf-mirror.com`，可在设置关闭 `hf_mirror` 改用 `https://huggingface.co`）。
- **官方 Basalt 模型**：作者 `jesdga` 名下的仓库中包含 `.basalt` 文件的模型；**社区非官方模型**：Hugging Face 搜索 `basalt` 且包含 `.basalt` 文件的第三方仓库（排除官方作者，按下载量降序最多 60 条并标注社区热度排名）。
- 分卷文件（`NAME-01.basalt`、`NAME-02.basalt` …）自动合并为一条模型记录并累加大小。
- 本地状态：读取 `models_dir` 下的实际文件名与大小，显示「已安装 / 有更新 / 已下载 n/N / 未安装」；下载时已存在且大小一致的分卷自动跳过（断点续下）。
- 下载：直接写入 `models/` 目录（保持仓库内相对路径），流式进度 + 速度 + 任务弹窗，可取消；取消会清理 `.part` 临时文件且不影响已下载好的分卷。
- 目录缓存：内存 + `data/model_catalog.json` 缓存 10 分钟，界面刷新按钮可强制联网刷新；网络失败时回退到旧缓存并提示。
- 下载完成后返回模型库（显示已安装），回到首页在「启动配置」中选择该模型并启动引擎即可。

---

## 模型与上下文长度

### 模型扫描

- 扫描目录由设置项 `models_dir` 决定，默认 `models/`（相对启动器根目录）。
- 递归扫描所有 `*.basalt`；对 v2/v3 格式读取 64 KiB 头部中的 `part` 字段，分卷包的后续卷（`-02.basalt` 等）不作为独立模型显示。
- 模型列表按修改时间/大小变化自动刷新，也可点击配置框右上角的刷新按钮手动重扫。

### 上下文上限从哪里来

启动器不猜测模型能力，而是直接读取 `.basalt` 文件 `meta` 段（JSON）里的原生上下文长度：

1. 解析 64 KiB 头部得到 `meta` section 的位置（分卷包会定位到实际承载 `meta` 的那一卷）；
2. 只流式读取该段（不解析整个 JSON），用正则匹配 `…context_length` / `…max_position_embeddings` 字段，取合法范围内的最大值作为模型上限（例如本机两个 Qwen 模型均为 `1048576`，小型模型可能只有 `512` 或 `32768`）；
3. 结果按 `(mtime, size)` 缓存，重复扫描不再读盘。

### 选项与约束

- 档位：`512 / 1K / 2K / 4K / 8K / 16K / 32K / 64K / 128K / 256K / 512K / 1M / 2M / 4M`，只保留 **≤ 模型上限** 的档位；若模型上限本身不是 2 的幂，则额外追加该上限值。上限为 512 的模型只会出现 `512` 一个选项；上限为 1M 的模型才会出现 `1M`。
- 默认值：`min(8192, 模型上限)`；用户的选择保存在 `data/model_state.json` 的 `contexts` 中。
- 启动引擎时，所选上下文以 `max-context` 写入 `kernel/basalt_config.json` 对应模型条目（并移除旧的 `context` 键）；接口层同样校验 `≤ 模型上限`，超限返回 `BAD_CONTEXT`。
- 若模型上限未知（`meta` 中无相关字段），下拉框显示「模型默认（上限未知）」，不写入 `max-context`，交由内核按默认处理。

---

## 工作监视（遥测）

`app/telemetry.py` 为纯标准库实现，`/api/telemetry` 每 2 秒采样一次并在界面展示：

| 数据 | 来源 |
| --- | --- |
| GPU 利用率、显存利用率、显存已用 / 总量、功耗、功耗上限、温度 | `nvidia-smi --query-gpu=… --format=csv,noheader,nounits`（2.5 秒超时；缺失时进入 60 秒冷却后自动重试，不阻塞界面） |
| 各进程显存占用 | `nvidia-smi --query-compute-apps=pid,process_name,used_memory`（过滤占用为 0 的条目） |
| 引擎进程树内存 | `CreateToolhelp32Snapshot` 枚举子孙进程 + `GetProcessMemoryInfo` 求工作集之和，按 PID 归属引擎显存 |
| 系统内存 / 提交 | `GlobalMemoryStatusEx` |
| 整机 CPU 占用 | `GetSystemTimes` 两次采样差值 |
| 引擎状态 | 引擎进程及其子进程；未运行时不归属任何显存/内存 |

- 非 Windows 或缺少 `nvidia-smi` 时各字段优雅降级，界面显示「未检测到可用的 NVIDIA GPU，仅显示内存占用」。
- 采样结果带 1 秒缓存；引擎 PID 变化时立即重新采样。
- `本机其它占用` = 系统已用 − 引擎占用（显存同时参考 `nvidia-smi` 进程表）。

---

## 双更新机制（同一更新中心）

两个通道互相独立：内核出错不影响界面，界面更新不会动内核、模型和用户数据。

### 1. 内核更新（跟随上游作者 jesdga95/basalt）

1. 调用 GitHub API `repos/{kernel_repo}/releases/latest`（失败时限流/异常回退到 `releases/latest` 重定向解析）；
2. 按当前平台选取 `basalt-<tag>-windows-x64.zip`，并从 `release.json` 读取对应 `sha256`；
3. 点击 **立即更新内核**：确认弹窗（停止引擎 → 下载 → SHA-256 校验 → 解压 → 替换）→ 后台任务以 SSE 推送进度；
4. 替换流程（`app/kernel.py`）：
   - 解压到 `data/staging/`（含 zip-slip 路径穿越防护）；
   - 将旧 `kernel/` 整体移动到 `data/backups/kernel-<旧版本>`；
   - 把新内核移入 `kernel/`，再将备份里的**非发行版本内容**（`.venv/`、`basalt_config.json` 等）移回新内核；
   - 任何一步失败立即还原旧内核并报错；
5. 若 `pyproject.toml` / `uv.lock` 依赖摘要发生变化，自动调用 `uv sync` 同步虚拟环境（也可在系统检查卡片手动点「同步依赖」）；
6. **回滚**：卡片提供「回滚到 vX」，把当前内核与备份互换，并带回用户数据。

> 保留项：`.venv`、`basalt_config.json` 以及其它不属于发行包的文件永远跟随用户走；模型位于内核目录之外的 `models/`，内核替换不会触及。

### 2. 界面更新（跟随本项目仓库 JGRFW/AICG3D-Basalt）

`ui_repo` 默认指向 `JGRFW/AICG3D-Basalt`。检查逻辑有两条路径：

| 模式 | 触发条件 | 相对版本判定 |
| --- | --- | --- |
| **Release 模式（推荐）** | 仓库存在 `releases/latest` 且带有 zip 资产（优先名称含 `-ui-` 或 `launcher` 的 zip） | zip 内 `version.json` 的版本号高于当前，才显示「立即更新界面」 |
| **分支模式（免发版）** | 没有 Release 或没有 zip 资产 | 仓库默认分支最新提交 SHA 与本地不同，或 `raw/.../version.json` 版本号更高 |

点击 **立即更新界面** 后：

1. 下载 zip → SHA-256 校验（Release 资产带 digest 时）→ 解压到 `data/staging/`；
2. 在解压结果中定位包含 `ui/index.html` + `app/` + `launcher.py` 的根目录；
3. 备份当前程序文件到 `data/backups/ui-<旧版本>-<时间戳>/`，然后**仅替换**这些顶层条目：
   `ui/`、`app/`、`launcher.py`、`version.json`、`README.md`、`LICENSE`、`DISCLAIMER.md`、`AICG3D-Basalt.bat`
4. `data/`（设置、日志、备份）、`kernel/`（内核与配置）、`models/`（模型权重）**永不被界面更新触碰**；
5. 对比更新前后的 `app/` + `launcher.py` 目录签名，判断后端是否变化：
   - 后端有变化 → 弹窗提示「**立即重启启动器**」，自动重启后加载新界面；
   - 仅前端变化 → 自动刷新页面即生效；
6. 仅保留最近 3 份界面备份。

---

## 发布一个新版本的界面（维护者流程）

### 首次准备

1. 在 GitHub 新建公开仓库 `JGRFW/AICG3D-Basalt`，把本目录提交并推送（`.gitignore` 已排除 `kernel/`、`models/`、`data/`、`dist/`）：

   ```bat
   git init
   git add .
   git commit -m "feat: AICG3D-Basalt launcher v1.0.0"
   git branch -M main
   git remote add origin https://github.com/JGRFW/AICG3D-Basalt.git
   git push -u origin main
   ```

2. 若仓库路径有变，请同步修改 `app/settings.py` 中 `DEFAULTS["ui_repo"]` 与 `version.json` 的 `repo` 字段。

### 每次发版

```bat
python tools/pack_ui_release.py --set-version 1.0.1
git add -A
git commit -m "release: UI v1.0.1"
git tag v1.0.1
git push origin main --tags
```

推送 tag 后，`.github/workflows/release.yml` 自动执行：

1. 校验 tag 与 `version.json` 版本号一致；
2. `compileall` 与 `node --check ui/js/app.js` 静态检查；
3. 打包 `AICG3D-Basalt-UI-v1.0.1.zip` 及 `.sha256`；
4. 创建 GitHub Release 并上传资产（如仓库根目录有 `RELEASE_NOTES.md` 则作为发布说明，否则自动生成）。

随后所有用户点击「检查更新 → 立即更新界面」即可升级到 v1.0.1。

> 也可手动发布：`gh release create v1.0.1 dist/AICG3D-Basalt-UI-v1.0.1.zip dist/AICG3D-Basalt-UI-v1.0.1.zip.sha256 --title "AICG3D-Basalt UI v1.0.1" --generate-notes`
>
> 如在 Actions 页面手动触发 `Release UI Package`（workflow_dispatch），填写要发布的版本号即可。

### 更新包内容

`tools/pack_ui_release.py` 仅打包以下条目（不含 `data/`、`kernel/`、`models/`、`tools/`、`.github/`）：

```
AICG3D-Basalt/
├─ ui/                    前端界面（index.html、css/、js/、favicon.svg、icon.ico）
├─ app/                   后端（标准库 HTTP 服务、内核管理、界面更新、引擎管理、遥测、模型库、Agent 配对…）
├─ launcher.py            入口
├─ version.json           版本与默认仓库信息
├─ README.md
├─ LICENSE
├─ DISCLAIMER.md
└─ AICG3D-Basalt.bat
```

> exe 模式下的界面更新只替换 `ui/` 与 `version.json`（外置到 exe 同目录，缺失时使用 exe 内置资源），因此需要重启启动器生效；Python 源码模式仍按上述完整条目更新。

---

## 设置项（`data/settings.json`，可在设置抽屉中修改）

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `ui_repo` | `JGRFW/AICG3D-Basalt` | 界面更新来源仓库，`owner/repo` |
| `kernel_repo` | `jesdga95/basalt` | 内核更新来源仓库，`owner/repo` |
| `github_proxy` | 空 | 可选加速前缀，仅用于下载链接，例如 `https://gh-proxy.com/` |
| `github_token` | 空 | 可选 GitHub Token，提高 API 频率上限；仅保存在本机 |
| `auto_check_updates` | `true` | 启动时自动检查两个通道 |
| `kernel_dir` | `kernel` | 内核目录（相对启动器根目录或绝对路径） |
| `models_dir` | `models` | 模型目录（相对启动器根目录或绝对路径），自动扫描其中 `.basalt` |
| `config_path` | `kernel/basalt_config.json` | Basalt 配置文件路径 |
| `uv_path` | 空 | `uv.exe` 路径；留空则按 软件自带 `bin\uv.exe`（含 EXE 内置）→ PATH → `%USERPROFILE%\.local\bin\uv.exe` → `.cargo\bin` → `%LOCALAPPDATA%\Programs\uv` 等顺序自动探测 |
| `hf_mirror` | `true` | 模型库优先使用国内镜像 `https://hf-mirror.com` 拉取目录与下载；关闭后改用 `https://huggingface.co` |

---

## 目录结构

```
AICG3D-Basalt/
├─ launcher.py              启动入口（单实例、端口、窗口模式；支持 PyInstaller frozen 模式）
├─ AICG3D-Basalt.bat        Windows 源码版双击启动脚本
├─ version.json             启动器版本与默认仓库
├─ app/                     后端（仅标准库；exe 内置）
│  ├─ app.py                应用装配、状态快照、API 接入信息、遥测采样、更新调度、重启
│  ├─ server.py             本地 HTTP 服务 + SSE 事件流 + 静态资源
│  ├─ kernel.py             模型扫描与上下文上限、API alias、内核安装/更新/回滚、uv 依赖同步、诊断
│  ├─ engine.py             引擎进程生命周期、健康检查与加载进度、日志采集
│  ├─ telemetry.py          GPU / 显存 / 内存 / CPU / 进程树遥测
│  ├─ contextinfo.py        内核 /slots + /metrics 探测：上下文占用与读取占比（供工作监视）
│  ├─ modellib.py           模型库：Hugging Face 官方/社区目录、安装检测、分卷整包下载
│  ├─ agents.py             Agent 一键配对：DeepSeek Harness / WorkBuddy 配置写入与备份
│  ├─ uiupdate.py           界面自更新（Release / 分支两种模式；frozen 模式只更新外置 ui 与 version.json）
│  ├─ settings.py           设置读写
│  ├─ events.py             任务与事件总线（进度、日志、取消）
│  ├─ errors.py             统一业务异常（展示给用户的错误与错误码）
│  ├─ net.py                下载、代理、SHA-256
│  ├─ window.py             pywebview 无边框窗口（不自动回退浏览器）+ 原生消息框
│  └─ util.py               路径（含 frozen 兼容）、原子写、pid、版本比较、工具函数
├─ bin/
│  └─ uv.exe                （不入库）随软件分发的 uv；单文件 EXE 构建时内置到包内
├─ ui/                      前端（原生 HTML/CSS/JS，零依赖；含 icon.ico）
├─ models/                  （不入库）模型权重目录 *.basalt，由启动器自动扫描
├─ tools/
│  ├─ pack_ui_release.py    打包界面更新包
│  ├─ build_exe.py          用 PyInstaller 打包单文件 dist/AICG3D-Basalt.exe
│  └─ make_icon.py          用 Pillow 生成 ui/icon.ico
├─ dist/                    （不入库）AICG3D-Basalt.exe / 界面更新 zip 等发布产物
├─ .github/workflows/       CI 与 tag 自动发版
├─ kernel/                  （运行时生成，不入库）Basalt 发行包 + .venv + basalt_config.json
└─ data/                    （运行时生成，不入库）
   ├─ settings.json
   ├─ kernel_state.json     内核版本、备份、回滚记录
   ├─ ui_state.json         界面版本、更新来源、提交 SHA
   ├─ model_state.json      所选模型、各模型的上下文长度与显卡协同配置（gpu_configs）
   ├─ model_catalog.json    模型库目录缓存（10 分钟）
   ├─ runtime.json          当前实例 PID / 端口 / 引擎 PID
   ├─ logs/launcher.log
   ├─ backups/              kernel-<版本>/ 与 ui-<版本>-<时间戳>/
   ├─ downloads/            更新包临时下载
   └─ staging/              解压暂存（启动时自动清理）
```

---

## 本地 HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/state` | 完整状态快照：引擎、内核、模型列表（含 `max_context` / `context` / `active_context`）、`api` 接入信息、`agents` 配对状态、设置、诊断、更新状态 |
| GET | `/api/telemetry` | 一次资源占用采样：`gpu`、`engine`、`system`、`others` |
| GET | `/api/models` | 重新扫描模型目录 |
| GET | `/api/models/library` | 模型库目录（含本地安装状态）；`?refresh=1` 强制联网刷新 |
| POST | `/api/models/download` | `{entry}` 启动模型下载任务（后台任务，可取消、断点续下） |
| GET | `/api/agents/status` | DeepSeek Harness / WorkBuddy 安装与配对状态 |
| POST | `/api/agents/pair` | `{agent}` 一键配对（`deepseek-harness` 或 `workbuddy`） |
| POST | `/api/model/select` | `{name}` 选择模型（写入 `data/model_state.json`） |
| POST | `/api/model/context` | `{name, max_context}` 设置模型上下文长度，超过模型上限返回 `BAD_CONTEXT` |
| POST | `/api/model/gpu` | `{name, gpu, gpu_mode?, gpu_share?}` 保存并写入选定模型的显卡协同配置（`gpu` 可为数组或逗号分隔字符串；非法参数返回 `BAD_GPU` / `BAD_GPU_MODE` / `BAD_GPU_SHARE`） |
| POST | `/api/engine/start` | `{model?, max_context?, gpu?, gpu_mode?, gpu_share?}` 写配置（自动补 `alias`）并启动引擎 |
| POST | `/api/engine/restart` | `{model?, max_context?, gpu?, gpu_mode?, gpu_share?}` 重启引擎并切换配置 |
| POST | `/api/engine/stop` | 停止引擎 |
| POST | `/api/engine/open-browser` | 显式用系统默认浏览器打开网页控制台（引擎未启动返回 `NOT_RUNNING`，启动中返回 `NOT_READY`） |
| GET | `/api/events` | SSE：`state`、`job`、`log` |
| POST | `/api/kernel/check-update` `/api/kernel/update` `/api/kernel/rollback` | 内核更新通道 |
| POST | `/api/ui/check-update` `/api/ui/update` | 界面更新通道 |
| POST | `/api/open-url` | 打开白名单内的外链（GitHub / Hugging Face / hf-mirror / 当前模型库源等） |

---

## 常见问题

**Q：放进 `kernel/models/` 的模型没有出现在下拉框里？**
A：模型目录由设置项 `models_dir` 决定，默认是启动器根目录下的 `models/`。把 `.basalt` 文件放进该目录（支持子目录）后，列表会自动刷新，也可点击配置框右上角的刷新按钮。

**Q：上下文下拉框为什么没有 1M 选项？**
A：选项由模型自身能力决定。启动器从 `.basalt` 的 `meta` 段读取原生最大上下文，只提供不超过该上限的档位；上限为 512 的模型只有 512，上限为 1M 的模型才会出现 1M（并标注「上限」）。超过上限的请求会被后端以 `BAD_CONTEXT` 拒绝。

**Q：启动后进度条停在「正在拉起引擎服务进程」？**
A：该阶段内核的 `/health` 尚未响应，进度条显示不确定动画；内核开始加载权重后会显示实时百分比。若长时间无响应，请查看运行日志或点击「诊断」。

**Q：工作监视里没有 GPU 数据？**
A：需要本机可执行 `nvidia-smi`（NVIDIA 驱动自带）。缺失时面板自动降级为仅显示内存与 CPU，并提示原因；60 秒后会自动重试。

**Q：新建配置后启动引擎立即报错 `"models" must be a list of at least one {"model": FILE, ...}`？**
A：这是 Basalt 对空模型配置的校验。确认 `models/` 中有 `.basalt` 文件并已选中模型后，再点击启动引擎。

**Q：提示未检测到 `uv`？**
A：发布版 EXE 已内置 `uv.exe`；源码版把 `uv.exe` 放到软件目录 `bin\uv.exe` 即可（启动器优先使用它，设置里会标注「软件自带」）。也可以安装 uv（`pip install uv` 或官方安装脚本），或在设置中直接填写 `uv.exe` 的绝对路径。未找到 `uv` 不影响启停已就绪的内核，但内核更新后无法自动同步 `.venv`，需手动处理。

**Q：GitHub 访问慢或 API 被限流？**
A：在设置里填写 `github_proxy`（如 `https://gh-proxy.com/`，仅下载走加速）或 `github_token`（提高 API 限额，同时降低限流概率）。内核检查在 API 异常时会自动回退到 `releases/latest` 重定向。

**Q：更新中心里的「启动器界面」提示「仓库不存在或为私有仓库」？**
A：确认 `ui_repo` 为 `JGRFW/AICG3D-Basalt` 且仓库已公开；若你 fork 到其它账号，请在设置中改成自己的 `owner/repo`，保存后重新检查。

**Q：界面显示「外部服务」而不是「运行中」？**
A：检测到端口上已有非本启动器拉起的 Basalt 服务，启动器以只读方式接管其状态（可打开控制台、查看日志，不负责停止，也无法切换其模型）。

**Q：更新到一半失败 / 更新后想退回？**
A：任何替换失败都会自动还原。已完成的更新可在对应卡片点「回滚到 vX」（内核），界面备份位于 `data/backups/ui-*`。

**Q：软件启动时还会自动打开浏览器或弹出网页吗？**
A：不会。启动器只创建内置 WebView 无边框窗口；只有在界面里主动点击「打开浏览器」/ 模型库「页面」/ 设置里的外链时才会调用系统默认浏览器。源码版 `--browser` 仅作为显式调试参数保留。

**Q：为什么把 `AICG3D-Basalt.exe` 放在 `dist\` 里也能扫描到上级目录的 `models\`？**
A：exe 模式的运行时根目录默认是 exe 所在目录；如果 exe 位于名为 `dist` 的目录且上级目录包含 `models\` 以及 `kernel\` / `ui\` / `launcher.py` 之一，启动器会自动把上级目录识别为控制台根目录，因此 `dist\AICG3D-Basalt.exe` 与项目根目录共用 `models\`、`kernel\`、`data\`。若把 exe 单独放到任意目录，则请把模型放在 exe 同级的 `models\`，或在设置中将 `models_dir` 写成绝对路径。

**Q：更新内核/下载模型时进度刷新会让界面闪烁吗？**
A：不会。任务进度（默认约每 0.12 秒一次）只在已创建的任务弹窗 DOM 内更新百分比、进度条、步骤与日志，不重建遮罩层；引擎加载进度也只局部更新进度条。首屏各区块（Hero、API 条、更新中心、环境检查）带渲染签名，状态未变化时不会整块重建，避免动画重启和闪烁。

**Q：为什么双击 `AICG3D-Basalt.bat` 仍会弹出 CMD 窗口？**
A：BAT 只是源码启动脚本，会保留命令行窗口。日常使用请直接双击发布版 **`dist\AICG3D-Basalt.exe`**（单文件、无控制台窗口、无需安装 Python）。`AICG3D-Basalt.bat` 与 `python launcher.py` 仅用于开发调试或没有 exe 的环境。

**Q：模型库下载的模型放在哪里？下载中断了怎么办？**
A：直接放在 `models_dir`（默认 `models/`）。下载任务在后台任务弹窗中可随时取消，取消只清理当前分卷的 `.part` 临时文件；已下载好的分卷会保留，再次点击「继续下载」会跳过大小一致的已存在分卷，只补缺失部分。完成后回到首页在「启动配置」中选择该模型即可。

**Q：模型库显示「刷新失败」或一直加载？**
A：模型库依赖 Hugging Face / `hf-mirror.com` 网络。默认开启国内镜像（设置 → 模型库 → 优先使用国内镜像）；若镜像不可用可关闭开关重试，或检查代理设置。联网失败时会回退显示上次缓存并标注错误原因。

**Q：点「一键配对」之后 Agent 没有生效？**
A：配对会立即写入配置文件并生成 `.bak-*` 备份，但 DeepSeek Harness 和 WorkBuddy 只在启动时读取配置，请重启对应客户端；另外请确认当前已选择模型（或已启动引擎）以确定模型 ID 与上下文长度。DeepSeek Harness 需要 `~/.dsh/profiles/{desktop,web}` 存在，WorkBuddy 需要 `~/.workbuddy` 目录存在。若列表里显示「未检测到」，说明本机没有该客户端的配置目录。

**Q：API 地址不是我以为的 8081？**
A：界面显示的 `http://127.0.0.1:<端口>/v1` 来自当前 `kernel/basalt_config.json` 的 `server.port`（或正在运行实例的实际端口），Basalt 默认是 `8080`。如需改端口，修改配置文件中的 `server.port` 后重启引擎，界面地址与 Agent 一键配对会自动跟随实际端口。

**Q：双击 bat 没反应 / 报找不到 Python？**
A：`AICG3D-Basalt.bat` 依次尝试 `py -3` 与 `python`，版本需 ≥ 3.10。失败时保留窗口并提示；详细错误写入 `data/logs/launcher.log`。推荐直接使用 `AICG3D-Basalt.exe`；源码调试可运行 `python launcher.py --browser` 查看输出。

**Q：没有 WebView2 或 exe 窗口打不开？**
A：发布版 exe 仅使用 WebView2 内置窗口，缺失 WebView2 Runtime 时会弹出系统消息框说明原因（不会静默打开浏览器）。安装 Microsoft Edge WebView2 Runtime（Win11 自带）即可；源码调试可用 `python launcher.py --browser` 临时用浏览器查看界面。

---

## 安全性说明

- 本地服务只绑定 `127.0.0.1`，端口随机；不对外暴露。
- 下载链接经 HTTPS，支持 SHA-256 校验（内核来自 `release.json`，界面来自 Release 资产 digest）。
- 解压实现 zip-slip 防护：拒绝绝对路径、盘符与 `..` 穿越。
- 所有 JSON 状态文件原子写入（临时文件 + 替换）；替换操作用目录级备份，失败自动回滚。
- `github_token` 仅存于本机 `data/settings.json`，`/api/state` 对其脱敏只返回 `has_token`。
- 外链打开仅允许 `github.com`、`huggingface.co`、`hf-mirror.com`、当前模型库源、`basaltllm.com`、`docs.astral.sh`、`python.org`、`discord.gg` 等白名单域。
- Agent 配对只修改目标客户端配置中 basalt 专属的托管条目/节点，写入前自动备份；不读取也不上传任何密钥内容（仅检查 `BASALT_API_KEY` 是否存在）。

---

## 开发与调试

```bat
python launcher.py --browser --port 8765     :: 浏览器模式调试，固定端口
python -m compileall -q app launcher.py tools
node --check ui/js/app.js
python tools/pack_ui_release.py              :: 本地打界面更新包到 dist/
python tools/build_exe.py                    :: 打包单文件 dist/AICG3D-Basalt.exe（需 pyinstaller pywebview pythonnet pyyaml pillow）
python tools/make_icon.py                    :: 重新生成 ui/icon.ico
```

- 打包 exe：`build_exe.py` 使用 `--onefile --windowed`，内置 `ui/` 与 `version.json`（外置同目录文件可覆盖），`dist/AICG3D-Basalt.exe` 约 13 MB，同时输出 `.sha256`。修改 `app/`、`ui/`、`launcher.py` 后需重新执行。
- frozen 兼容：`app/util.py` 中 `FROZEN = getattr(sys, "frozen", False)`，运行时 `ROOT` 为 exe 所在目录（`data/`、外置 `ui/`、`kernel/`、`models/` 都在这里），只读内置资源位于 `sys._MEIPASS`。
- 前端与后端通过 `/api/*` JSON 与 `/api/events`（SSE）通信，事件类型：`state`、`job`、`log`。全部代码无外部依赖，便于审计与二次开发。

---

## 许可与声明

- 本项目的启动器 UI 界面及自研源码版权归**贵阳市白云区灵感充能数字技术工作室**所有，详见 [LICENSE](LICENSE) 与 [DISCLAIMER.md](DISCLAIMER.md)。
- 本软件**仅供下载学习使用，禁止销售、转让以及仿制**。
- 使用前请阅读 [声明与免责（DISCLAIMER.md）](DISCLAIMER.md)：本项目为第三方启动控制台，与 Basalt 上游作者无隶属关系；模型权重、生成内容与硬件负载由使用者自行负责。
- Basalt 内核及其发行包版权归 [jesdga95/basalt](https://github.com/jesdga95/basalt) 作者所有，内核目录中保留上游 `LICENSE`、`README.md` 与 `THIRD_PARTY_LICENSES`。
