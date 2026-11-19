# 跨航次数据隔离验收

在同一页查询 Tara Oceans 与 Tara Pacific 的样本、站点和采样日期。登录后进入 `/expeditions`，或使用 Streamable HTTP MCP 的 `query_expedition_samples` 工具。独立查询只使用样本元数据，无需模型密钥。未配置航次快照的部署继续提供原有查询工具。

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

## 启动隔离服务

需要 Python 3.12、Node 22、Linux `prlimit` 和独立的本地 PostgreSQL。数据库连接串由启动环境提供，脚本运行现有迁移。用专用于验收的数据库和空闲端口。

```bash
export TARA_STAGE_DATABASE_URL='postgresql+asyncpg://USER:PASSWORD@127.0.0.1:55419/DB'
export TARA_STAGE_CORE_DIR=/absolute/oceans-processed
export TARA_STAGE_EXPEDITIONS_DIR=/absolute/expedition-versions
export TARA_STAGE_CPUSET=0,1   # 可选，填写机器允许使用的两个 CPU 编号
deploy/run-expeditions-stage.sh
```

脚本只监听回环地址。网页默认 `http://127.0.0.1:3018/expeditions`，API 数据路由位于 `/api/v1/expeditions`，MCP 默认 `http://127.0.0.1:8019/mcp`。可用 `TARA_STAGE_WEB_PORT`、`TARA_STAGE_API_PORT`、`TARA_STAGE_MCP_PORT` 调整端口。网页复用 Tara Agent 的 Cookie 登录，隔离环境可点访客登录。MCP 使用无认证本地 HTTP，API 和 MCP 分别限制 2 GiB 和 768 MiB 进程地址空间，Polars 单线程。

如果只启动现有服务，分别设置 `TARA_EXPEDITIONS_DATA_DIR` 和 `TARA_MCP_EXPEDITIONS_DATA_DIR` 到同一激活版本目录。网页目录 API 为 `GET /api/v1/expeditions`，查询为 `POST /api/v1/expeditions/samples/query`。同一 `query` 对象可交给 MCP 的 `query_expedition_samples`。MCP 来源目录为 `tara://data/catalog`。后续页传上次返回的 `snapshot_id`；过期快照由 API 返回 409，MCP 返回工具错误，请从首屏重新查询。查询每页最多 100 条。

## 统计口径

- 样本身份为「航次 + 原始样本 ID」。记录可能是复样、分样或同一次采样事件的多个产物。站点账按航次独立去重。Pacific 带有效岛屿与站点代码的记录按两者组合归为岛礁站点，其余有有效 OA 代码的记录归为外海站。只有明确的单站代码计入站点数。
- 经度西界大于东界代表跨越 180 度。页面示例为东经 120 度到西经 145 度、南纬 30 度到北纬 40 度，筛选海水和浮游生物，以及完整深度区间位于 0–10 米内的记录。这是显式的演示窗口。航次日期、站位和目录覆盖不同，样本数仅描述样本记录。
- Oceans 深度取原始名义深度的数值或完整区间。Pacific 用采样事件报告的最小和最大水深，坐标和日期用事件起点。反向或不完整的深度区间保留其名义标签，标准化区间设为空。出版方的缺失占位符和未映射介质保留为空，缺失排除按其他已知条件未淘汰的记录计算，单项原因可以重叠。
- 同一查询可包含未接入航次，返回 `pending` 与空统计。已接入但没有匹配时返回零条。首版只交付样本目录与采样覆盖比较。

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

脚本从原始 TSV 独立核对汇总和两航次各自首页，验证网页登录、网页 API 与 MCP 的完整返回一致，并记录重复查询的本机耗时。 [Tara Coral 数据归档说明](https://www.ebi.ac.uk/about/news/technology-and-innovation/supporting-coral-conservation-through-open-science/)
