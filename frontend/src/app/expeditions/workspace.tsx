"use client";

import Link from "next/link";
import { type FormEvent, useEffect, useState } from "react";

import { LanguageToggle, useLanguage } from "@/components/language-provider";
import { ApiError, getExpeditionCatalog, queryExpeditionSamples } from "@/lib/api";
import {
  type ExpeditionCatalog,
  type ExpeditionId,
  type ExpeditionQuery,
  type ExpeditionResult,
  type ExpeditionSample,
  type SampleMedium,
} from "@/lib/expeditions";

import styles from "./workspace.module.css";

const titles: Record<ExpeditionId, string> = {
  tara_oceans: "Tara Oceans",
  tara_pacific: "Tara Pacific",
  tara_coral: "Tara Coral",
};

const mediaLabels: Record<SampleMedium, string> = {
  seawater: "海水",
  plankton: "浮游生物",
  coral: "珊瑚",
  sediment: "沉积物",
  other: "其他介质",
};

const blank = {
  west: "", south: "", east: "", north: "",
  depthMin: "", depthMax: "", dateFrom: "", dateTo: "",
};

const demo = {
  ...blank, west: "120", south: "-30", east: "-145", north: "40", depthMin: "0", depthMax: "10",
};
const demoSources: ExpeditionId[] = ["tara_oceans", "tara_pacific"];
const demoMedia: SampleMedium[] = ["seawater", "plankton"];
const coords = ["west", "south", "east", "north"] as const;

function toQuery(
  fields: typeof blank, expeditions: ExpeditionId[], media: SampleMedium[],
): ExpeditionQuery {
  const hasBounds = coords.some((key) => fields[key] !== "");
  if (hasBounds && coords.some((key) => fields[key] === "")) {
    throw new Error("请填写全部四个经纬度边界。");
  }
  return {
    expeditions,
    ...(media.length ? { media } : {}),
    ...(fields.dateFrom ? { date_from: fields.dateFrom } : {}),
    ...(fields.dateTo ? { date_to: fields.dateTo } : {}),
    ...(hasBounds ? { bbox: {
      west: Number(fields.west), south: Number(fields.south),
      east: Number(fields.east), north: Number(fields.north),
    } } : {}),
    ...(fields.depthMin !== "" ? { depth_min_m: Number(fields.depthMin) } : {}),
    ...(fields.depthMax !== "" ? { depth_max_m: Number(fields.depthMax) } : {}),
  };
}

function toggle<T>(values: T[], value: T): T[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

function depth(sample: ExpeditionSample) {
  if (sample.depth_min_m === null) return sample.depth_label ?? "—";
  return sample.depth_min_m === sample.depth_max_m
    ? String(sample.depth_min_m)
    : `${sample.depth_min_m}–${sample.depth_max_m}`;
}

export function ExpeditionWorkspace() {
  const { t, language } = useLanguage();
  const [catalog, setCatalog] = useState<ExpeditionCatalog>();
  const [catalogError, setCatalogError] = useState(false);
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState<ExpeditionId[]>([]);
  const [media, setMedia] = useState<SampleMedium[]>([]);
  const [fields, setFields] = useState(blank);
  const [request, setRequest] = useState<ExpeditionQuery>();
  const [result, setResult] = useState<ExpeditionResult>();
  const [queryError, setQueryError] = useState<string>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getExpeditionCatalog(controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setCatalog(data);
        setSelected(data.sources.filter(({ status }) => status === "ready").map(({ expedition }) => expedition));
      })
      .catch(() => { if (!controller.signal.aborted) setCatalogError(true); });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    queryExpeditionSamples(request, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult(data); })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 409) {
          setQueryError("数据版本已更新，请重新查询。");
        } else if (error instanceof ApiError && error.status === 422) {
          setQueryError("请检查日期、深度和经纬度范围。");
        } else {
          setQueryError("跨航次查询暂时不可用。");
        }
      })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [request]);

  function run(query: ExpeditionQuery) {
    setQueryError(undefined);
    setBusy(true);
    setRequest(query);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected.length) return;
    try {
      const query = toQuery(fields, selected, media);
      setResult(undefined);
      run(query);
    } catch (error) {
      setQueryError(error instanceof Error ? error.message : "请检查日期、深度和经纬度范围。");
    }
  }

  function applyDemo() {
    setFields(demo);
    setSelected(demoSources);
    setMedia(demoMedia);
    setResult(undefined);
    run(toQuery(demo, demoSources, demoMedia));
  }

  function page(offset: number) {
    if (!request || !result) return;
    run({ ...request, snapshot_id: result.snapshot_id, offset, limit: result.page.limit });
  }

  const canDemo = demoSources.every((id) =>
    catalog?.sources.some((source) => source.expedition === id && source.status === "ready"),
  );
  const formatCount = new Intl.NumberFormat(language === "zh" ? "zh-CN" : "en");
  const count = (value: number) => formatCount.format(value);

  return (
    <main className={styles.workspace}>
      <header className={styles.header}>
        <div>
          <Link href="/" className={styles.back}>{t("返回对话")}</Link>
          <h1>{t("跨航次数据")}</h1>
          <p>{t("按航次查询样本与站点，核对采样覆盖和原始来源。")}</p>
        </div>
        <LanguageToggle />
      </header>

      {catalogError && <div role="alert" className={styles.panel}>
        {t("无法读取航次数据目录。")}{" "}
        <button type="button" onClick={() => { setCatalogError(false); setReload(reload + 1); }}>
          {t("重试")}
        </button>
      </div>}
      {!catalog && !catalogError && <p role="status">{t("正在读取航次数据目录…")}</p>}

      {catalog && (
        <form className={styles.panel} onSubmit={submit}>
          <div className={styles.sectionHeader}>
            <h2>{t("样本筛选")}</h2>
            {canDemo && (
              <button type="button" onClick={applyDemo} disabled={busy}>
                {t("西部至中部太平洋示例")}
              </button>
            )}
          </div>
          <div className={styles.groups}>
            <fieldset>
              <legend>{t("航次")}</legend>
              <div className={styles.options}>
                {catalog.sources.map(({ expedition, status }) => (
                  <label key={expedition}>
                    <input
                      type="checkbox" checked={selected.includes(expedition)}
                      disabled={status !== "ready"}
                      onChange={() => setSelected(toggle(selected, expedition))}
                    />
                    {titles[expedition]}
                    {status === "pending" && <span className={styles.pending}>{t("待接入")}</span>}
                  </label>
                ))}
              </div>
            </fieldset>
            <fieldset>
              <legend>{t("样本介质（可选）")}</legend>
              <div className={styles.options}>
                {(Object.entries(mediaLabels) as [SampleMedium, string][]).map(([id, label]) => (
                  <label key={id}>
                    <input
                      type="checkbox" checked={media.includes(id)}
                      onChange={() => setMedia(toggle(media, id))}
                    />
                    {t(label)}
                  </label>
                ))}
              </div>
            </fieldset>
          </div>
          <div className={styles.fields}>
            {([
              ["west", "西界经度", -180, 180], ["east", "东界经度", -180, 180],
              ["south", "南界纬度", -90, 90], ["north", "北界纬度", -90, 90],
              ["depthMin", "最浅深度（米）", 0, undefined], ["depthMax", "最深深度（米）", 0, undefined],
            ] as const).map(([key, label, min, max]) => (
              <label key={key}>
                {t(label)}
                <input
                  type="number" value={fields[key]} min={min} max={max} step="any"
                  onChange={(event) => setFields({ ...fields, [key]: event.target.value })}
                />
              </label>
            ))}
            {([["dateFrom", "最早采样日期"], ["dateTo", "最晚采样日期"]] as const).map(([key, label]) => (
              <label key={key}>
                {t(label)}
                <input type="date" value={fields[key]}
                  onChange={(event) => setFields({ ...fields, [key]: event.target.value })}
                />
              </label>
            ))}
          </div>
          <p className={styles.note}>{t("深度筛选要求样本记录的完整深度范围落在所选区间内。")}</p>
          <button type="submit" className={styles.submit} disabled={busy || !selected.length}>{t("查询样本")}</button>
        </form>
      )}

      {busy && <p role="status">{t("正在查询样本…")}</p>}
      {queryError && <p role="alert" className={styles.error}>{t(queryError)}</p>}

      {result && (
        <div className={styles.results} aria-busy={busy}>
          <section className={styles.panel}>
            <div className={styles.sectionHeader}>
              <h2>{t("分航次比较")}</h2>
              <small>{t("数据版本")} <code>{result.snapshot_id}</code></small>
            </div>
            <div className={styles.summaryGrid}>
              {result.summaries.map((summary) => {
                const missing = summary.excluded_missing;
                return (
                  <article className={styles.summary} key={summary.expedition}>
                    <h3>{titles[summary.expedition]}</h3>
                    {summary.status === "pending" ? <p>{t("待接入")}</p> : (
                      <>
                        <dl>
                          <dt>{t("匹配样本记录")}</dt><dd>{count(summary.matched_samples ?? 0)}</dd>
                          <dt>{t("已知站点")}</dt><dd>{count(summary.known_stations ?? 0)}</dd>
                          <dt>{t("采样日期范围")}</dt>
                          <dd>{summary.date_from ? `${summary.date_from} – ${summary.date_to}` : "—"}</dd>
                          <dt>{t("因缺失排除的记录")}</dt><dd>{count(missing?.total ?? 0)}</dd>
                        </dl>
                        {missing && missing.total > 0 && <p className={styles.note}>{t(
                          "坐标 {0} · 深度 {1} · 介质 {2} · 日期 {3}（可能重叠）",
                          [missing.coordinates, missing.depth, missing.medium, missing.date],
                        )}</p>}
                        {summary.source && <a href={summary.source.reference_url} target="_blank" rel="noreferrer">
                          {t("数据来源")} · {summary.source.version}
                        </a>}
                      </>
                    )}
                  </article>
                );
              })}
            </div>
            <p className={styles.note}>{t("统计描述目录中的样本记录和站点覆盖。各航次的采样设计与样本收录范围有差异。")}</p>
          </section>

          <section className={styles.panel}>
            <div className={styles.sectionHeader}>
              <h2>{t("样本记录")}</h2>
              <span>{t("共 {0} 条样本记录", [count(result.page.total)])}</span>
            </div>
            {result.items.length ? (
              <div className={styles.tableScroll} tabIndex={0} aria-label={t("样本记录")}>
                <table>
                  <thead><tr>
                    {["航次", "原始样本 ID", "站点", "采样日期", "纬度", "经度", "深度（米）", "样本介质"].map(
                      (label) => <th key={label} scope="col">{t(label)}</th>,
                    )}
                  </tr></thead>
                  <tbody>{result.items.map((sample) => (
                    <tr key={JSON.stringify([sample.expedition, sample.sample_id])}>
                      <td>{titles[sample.expedition]}</td>
                      <td>{sample.sample_id}</td><td>{sample.station_id ?? "—"}</td>
                      <td>{sample.date ?? "—"}</td>
                      <td>{sample.latitude ?? "—"}</td><td>{sample.longitude ?? "—"}</td>
                      <td title={sample.depth_label ?? undefined}>{depth(sample)}</td>
                      <td title={sample.material_label ?? undefined}>
                        {sample.medium ? t(mediaLabels[sample.medium]) : sample.material_label ?? "—"}
                      </td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            ) : <p>{t("没有符合条件的样本。")}</p>}
            {result.page.total > result.page.limit && <div className={styles.pagination}>
              <button type="button" onClick={() => page(Math.max(0, result.page.offset - result.page.limit))}
                disabled={busy || result.page.offset === 0}>{t("上一页")}</button>
              <span>{count(result.page.offset + 1)}–{count(result.page.offset + result.items.length)}</span>
              <button type="button" onClick={() => page(result.page.offset + result.page.limit)}
                disabled={busy || result.page.offset + result.page.limit >= result.page.total}>{t("下一页")}</button>
            </div>}
          </section>
        </div>
      )}
    </main>
  );
}
