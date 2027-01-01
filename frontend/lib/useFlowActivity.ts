"use client";
/** 数据流页用：正在跑的后台任务（Zotero 同步、导入、重建索引、建图、Notion 同步），画布据此让对应的河道流得更快。 */
import { useEffect, useState } from "react";
import type { FlowActivity } from "@/components/flow/flowStatus";
import {
  getActiveBuildJob,
  getActiveIngestJob,
  getActiveMilvusBuildJob,
  getActiveNotionSyncJob,
  getActiveZoteroSyncJob,
} from "./api";

const POLL_MS = 3_000;
const SOURCES: Array<[FlowActivity, () => Promise<{ status?: string } | null>]> = [
  ["zotero", getActiveZoteroSyncJob],
  ["ingest", getActiveIngestJob],
  ["index", getActiveMilvusBuildJob],
  ["graph", getActiveBuildJob],
  ["notion", getActiveNotionSyncJob],
];

const NONE: ReadonlySet<FlowActivity> = new Set();

export function useFlowActivity(): ReadonlySet<FlowActivity> {
  const [active, setActive] = useState<ReadonlySet<FlowActivity>>(NONE);
  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      const jobs = await Promise.all(SOURCES.map(([, get]) => get().catch(() => null)));
      if (!alive) return;
      const next = SOURCES.filter((_, i) => jobs[i]?.status === "running").map(([name]) => name);
      setActive((prev) => (prev.size === next.length && next.every((n) => prev.has(n)) ? prev : new Set(next)));
      timer = window.setTimeout(poll, POLL_MS);
    };
    void poll();
    return () => { alive = false; window.clearTimeout(timer); };
  }, []);
  return active;
}
