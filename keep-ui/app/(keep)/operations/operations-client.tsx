"use client";

import { useApi } from "@/shared/lib/hooks/useApi";
import {
  Badge,
  Card,
  Subtitle,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Title,
} from "@tremor/react";
import { useCallback, useEffect, useState } from "react";
import { useI18n } from "@/i18n/hooks/useI18n";
import { showErrorToast } from "@/shared/ui";

/**
 * 效能运营大盘（对标 Flashcat/FlashDuty 的「效能分析 / Insights」）。
 *
 * 数据来源：GET /analytics/summary?days=7|30|90
 * （X-Keep-Group-Id 由 useApi 自动注入，选中组后仅统计该组数据）
 */

type NoiseReduction = {
  raw_alerts: number;
  unique_alerts: number;
  incidents_count: number;
  dedup_saved: number;
  noise_reduction_rate: number;
  dedup_compression_rate: number;
  overall_reduction_rate: number;
};

type AnalyticsSummary = {
  days: number;
  noise_reduction?: NoiseReduction;
  alerts?: { total: number; unique_fingerprints: number };
  incidents?: {
    total: number;
    resolved: number;
    unresolved: number;
    avg_mttr_seconds: number;
  };
  oncall?: {
    total_notifications: number;
    acked: number;
    timed_out_unacked: number;
    ack_rate: number;
    avg_mtta_seconds: number;
    ack_timeout_minutes: number;
    by_schedule?: {
      schedule_name: string;
      total_notifications: number;
      acked: number;
      timed_out_unacked: number;
      ack_rate: number;
      avg_mtta_seconds: number;
    }[];
  };
  daily_trend?: {
    date: string;
    alerts_count: number;
    incidents_count: number;
    acked_count: number;
    mtta_seconds: number;
  }[];
  top_noisy_alerts?: { name: string; count: number; percentage: number }[];
  provider_distribution?: { provider_type: string; count: number; percentage: number }[];
};

type DaysOption = 7 | 30 | 90;
const DAYS_OPTIONS: DaysOption[] = [7, 30, 90];

function formatDurationSeconds(seconds: number | null | undefined, minutesLabel: string): string {
  if (seconds == null || seconds <= 0) return "-";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} ${minutesLabel}`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest > 0 ? `${hours}h ${rest}${minutesLabel.charAt(0)}` : `${hours}h`;
}

function KpiCard({
  label,
  value,
  hint,
  hintColor = "text-gray-500",
  testId,
}: {
  label: string;
  value: string | number;
  hint?: string;
  hintColor?: string;
  testId: string;
}) {
  return (
    <Card className="p-3" decoration="top" decorationColor="slate">
      <p className="text-xs text-gray-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold text-gray-900" data-testid={testId}>
        {value}
      </p>
      {hint && <p className={`mt-1 text-xs ${hintColor}`}>{hint}</p>}
    </Card>
  );
}

function FunnelStage({
  label,
  count,
  widthPercent,
  rateLabel,
  barColor,
  testId,
}: {
  label: string;
  count: number;
  widthPercent: number;
  rateLabel: string;
  barColor: string;
  testId: string;
}) {
  return (
    <div data-testid={testId} className="space-y-1">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-gray-700">{label}</span>
        <span className="text-gray-500">
          {count} · {rateLabel}
        </span>
      </div>
      <div className="h-4 w-full rounded-tremor-small bg-gray-200 dark:bg-gray-700">
        <div
          className={`h-4 rounded-tremor-small ${barColor}`}
          style={{ width: `${Math.max(2, Math.min(100, widthPercent))}%` }}
        />
      </div>
    </div>
  );
}

export default function OperationsClient() {
  const api = useApi();
  const { t } = useI18n();
  const [days, setDays] = useState<DaysOption>(7);
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(
    async (windowDays: DaysOption) => {
      setLoading(true);
      try {
        const data = await api.get(`/analytics/summary?days=${windowDays}`);
        setSummary(data);
      } catch (e) {
        showErrorToast(e);
      } finally {
        setLoading(false);
      }
    },
    [api]
  );

  useEffect(() => {
    if (api.isReady()) load(days);
  }, [api, load, days]);

  const noise = summary?.noise_reduction;
  const rawAlerts = noise?.raw_alerts ?? summary?.alerts?.total ?? 0;
  const uniqueAlerts = noise?.unique_alerts ?? summary?.alerts?.unique_fingerprints ?? 0;
  const incidentsCount = noise?.incidents_count ?? summary?.incidents?.total ?? 0;
  const dedupSavedPercent = noise?.dedup_compression_rate ?? 0;
  const overallReductionPercent = noise?.overall_reduction_rate ?? 0;
  const oncall = summary?.oncall;
  const maxTrendCount = Math.max(
    1,
    ...(summary?.daily_trend ?? []).map((d) => d.alerts_count)
  );

  return (
    <div className="space-y-4 p-1">
      <div className="flex items-start justify-between gap-2 flex-wrap">
        <div>
          <Title>{t("operations.title")}</Title>
          <Subtitle>{t("operations.subtitle")}</Subtitle>
        </div>
        <div className="flex items-center gap-1" data-testid="days-switcher">
          {DAYS_OPTIONS.map((d) => (
            <button
              key={d}
              type="button"
              data-testid={`days-btn-${d}`}
              className={`rounded-full px-3 py-1 text-xs font-medium ${
                days === d
                  ? "bg-orange-500 text-white"
                  : "bg-gray-100 text-gray-600 hover:bg-gray-200"
              }`}
              onClick={() => setDays(d)}
            >
              {t("operations.days", { days: d })}
            </button>
          ))}
        </div>
      </div>

      {loading && !summary ? (
        <Card>
          <p className="text-sm text-gray-500">{t("operations.loading")}</p>
        </Card>
      ) : !summary ? (
        <Card>
          <p className="text-sm text-gray-500">{t("operations.empty")}</p>
        </Card>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3" data-testid="kpi-cards">
            <KpiCard
              label={t("operations.kpiRawAlerts")}
              value={rawAlerts}
              testId="kpi-raw-alerts"
            />
            <KpiCard
              label={t("operations.kpiFingerprints")}
              value={uniqueAlerts}
              hint={t("operations.kpiDedupSaved", { percent: dedupSavedPercent })}
              hintColor="text-green-600"
              testId="kpi-fingerprints"
            />
            <KpiCard
              label={t("operations.kpiIncidents")}
              value={incidentsCount}
              hint={t("operations.kpiOverallReduction", { percent: overallReductionPercent })}
              hintColor="text-green-600"
              testId="kpi-incidents"
            />
            <KpiCard
              label={t("operations.kpiMttr")}
              value={formatDurationSeconds(summary.incidents?.avg_mttr_seconds, t("schedule.minutes"))}
              hint={`${t("operations.kpiResolved")}: ${summary.incidents?.resolved ?? 0} / ${summary.incidents?.total ?? 0}`}
              testId="kpi-mttr"
            />
            <KpiCard
              label={t("operations.kpiMtta")}
              value={formatDurationSeconds(oncall?.avg_mtta_seconds, t("schedule.minutes"))}
              hint={t("operations.kpiAckRate", { rate: oncall?.ack_rate ?? 0 })}
              testId="kpi-mtta"
            />
            <KpiCard
              label={t("operations.kpiBacklog")}
              value={oncall?.timed_out_unacked ?? 0}
              hint={t("operations.kpiBacklogHint", { minutes: oncall?.ack_timeout_minutes ?? 30 })}
              hintColor={(oncall?.timed_out_unacked ?? 0) > 0 ? "text-orange-600" : "text-gray-500"}
              testId="kpi-backlog"
            />
          </div>

          <Card className="space-y-3" data-testid="noise-funnel">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-gray-800">{t("operations.funnelTitle")}</p>
              <Badge color="orange" size="xs">
                {t("operations.funnelOverall", { percent: overallReductionPercent })}
              </Badge>
            </div>
            <FunnelStage
              label={t("operations.funnelRaw")}
              count={rawAlerts}
              widthPercent={100}
              rateLabel="100%"
              barColor="bg-gray-700 dark:bg-gray-500"
              testId="funnel-raw"
            />
            <FunnelStage
              label={t("operations.funnelFingerprints")}
              count={uniqueAlerts}
              widthPercent={rawAlerts > 0 ? (uniqueAlerts / rawAlerts) * 100 : 0}
              rateLabel={`-${dedupSavedPercent}%`}
              barColor="bg-gray-500 dark:bg-gray-400"
              testId="funnel-fingerprints"
            />
            <FunnelStage
              label={t("operations.funnelIncidents")}
              count={incidentsCount}
              widthPercent={rawAlerts > 0 ? (incidentsCount / rawAlerts) * 100 : 0}
              rateLabel={`-${overallReductionPercent}%`}
              barColor="bg-orange-500"
              testId="funnel-incidents"
            />
          </Card>

          <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
            <Card data-testid="schedule-ranking">
              <p className="text-sm font-medium text-gray-800 mb-2">{t("operations.rankingTitle")}</p>
              {(oncall?.by_schedule ?? []).length === 0 ? (
                <p className="text-xs text-gray-500">{t("operations.noData")}</p>
              ) : (
                <Table>
                  <TableHead>
                    <TableRow>
                      <TableHead>{t("operations.rankingSchedule")}</TableHead>
                      <TableHead>{t("operations.rankingNotifications")}</TableHead>
                      <TableHead>{t("operations.rankingAckRate")}</TableHead>
                      <TableHead>{t("operations.rankingMtta")}</TableHead>
                      <TableHead>{t("operations.rankingTimeout")}</TableHead>
                    </TableRow>
                  </TableHead>
                  <TableBody className="mt-0">
                    {(oncall?.by_schedule ?? []).map((row, idx) => (
                      <TableRow key={row.schedule_name}>
                        <TableCell>
                          <span className="font-medium text-gray-800">
                            {idx < 3 && <span className="mr-1 text-orange-500">#{idx + 1}</span>}
                            {row.schedule_name}
                          </span>
                        </TableCell>
                        <TableCell>{row.total_notifications}</TableCell>
                        <TableCell>
                          <span
                            className={
                              row.ack_rate >= 90
                                ? "text-green-600"
                                : row.ack_rate >= 60
                                ? "text-orange-500"
                                : "text-red-500"
                            }
                          >
                            {row.ack_rate}%
                          </span>
                        </TableCell>
                        <TableCell>
                          {formatDurationSeconds(row.avg_mtta_seconds, t("schedule.minutes"))}
                        </TableCell>
                        <TableCell>{row.timed_out_unacked}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </Card>

            <div className="space-y-3">
              <Card data-testid="top-noisy">
                <p className="text-sm font-medium text-gray-800 mb-2">{t("operations.noisyTitle")}</p>
                {(summary?.top_noisy_alerts ?? []).length === 0 ? (
                  <p className="text-xs text-gray-500">{t("operations.noData")}</p>
                ) : (
                  <Table>
                    <TableHead>
                      <TableRow>
                        <TableHead>{t("operations.noisyName")}</TableHead>
                        <TableHead>{t("operations.noisyCount")}</TableHead>
                        <TableHead>{t("operations.noisyShare")}</TableHead>
                      </TableRow>
                    </TableHead>
                    <TableBody className="mt-0">
                      {(summary?.top_noisy_alerts ?? []).map((row, idx) => (
                        <TableRow key={`${row.name}-${idx}`}>
                          <TableCell>
                            <span className="truncate block max-w-xs" title={row.name}>
                              {idx < 5 && <span className="mr-1 text-orange-500">#{idx + 1}</span>}
                              {row.name}
                            </span>
                          </TableCell>
                          <TableCell>{row.count}</TableCell>
                          <TableCell>{row.percentage}%</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </Card>

              <Card data-testid="provider-distribution">
                <p className="text-sm font-medium text-gray-800 mb-2">{t("operations.providerTitle")}</p>
                {(summary?.provider_distribution ?? []).length === 0 ? (
                  <p className="text-xs text-gray-500">{t("operations.noData")}</p>
                ) : (
                  <Table>
                    <TableHead>
                      <TableRow>
                        <TableHead>{t("operations.providerType")}</TableHead>
                        <TableHead>{t("operations.noisyCount")}</TableHead>
                        <TableHead>{t("operations.noisyShare")}</TableHead>
                      </TableRow>
                    </TableHead>
                    <TableBody className="mt-0">
                      {(summary?.provider_distribution ?? []).map((row) => (
                        <TableRow key={row.provider_type}>
                          <TableCell>{row.provider_type}</TableCell>
                          <TableCell>{row.count}</TableCell>
                          <TableCell>{row.percentage}%</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </Card>
            </div>
          </div>

          <Card data-testid="daily-trend">
            <p className="text-sm font-medium text-gray-800 mb-2">{t("operations.trendTitle")}</p>
            {(summary?.daily_trend ?? []).length === 0 ? (
              <p className="text-xs text-gray-500">{t("operations.noData")}</p>
            ) : (
              <Table>
                <TableHead>
                  <TableRow>
                    <TableHead>{t("operations.trendDate")}</TableHead>
                    <TableHead>{t("operations.trendAlerts")}</TableHead>
                    <TableHead>{t("operations.trendIncidents")}</TableHead>
                    <TableHead>{t("operations.trendAcked")}</TableHead>
                    <TableHead>{t("operations.trendMtta")}</TableHead>
                  </TableRow>
                </TableHead>
                <TableBody className="mt-0">
                  {(summary?.daily_trend ?? []).map((row) => (
                    <TableRow key={row.date}>
                      <TableCell>{row.date}</TableCell>
                      <TableCell>
                        <div className="flex items-center gap-2">
                          <span className="w-10 text-right">{row.alerts_count}</span>
                          <div className="h-2 w-24 rounded bg-gray-200 dark:bg-gray-700">
                            <div
                              className="h-2 rounded bg-orange-500"
                              style={{
                                width: `${Math.round((row.alerts_count / maxTrendCount) * 100)}%`,
                              }}
                            />
                          </div>
                        </div>
                      </TableCell>
                      <TableCell>{row.incidents_count}</TableCell>
                      <TableCell>{row.acked_count}</TableCell>
                      <TableCell>
                        {formatDurationSeconds(row.mtta_seconds, t("schedule.minutes"))}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
