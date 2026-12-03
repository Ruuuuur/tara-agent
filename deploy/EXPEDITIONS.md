# 跨航次聊天查询与数据准备

在现有 Tara Agent 聊天中查询 Tara Oceans 与 Tara Pacific 的样本、站点和采样日期。回复包含按航次统计、当前返回页的明细、数据版本和来源。也可通过 Streamable HTTP MCP 的 `query_expedition_samples` 工具或登录后的 REST API 直接查询，不经模型。未配置航次快照的部署继续提供原有 Oceans 查询工具。

首页「当前数据集」会列出已接入的航次采样档案和各自的记录数；已有的 Oceans 样本与站位表只计一次，未接入的航次不计数。单机和远程模式均使用实际计算服务的航次目录。

聊天验收示例：

- `查一下 Tara Pacific 的原始样本 TARA_AW-0000007，告诉我位置、日期和水深。`
- `比较 Tara Oceans 和 Tara Pacific 在东经 120° 到西经 145°、南纬 30° 到北纬 40°，深度 0–10 米的海水与浮游生物采样。分别给出样本记录数和已知站点数。` 当前验收快照应分别返回 38 条/7 站与 8,158 条/198 站。
- `比较 Tara Pacific 和 Tara Corals 的采样覆盖。` 若未接入 Coral，明确报告它不可统计，而非 0 条。
- `查 Tara Pacific 的 18S V9 硅藻相对丰度。` 应说明 Pacific 的 18S V9 数据尚未接入。

## 准备并激活数据

准备现有 Tara Oceans 派生目录和 Pacific 样本来源 TSV。首版 Pacific 固定使用 Zenodo 6299409 的 `TARA-PACIFIC_samples-provenance_20220131d.tsv`。它约 122.5 MB，应置于原始数据目录。导入核验发布方 MD5 及 Oceans 背景 Parquet 摘要，记录 DOI、原始文件 SHA-256、映射版本和数据行数。 [Pacific 样本数据](https://zenodo.org/records/6299409)

从项目根运行以下命令。替换绝对路径和 prepare 输出的 ID。

```bash
(cd backend && uv sync --locked --group dev)
(cd frontend && pnpm install --frozen-lockfile)

backend/.venv/bin/python -m tara_agent.data.expedition_import \
  --root /absolute/expedition-versions prepare \
  --oceans-dir /absolute/oceans-processed \
  --pacific-file /absolute/raw/TARA-PACIFIC_samples-provenance_20220131d.tsv

backend/.venv/bin/python -m tara_agent.data.expedition_import \
  --root /absolute/expedition-versions activate exp-<id>
```

`verify [快照 ID]` 可复核待发布或当前激活版本。导入在独立暂存目录完成，验证后的 Parquet 与清单按内容定址保存。激活原子替换 `ACTIVE`，两个服务重启时固定读取该版本。回退时激活旧 ID 并重启两端。完整数据目录应只读供运行服务读取，原始文件及已发布快照不就地修改。

## 启用 Tara Pacific 微生物群落

在同一个 `prepare` 命令中加 `--pacific-profiles /absolute/zenodo-17844029`。先把下列四个发布文件放入该目录，使用原文件名。 [Zenodo 数据版本 17844029](https://zenodo.org/records/17844029)

- `RMD-motus-profiles.tsv.gz`
- `supplementary-table-1.xlsx`
- `RMD-motus-membership.tsv`
- `genomes-aggregated-summary.tsv`

导入按发布方样本编号与 BioSample 核验样本关联，校验所有原始文件摘要，只提取该航次的 820 个珊瑚样本和 387 个海水样本。激活同一版本后，网站的数据目录和 `query_pacific_microbiome` 工具自动显示此数据。仅带原有样本档案的快照仍可读取和回退。线上只需复制生成的快照目录并激活，原始压缩表和附件留在离线预处理目录。 [研究论文](https://www.nature.com/articles/s41586-026-10159-6)

聊天验收用「比较 Tara Pacific 外海、礁区和珊瑚周边海水中平均相对丰度最高的 3 个微生物类群。」分别应报告 111、95、181 个有丰度的样本。工具支持生境、站点、样本编号、深度、日期和经纬度筛选。可以按结果里的确切 mOTU 编号继续查询。四个丰度缺失的珊瑚样本会单独计数。组内均值和检出率按有丰度的样本等权计算，纳入有效记录中的零。未分配信号不参与排名，保留发布方的比例分母。缺少公开分类名称时保留 mOTU 编号。此结果用于描述群落，跨航次定量比较需要一致的测序分析口径。

## 启动隔离服务

需要 Python 3.12、Node 22、Linux `prlimit` 和独立的本地 PostgreSQL。数据库连接串由启动环境提供，脚本运行现有迁移。用专用于验收的数据库和空闲端口。

```bash
export TARA_STAGE_DATABASE_URL='postgresql+asyncpg://USER:PASSWORD@127.0.0.1:55419/DB'
export TARA_STAGE_CORE_DIR=/absolute/oceans-processed
export TARA_STAGE_EXPEDITIONS_DIR=/absolute/expedition-versions
export TARA_STAGE_CPUSET=0,1   # 可选，填写机器允许使用的两个 CPU 编号
deploy/run-expeditions-stage.sh
```

脚本只监听回环地址。网页默认 `http://127.0.0.1:3018/`，登录后使用原有聊天框；聊天需要配置 `DEEPSEEK_API_KEY`。API 数据路由位于 `/api/v1/expeditions`，无需模型密钥；MCP 默认 `http://127.0.0.1:8019/mcp`。可用 `TARA_STAGE_WEB_PORT`、`TARA_STAGE_API_PORT`、`TARA_STAGE_MCP_PORT` 调整端口。网页复用 Tara Agent 的 Cookie 登录，隔离环境可点访客登录。MCP 使用无认证本地 HTTP，API 和 MCP 分别限制 2 GiB 和 768 MiB 进程地址空间，Polars 单线程。

如果只启动现有服务，在实际计算进程设置 `TARA_EXPEDITIONS_DATA_DIR`：单机模式设在网站后端，远程模式设在数据服务。远程模式须同步更新网站后端和数据服务代码；聊天走远程白名单，且请求绑定快照 ID。需要额外启用独立的 HTTP MCP 时，在 MCP 进程中设置 `TARA_MCP_EXPEDITIONS_DATA_DIR` 指向同一快照根目录。容器中用只读挂载并填写容器内路径。

直接查询的目录 API 为 `GET /api/v1/expeditions`，查询为 `POST /api/v1/expeditions/samples/query`；这两个 REST 接口从网站后端本地配置读取快照。相同 `query` 可交给 MCP 的 `query_expedition_samples`。MCP 来源目录为 `tara://data/catalog`。`sample_ids` 支持确切原始编号。后续页传上次返回的 `snapshot_id`；过期快照由 API 返回 409，MCP 返回工具错误，请重新查询。查询每页最多 100 条。

## 统计口径

- 样本身份为「航次 + 原始样本 ID」。记录可能是复样、分样或同一次采样事件的多个产物。站点账按航次独立去重。Pacific 带有效岛屿与站点代码的记录按两者组合归为岛礁站点，其余有有效 OA 代码的记录归为外海站。只有明确的单站代码计入站点数。
- 经度西界大于东界代表跨越 180 度。页面示例为东经 120 度到西经 145 度、南纬 30 度到北纬 40 度，筛选海水和浮游生物，以及完整深度区间位于 0–10 米内的记录。这是显式的演示窗口。航次日期、站位和目录覆盖不同，样本数仅描述样本记录。
- Oceans 深度取原始名义深度的数值或完整区间。Pacific 用采样事件报告的最小和最大水深，坐标和日期用事件起点。反向或不完整的深度区间保留其名义标签，标准化区间设为空。出版方的缺失占位符和未映射介质保留为空，缺失排除按其他已知条件未淘汰的记录计算，单项原因可以重叠。
- 采样档案查询可包含未接入航次，返回 `pending` 与空统计。已接入但没有匹配时返回零条。微生物丰度工具另按可用测序样本汇总。
- 汇总基于全部匹配记录，明细和 CSV 只覆盖本次返回的分页。单步聊天规划在航次查询参数不合法时最多纠正一次，未通过校验的计划不执行。

## 按版本接入 Tara Coral

待取得实际来源，按其官方字段与单位整理 UTF-8 TSV。首行为以下列名，用制表符分隔，允许可空项留空。日期用 `YYYY-MM-DD`。经纬度用十进制度，深度用米并成对提供。已知站点同时填写 `station_id` 和 `station_kind`，后者取 `station`、`open_ocean_station` 或 `reef_site`。介质可取 `seawater`、`plankton`、`coral`、`sediment` 或经核验的 `other`。同时归档原始文件、原始摘要和字段映射，导入清单记录本次输入 TSV 的 SHA-256。

```text
sample_id  station_id  station_kind  event_id  date  latitude  longitude  depth_min_m  depth_max_m  depth_label  medium  material_label
```

在相同的 prepare 命令中增加 `--coral-file /absolute/coral.tsv --coral-source-url HTTPS引用地址 --coral-version 发布版本`。只有确认可对外分发后才加 `--coral-redistributable`，否则查询目录显示待接入。校验每个新版并激活，与两航次共享查询契约。

## 重跑核对

```bash
backend/.venv/bin/python backend/deploy/check_expeditions.py \
  --oceans /absolute/raw/context_general.tsv \
  --pacific /absolute/raw/TARA-PACIFIC_samples-provenance_20220131d.tsv
```

脚本从原始 TSV 独立核对汇总和两航次各自首页，验证网页登录、网页 API 与 MCP 的完整返回一致，并记录重复查询的本机耗时。聊天模型选择、流程和来源可用上述问题另行验收。 [Tara Coral 数据归档说明](https://www.ebi.ac.uk/about/news/technology-and-innovation/supporting-coral-conservation-through-open-science/)
