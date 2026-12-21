# 仁王3 绘卷洗词条模拟器（Nioh3 Scroll Simulator）

面向《仁王3》PC 版（`v3.00.01` / `v3.00.02`）的**纯只读、零第三方依赖**绘卷洗词条确定性模拟器与洗练顺序规划器。

> 当前版本为**源码测试版**，界面与交互仍在持续打磨中，欢迎反馈问题与建议。

## 功能特性

- **交互式洗词条模拟**：输入 `Seed` / 绘卷参数，或从本机存档直接载入现有绘卷，逐轮预览每个可洗槽位的替换结果、**添画**触发与新增词条、**画龙点睛**（R4→R5）结果；支持点击时间线任意回退、分叉测试，以及手动调整 `Counter` / `Pity`。
- **本机存档纯只读直读**：自动扫描 `%LOCALAPPDATA%\KoeiTecmo\NIOH3\Savedata\` 或手动选择任意 `SAVEDATA.BIN` 文件，列出存档中的全部绘卷并一键载入模拟。**所有文件均以只读方式打开，绝不修改任何存档或游戏文件。**
- **多目标词条洗练顺序规划器（Beam Search）**：
  - 自动按同名词条组匹配星号词条的 A/B 双 ID（体/心/刚/武/技/智/咒之深奥，精髓并存 武士/忍者/共通），支持设置最低分位 %。
  - **槽位 2（三界六道指引）锁定**与任意其他槽位单独锁定。
  - **动态恩宠槽保护**：按恩宠属性跟踪而非固定槽位下标；当添画在恩宠前插入新词条导致恩宠顺延 +1 时，锁定会随恩宠移动，**不会误锁新添画出的词条**。
  - 自动预检互斥冲突与可用槽位上限，规划结果支持一键载入模拟器逐步演练。
- **未来 N 轮可达词条池扫描（BFS）**：扫描前 1~5 轮所有可达词条（尊重当前槽位锁定与恩宠保护）、最早轮次、来源（洗出 / 添画）、最佳分位及最短洗出路径，同时列出本绘卷理论全合法词条池与权重。
- **命令行 CLI**：提供 `inspect` / `scan` / `plan` 子命令，方便脚本化批量查询。
- **防端口冲突**：本地服务启用 Windows `SO_EXCLUSIVEADDRUSE`，避免旧后台进程双绑抢占 `8765` 端口；若端口已被占用将自动切换到空闲端口。

## 核心机制说明

《仁王3》绘卷洗词条是 **100% 确定性伪随机**（32 位 LCG：`state = (state * 69069 + 1) mod 2³²`），但与《仁王2》存在关键差异：

- **没有小型“每卷隐藏词条池”**：每轮洗词条均从完整合法绘卷词条池（`archive_03` `ord 901`，剔除 9 个仅限战界初生的指引词条后约 101 个，包含全部 20 个星号 ID）按权重抽取，再剔除本槽旧词条、互斥组与分类容量上限。
- **状态树推进（`0x24FF688`）**：每轮结算后 `Counter (record+0x0C)` 都会 `+1`（**即使选择「不替换词条」**）；替换不同槽位会改变 `sum(raw_id * min(roll, 100))` 与互斥组，进入不同的后续分支。
- **添画与画龙点睛**：分别由 `~(seed & 0x0FFFFFFF)` + `pity (record+0x32)` 与 `+(seed & 0x0FFFFFFF)` + ID=`1` 占位槽 `roll` 决定，门槛完全确定。

## 运行要求

- Windows 10 / 11
- **Python 3.11+**（仅使用标准库，**无需 `pip install` 任何第三方包**）
- 本机已安装《仁王3》PC 版（`v3.00.01` / `v3.00.02`）——程序会自动通过 Steam 注册表及 `libraryfolders.vdf` 定位 `archive_03.bin` / `archive_17.bin`，首次启动后会在 `.cache/` 下生成本地轻量缓存加速后续启动。

> 如果游戏安装在非默认路径且自动探测失败，可设置环境变量 `NIOH3_ARCHIVE_DIR` 指向游戏目录下的 `archive` 文件夹。

## 快速开始

### 1. 图形界面（Web UI）

双击 **`启动模拟器.bat`** 即可启动本地服务并自动打开浏览器（默认地址 `http://127.0.0.1:8765/`）。

也可以在终端手动运行：

```powershell
python server.py --open
```

常用参数：`--port 8765`、`--no-open`、`--no-cache`。

### 2. 命令行（CLI）

```powershell
# 查看指定种子的初始词条与下一轮候选
python cli.py inspect --seed 42 --item 0xD523 --rarity 5 --calamity-extra

# 扫描前 3 轮可达词条池
python cli.py scan --seed 42 --item 0xD523 --rarity 5 --calamity-extra --depth 3

# 规划多目标词条洗练顺序（锁定槽位 2 指引，默认保护恩宠槽）
python cli.py plan --seed 42 --item 0xD523 --rarity 5 --calamity-extra --lock-slot2 --targets 体之深奥 咒之深奥 刚之深奥
```

其他可选参数：`--stage-one`（刚掉落未揭秘初始态）、`--lock-slots <槽位号...>`（1 起始）、`--no-lock-grace`（取消恩宠槽保护）、`--json`（输出 JSON）。

### 3. 运行离线自检

```powershell
python verify_engine.py
```

可选设置环境变量 `NIOH3_FIXTURE_DIR` 指向抓包夹具目录以启用额外校验。

## 文件结构

```text
archive_loader.py   # LFMB/zlib 只读解包与中文词条加载（含本地缓存）
scroll_sim.py       # IEEE-754 f32 确定性绘卷生成 / 洗词条 / 添画 / 画龙点睛引擎
save_reader.py      # 仁王3存档只读发现、自定义分组解密与绘卷列表读取
planner.py          # 互斥预检、BFS 可达扫描器与引导 Beam Search 路径规划器
server.py           # 纯标准库 HTTP 服务（SO_EXCLUSIVEADDRUSE）
web/index.html      # 单页中文 Web 界面（无外部 CDN 依赖）
cli.py              # 命令行入口
verify_engine.py    # 离线验证与 HTTP API 自测脚本
启动模拟器.bat       # Windows 一键启动脚本
```

## 安全与免责声明

- 本工具为**纯只读模拟器与规划器**，不包含任何写存档、改内存或修改游戏文件的代码。
- 本仓库不包含任何游戏受版权保护的数据或素材，所有数据表均于运行时从用户自己的正版游戏安装目录读取。
- 规划器采用引导 Beam Search，在极大轮数下不保证数学全局最优，但通常可在数十至数百毫秒内给出最短可行方案。

## 开源协议与致谢

本项目以 [GNU General Public License v3.0（GPL-3.0）](LICENSE) 开源发布。第三方参考项目与致谢详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
