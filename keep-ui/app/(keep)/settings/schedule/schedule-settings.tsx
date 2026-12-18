"use client";

import { useApi } from "@/shared/lib/hooks/useApi";
import { Badge, Button, Card, Subtitle, Switch, TextInput, Title } from "@tremor/react";
import { useCallback, useEffect, useState } from "react";
import { useI18n } from "@/i18n/hooks/useI18n";
import { showErrorToast } from "@/shared/ui";

type Member = {
  id?: number;
  name: string;
  phone?: string;
  email?: string;
  position: number;
};

type ScheduleOverride = {
  id: number;
  schedule_id: number;
  start_at: string | null;
  end_at: string | null;
  substitute_name: string;
  substitute_phone: string | null;
  substitute_email: string | null;
  override_type: string; // "swap" | "holiday"
  reason: string | null;
  created_by: string | null;
};

type EscalationLevel = {
  level: number;
  delay_minutes: number;
  target_type: string; // "rotation_next" | "member" | "all"
  target_name: string;
  target_phone: string;
  target_email: string;
};

type EscalationPolicy = {
  schedule_id: number;
  name: string;
  enabled: boolean;
  repeat_limit: number;
  levels: EscalationLevel[];
  exists: boolean;
};

type Schedule = {
  id: number;
  name: string;
  timezone: string;
  rotation_type: "daily" | "weekly";
  rotation_starts_at: string;
  current_oncall?: string;
  active_override?: ScheduleOverride | null;
  escalation_policy?: EscalationPolicy | null;
  members: Member[];
};

type AckStats = {
  schedule: string;
  days: number;
  total: number;
  claimed: number;
  claim_rate?: number | null;
  mtta_seconds?: number | null;
};

type AckWindow = "7" | "30";

type AckRecordItem = {
  alert_name: string;
  member: string;
  created_at: string;
  acked_at: string | null;
  acked: boolean;
  mtta_seconds: number | null;
};

type PreviewRotationItem = {
  date: string;
  member: string;
  is_override?: boolean;
  override_reason?: string | null;
};

const EMPTY_FORM = {
  id: 0,
  name: "",
  timezone: "Asia/Shanghai",
  rotation_type: "daily" as "daily" | "weekly",
  rotation_starts_at: new Date().toISOString().slice(0, 16),
  members: [{ name: "", phone: "", email: "", position: 0 }] as Member[],
};

const EMPTY_OVERRIDE_FORM = {
  start_at: new Date().toISOString().slice(0, 16),
  end_at: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString().slice(0, 16),
  substitute_name: "",
  substitute_phone: "",
  substitute_email: "",
  override_type: "swap",
  reason: "",
};

const DEFAULT_POLICY = (scheduleId: number): EscalationPolicy => ({
  schedule_id: scheduleId,
  name: "",
  enabled: true,
  repeat_limit: 3,
  levels: [
    {
      level: 1,
      delay_minutes: 10,
      target_type: "rotation_next",
      target_name: "",
      target_phone: "",
      target_email: "",
    },
  ],
  exists: false,
});

const fmtDateTime = (iso: string | null | undefined) =>
  iso ? iso.slice(0, 16).replace("T", " ") : "-";

export default function ScheduleSettings() {
  const api = useApi();
  const { t } = useI18n();
  const [schedules, setSchedules] = useState<Schedule[]>([]);
  const [ackStats, setAckStats] = useState<Record<string, Record<AckWindow, AckStats | null>>>({});
  const [statWindow, setStatWindow] = useState<AckWindow>("30");
  const [previews, setPreviews] = useState<Record<string, PreviewRotationItem[]>>({});
  const [recentAcks, setRecentAcks] = useState<Record<string, AckRecordItem[]>>({});
  const [copied, setCopied] = useState<string>("");
  const [calendarView, setCalendarView] = useState<"strip" | "month">("strip");
  const [monthOffset, setMonthOffset] = useState(0);
  const [form, setForm] = useState<typeof EMPTY_FORM>({ ...EMPTY_FORM });
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);

  // 调班 / 升级策略管理区（按值班组懒加载，保持列表页整洁）
  const [openPanels, setOpenPanels] = useState<Record<string, boolean>>({});
  const [overrides, setOverrides] = useState<Record<number, ScheduleOverride[]>>({});
  const [overrideForms, setOverrideForms] = useState<Record<number, typeof EMPTY_OVERRIDE_FORM>>({});
  const [savingOverride, setSavingOverride] = useState<number | null>(null);
  const [policies, setPolicies] = useState<Record<number, EscalationPolicy>>({});
  const [savingPolicy, setSavingPolicy] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api.get("/schedules");
      setSchedules(data.schedules ?? []);
      // 逐组拉取认领统计（7 天 + 30 天双窗口）
      for (const s of data.schedules ?? []) {
        for (const days of ["7", "30"] as AckWindow[]) {
          api
            .get(`/ack/stats?schedule=${encodeURIComponent(s.name)}&days=${days}`)
            .then((stats) =>
              setAckStats((prev) => ({
                ...prev,
                [s.name]: { ...(prev[s.name] ?? {}), [days]: stats },
              }))
            )
            .catch(() => {});
        }
        api
          .get(`/ack/recent?schedule=${encodeURIComponent(s.name)}&days=30&limit=5`)
          .then((d) => setRecentAcks((prev) => ({ ...prev, [s.name]: d.records ?? [] })))
          .catch(() => {});
        api
          .get(`/schedules/${s.id}/preview?days=31`)
          .then((p) =>
            setPreviews((prev) => ({
              ...prev,
              [s.name]: p.rotation?.map((r: PreviewRotationItem) => r) ?? [],
            }))
          )
          .catch(() => {});
      }
    } catch (e) {
      showErrorToast(e);
    }
  }, [api]);

  const loadOverrides = useCallback(
    async (scheduleId: number) => {
      try {
        const data = await api.get(`/schedules/${scheduleId}/overrides`);
        setOverrides((prev) => ({ ...prev, [scheduleId]: data.overrides ?? [] }));
      } catch (e) {
        showErrorToast(e);
      }
    },
    [api]
  );

  const loadPolicy = useCallback(
    async (scheduleId: number) => {
      try {
        const data = await api.get(`/schedules/${scheduleId}/escalation-policy`);
        const normalized: EscalationPolicy = {
          schedule_id: data.schedule_id ?? scheduleId,
          name: data.name ?? "",
          enabled: data.enabled ?? true,
          repeat_limit: data.repeat_limit ?? 3,
          levels: Array.isArray(data.levels) ? data.levels : [],
          exists: Boolean(data.exists),
        };
        setPolicies((prev) => ({ ...prev, [scheduleId]: normalized }));
      } catch (e) {
        showErrorToast(e);
      }
    },
    [api]
  );

  const togglePanel = (schedule: Schedule, panel: "overrides" | "policy") => {
    const key = `${schedule.id}:${panel}`;
    const next = !openPanels[key];
    setOpenPanels((prev) => ({ ...prev, [key]: next }));
    if (next && panel === "overrides") loadOverrides(schedule.id);
    if (next && panel === "policy") loadPolicy(schedule.id);
  };

  // 全部组 30 天 MTTA 汇总
  const summary = (() => {
    const total = schedules.reduce((acc, s) => acc + (ackStats[s.name]?.["30"]?.total ?? 0), 0);
    const claimed = schedules.reduce((acc, s) => acc + (ackStats[s.name]?.["30"]?.claimed ?? 0), 0);
    const withMtta = schedules
      .map((s) => ackStats[s.name]?.["30"]?.mtta_seconds)
      .filter((v): v is number => v != null);
    const avgMtta = withMtta.length
      ? Math.round(withMtta.reduce((a, b) => a + b, 0) / withMtta.length / 60)
      : null;
    return { total, claimed, avgMtta };
  })();

  useEffect(() => {
    if (api.isReady()) load();
  }, [api, load]);

  const save = async () => {
    if (!form.name.trim()) return;
    setSaving(true);
    const payload = {
      name: form.name.trim(),
      timezone: form.timezone,
      rotation_type: form.rotation_type,
      rotation_starts_at: new Date(form.rotation_starts_at).toISOString(),
      members: form.members.filter((m) => m.name.trim()),
    };
    try {
      if (editing && form.id) {
        await api.put(`/schedules/${form.id}`, payload);
      } else {
        await api.post("/schedules", payload);
      }
      setForm({ ...EMPTY_FORM });
      setEditing(false);
      await load();
    } catch (e) {
      showErrorToast(e);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (id: number) => {
    try {
      await api.delete(`/schedules/${id}`);
      await load();
    } catch (e) {
      showErrorToast(e);
    }
  };

  const edit = (s: Schedule) => {
    setEditing(true);
    setForm({
      id: s.id,
      name: s.name,
      timezone: s.timezone,
      rotation_type: s.rotation_type,
      rotation_starts_at: s.rotation_starts_at.slice(0, 16),
      members: s.members.length
        ? s.members.map((m) => ({ id: m.id, name: m.name, phone: m.phone ?? "", email: m.email ?? "", position: m.position }))
        : [{ name: "", phone: "", email: "", position: 0 }],
    });
  };

  const setMember = (idx: number, field: keyof Member, value: string) => {
    setForm((prev) => {
      const members = [...prev.members];
      members[idx] = { ...members[idx], [field]: value };
      return { ...prev, members };
    });
  };

  const overrideFormOf = (scheduleId: number) =>
    overrideForms[scheduleId] ?? { ...EMPTY_OVERRIDE_FORM };

  const setOverrideForm = (scheduleId: number, patch: Partial<typeof EMPTY_OVERRIDE_FORM>) => {
    setOverrideForms((prev) => ({
      ...prev,
      [scheduleId]: { ...overrideFormOf(scheduleId), ...patch },
    }));
  };

  const saveOverride = async (schedule: Schedule) => {
    const f = overrideFormOf(schedule.id);
    if (!f.substitute_name.trim()) return;
    setSavingOverride(schedule.id);
    try {
      await api.post(`/schedules/${schedule.id}/overrides`, {
        start_at: new Date(f.start_at).toISOString(),
        end_at: new Date(f.end_at).toISOString(),
        substitute_name: f.substitute_name.trim(),
        substitute_phone: f.substitute_phone || null,
        substitute_email: f.substitute_email || null,
        override_type: f.override_type,
        reason: f.reason || null,
      });
      setOverrideForms((prev) => ({ ...prev, [schedule.id]: { ...EMPTY_OVERRIDE_FORM } }));
      await loadOverrides(schedule.id);
      await load(); // 刷新 active_override 徽标
    } catch (e) {
      showErrorToast(e);
    } finally {
      setSavingOverride(null);
    }
  };

  const removeOverride = async (schedule: Schedule, overrideId: number) => {
    try {
      await api.delete(`/schedules/${schedule.id}/overrides/${overrideId}`);
      await loadOverrides(schedule.id);
      await load();
    } catch (e) {
      showErrorToast(e);
    }
  };

  const policyOf = (schedule: Schedule): EscalationPolicy => {
    const cached = policies[schedule.id];
    if (cached) return cached;
    const embedded = schedule.escalation_policy;
    if (embedded) {
      return {
        schedule_id: schedule.id,
        name: embedded.name ?? "",
        enabled: embedded.enabled ?? true,
        repeat_limit: embedded.repeat_limit ?? 3,
        levels: embedded.levels ?? [],
        exists: embedded.exists ?? false,
      };
    }
    return DEFAULT_POLICY(schedule.id);
  };

  const setPolicy = (scheduleId: number, patch: Partial<EscalationPolicy>) => {
    setPolicies((prev) => {
      const base = prev[scheduleId] ?? DEFAULT_POLICY(scheduleId);
      return { ...prev, [scheduleId]: { ...base, ...patch } };
    });
  };

  const setPolicyLevel = (scheduleId: number, idx: number, patch: Partial<EscalationLevel>) => {
    setPolicies((prev) => {
      const base = prev[scheduleId] ?? DEFAULT_POLICY(scheduleId);
      const levels = [...base.levels];
      levels[idx] = { ...levels[idx], ...patch };
      return { ...prev, [scheduleId]: { ...base, levels } };
    });
  };

  const savePolicy = async (schedule: Schedule) => {
    const p = policyOf(schedule);
    setSavingPolicy(schedule.id);
    try {
      await api.put(`/schedules/${schedule.id}/escalation-policy`, {
        name: p.name || "默认升级策略",
        enabled: p.enabled,
        repeat_limit: p.repeat_limit,
        levels: p.levels.map((l, idx) => ({
          level: idx + 1,
          delay_minutes: l.delay_minutes,
          target_type: l.target_type,
          target_name: l.target_name,
          target_phone: l.target_phone,
          target_email: l.target_email,
        })),
      });
      await loadPolicy(schedule.id);
      await load();
    } catch (e) {
      showErrorToast(e);
    } finally {
      setSavingPolicy(null);
    }
  };

  const overrideTypeLabel = (type: string) =>
    type === "holiday"
      ? t("schedule.overrideTypeHoliday")
      : t("schedule.overrideTypeSwap");

  return (
    <div className="space-y-4">
      <div>
        <Title>{t("schedule.title")}</Title>
        <Subtitle>{t("schedule.subtitle")}</Subtitle>
      </div>

      <div className="grid grid-cols-3 gap-3">
        <Card className="p-3">
          <p className="text-xs text-gray-500">{t("schedule.statNotifications")}</p>
          <p className="text-xl font-semibold">{summary.total}</p>
        </Card>
        <Card className="p-3">
          <p className="text-xs text-gray-500">{t("schedule.statClaimed")}</p>
          <p className="text-xl font-semibold">{summary.claimed}</p>
        </Card>
        <Card className="p-3">
          <p className="text-xs text-gray-500">{t("schedule.statMtta")}</p>
          <p className="text-xl font-semibold">
            {summary.avgMtta != null ? `${summary.avgMtta} ${t("schedule.minutes")}` : "-"}
          </p>
        </Card>
      </div>

      <Card>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <TextInput
            placeholder={t("schedule.namePlaceholder")}
            value={form.name}
            onChange={(e) => setForm((p) => ({ ...p, name: e.target.value }))}
          />
          <TextInput
            placeholder={t("schedule.timezonePlaceholder")}
            value={form.timezone}
            onChange={(e) => setForm((p) => ({ ...p, timezone: e.target.value }))}
          />
          <select
            className="rounded-md border-gray-300 bg-transparent text-tremor-default"
            value={form.rotation_type}
            onChange={(e) => setForm((p) => ({ ...p, rotation_type: e.target.value as "daily" | "weekly" }))}
          >
            <option value="daily">{t("schedule.daily")}</option>
            <option value="weekly">{t("schedule.weekly")}</option>
          </select>
          <input
            type="datetime-local"
            className="rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
            value={form.rotation_starts_at}
            onChange={(e) => setForm((p) => ({ ...p, rotation_starts_at: e.target.value }))}
          />
        </div>

        <div className="mt-3 space-y-2">
          {form.members.map((m, idx) => (
            <div key={idx} className="grid grid-cols-1 md:grid-cols-4 gap-2 items-center">
              <TextInput
                placeholder={t("schedule.memberName")}
                value={m.name}
                onChange={(e) => setMember(idx, "name", e.target.value)}
              />
              <TextInput
                placeholder={t("schedule.memberPhone")}
                value={m.phone}
                onChange={(e) => setMember(idx, "phone", e.target.value)}
              />
              <TextInput
                placeholder={t("schedule.memberEmail")}
                value={m.email}
                onChange={(e) => setMember(idx, "email", e.target.value)}
              />
              <Button
                variant="secondary"
                size="xs"
                onClick={() =>
                  setForm((p) => ({ ...p, members: p.members.filter((_, i) => i !== idx) }))
                }
              >
                {t("common.delete")}
              </Button>
            </div>
          ))}
          <Button
            variant="light"
            size="xs"
            onClick={() =>
              setForm((p) => ({
                ...p,
                members: [...p.members, { name: "", phone: "", email: "", position: p.members.length }],
              }))
            }
          >
            {t("schedule.addMember")}
          </Button>
        </div>

        <div className="mt-4 flex gap-2">
          <Button color="orange" loading={saving} onClick={save}>
            {editing ? t("common.actions.update") : t("common.actions.create")}
          </Button>
          {editing && (
            <Button
              variant="secondary"
              onClick={() => {
                setEditing(false);
                setForm({ ...EMPTY_FORM });
              }}
            >
              {t("common.actions.cancel")}
            </Button>
          )}
        </div>
      </Card>

      <Card>
        <Title>{t("schedule.listTitle")}</Title>
        <div className="mt-3 space-y-3">
          {schedules.length === 0 && (
            <p className="text-gray-500 text-sm">{t("schedule.empty")}</p>
          )}
          {schedules.map((s) => (
            <div key={s.id} className="border rounded-lg p-3 space-y-2" data-testid={`schedule-card-${s.id}`}>
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="font-medium">
                    {s.name}
                    {s.current_oncall && (
                      <span className="ml-2 inline-block rounded bg-green-100 px-2 py-0.5 text-xs text-green-700">
                        {t("schedule.currentOncall")}: {s.current_oncall}
                      </span>
                    )}
                    {s.active_override && (
                      <span
                        data-testid={`active-override-${s.id}`}
                        className="ml-2 inline-block rounded bg-orange-100 px-2 py-0.5 text-xs text-orange-700"
                      >
                        {t("schedule.activeOverride", {
                          name: s.active_override.substitute_name,
                          type: overrideTypeLabel(s.active_override.override_type),
                        })}
                      </span>
                    )}
                  </p>
                  <p className="text-xs text-gray-500">
                    {s.rotation_type === "daily" ? t("schedule.daily") : t("schedule.weekly")}
                    {" · "}
                    {s.timezone}
                    {" · "}
                    {s.members.map((m) => m.name).join(" → ")}
                  </p>
                  {(() => {
                    const st = ackStats[s.name]?.[statWindow];
                    if (!st) return null;
                    return (
                      <div className="mt-2 flex items-center gap-2 text-xs">
                        <select
                          className="rounded border-gray-300 bg-transparent text-xs"
                          value={statWindow}
                          onChange={(e) => setStatWindow(e.target.value as AckWindow)}
                        >
                          <option value="7">{t("schedule.last7Days")}</option>
                          <option value="30">{t("schedule.last30Days")}</option>
                        </select>
                        <span className="text-gray-500">
                          {t("schedule.ackStats", {
                            total: st.total,
                            claimed: st.claimed,
                            mtta: st.mtta_seconds != null
                              ? `${Math.round(st.mtta_seconds / 60)} ${t("schedule.minutes")}`
                              : "-",
                          })}
                        </span>
                      </div>
                    );
                  })()}
                  {recentAcks[s.name] && recentAcks[s.name]!.length > 0 && (
                    <div className="mt-2 border-t pt-2">
                      <p className="text-xs text-gray-500 mb-1">{t("schedule.recentClaims")}</p>
                      {recentAcks[s.name]!.slice(0, 5).map((r, i) => (
                        <div key={i} className="flex items-center justify-between text-xs py-0.5">
                          <span className="truncate text-gray-700">{r.alert_name || "-"}</span>
                          <span className={r.acked ? "text-green-600" : "text-orange-500"}>
                            {r.acked ? t("schedule.acked") : t("schedule.pending")}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                  {previews[s.name] && previews[s.name]!.length > 0 && (
                    <div className="mt-2">
                      <div className="flex items-center justify-between mb-1">
                        <p className="text-xs text-gray-500">{t("schedule.next7Days")}</p>
                        <div className="flex gap-1">
                          <Button size="xs" variant={calendarView === "strip" ? "primary" : "secondary"}
                            onClick={() => setCalendarView("strip")}>{t("schedule.viewStrip")}</Button>
                          <Button size="xs" variant={calendarView === "month" ? "primary" : "secondary"}
                            onClick={() => setCalendarView("month")}>{t("schedule.viewMonth")}</Button>
                        </div>
                      </div>
                      {calendarView === "strip" ? (
                        <div className="flex gap-1 overflow-x-auto pb-1">
                          {previews[s.name]!.slice(0, 14).map((p) => {
                            const isToday = p.date === new Date().toISOString().slice(0, 10);
                            const highlighted = p.is_override || isToday;
                            return (
                              <div
                                key={p.date}
                                title={p.is_override ? (p.override_reason ?? t("schedule.overrideMarked")) : undefined}
                                data-testid={`preview-${s.id}-${p.date}`}
                                className={`flex-shrink-0 rounded-md border px-2 py-1 text-center ${
                                  highlighted ? "border-orange-400 bg-orange-50" : "border-gray-200"
                                }`}
                              >
                                <p className={`text-xs font-medium ${highlighted ? "text-orange-600" : "text-gray-700"}`}>
                                  {p.date.slice(5)}
                                </p>
                                <p className="text-xs text-gray-500">
                                  {p.member || "-"}
                                  {p.is_override ? " *" : ""}
                                </p>
                              </div>
                            );
                          })}
                        </div>
                      ) : (
                        <MonthGrid
                          preview={previews[s.name]!}
                          monthOffset={monthOffset}
                          onPrev={() => setMonthOffset((v) => v - 1)}
                          onNext={() => setMonthOffset((v) => v + 1)}
                        />
                      )}
                    </div>
                  )}
                </div>
                <div className="flex flex-col gap-2 items-end flex-shrink-0">
                  <Button
                    size="xs"
                    variant="secondary"
                    onClick={() => {
                      const link = `${window.location.origin}/ack/${s.name}`;
                      navigator.clipboard.writeText(link);
                      setCopied(s.name);
                      setTimeout(() => setCopied(""), 1500);
                    }}
                  >
                    {copied === s.name ? t("schedule.copied") : t("schedule.copyClaimLink")}
                  </Button>
                  <div className="flex gap-2">
                    <Button size="xs" variant="secondary" onClick={() => edit(s)}>
                      {t("common.actions.edit")}
                    </Button>
                    <Button size="xs" variant="secondary" color="red" onClick={() => remove(s.id)}>
                      {t("common.delete")}
                    </Button>
                  </div>
                </div>
              </div>

              <div className="flex gap-2 border-t pt-2">
                <Button
                  size="xs"
                  variant="secondary"
                  data-testid={`toggle-overrides-${s.id}`}
                  onClick={() => togglePanel(s, "overrides")}
                >
                  {t("schedule.overridePanelTitle")}
                  {(overrides[s.id]?.length ?? 0) > 0 ? ` (${overrides[s.id]!.length})` : ""}
                </Button>
                <Button
                  size="xs"
                  variant="secondary"
                  data-testid={`toggle-policy-${s.id}`}
                  onClick={() => togglePanel(s, "policy")}
                >
                  {t("schedule.escalationPanelTitle")}
                </Button>
              </div>

              {openPanels[`${s.id}:overrides`] && (
                <div className="border-t pt-2 space-y-2" data-testid={`overrides-panel-${s.id}`}>
                  <p className="text-xs font-medium text-gray-600">{t("schedule.overridePanelSubtitle")}</p>
                  <div className="space-y-1" data-testid={`overrides-list-${s.id}`}>
                    {(overrides[s.id] ?? []).length === 0 && (
                      <p className="text-xs text-gray-500">{t("schedule.overrideEmpty")}</p>
                    )}
                    {(overrides[s.id] ?? []).map((ov) => (
                      <div
                        key={ov.id}
                        data-testid={`override-item-${ov.id}`}
                        className="flex items-center justify-between gap-2 rounded border border-gray-200 px-2 py-1 text-xs"
                      >
                        <div className="min-w-0">
                          <span className="font-medium text-gray-800">{ov.substitute_name}</span>
                          <Badge size="xs" color={ov.override_type === "holiday" ? "orange" : "gray"} className="ml-2">
                            {overrideTypeLabel(ov.override_type)}
                          </Badge>
                          <span className="ml-2 text-gray-600">
                            {fmtDateTime(ov.start_at)} ~ {fmtDateTime(ov.end_at)}
                          </span>
                          {ov.reason && <span className="ml-2 text-gray-500">({ov.reason})</span>}
                        </div>
                        <Button
                          size="xs"
                          variant="secondary"
                          color="red"
                          onClick={() => removeOverride(s, ov.id)}
                        >
                          {t("common.delete")}
                        </Button>
                      </div>
                    ))}
                  </div>
                  {(() => {
                    const f = overrideFormOf(s.id);
                    return (
                      <div className="rounded border border-dashed border-gray-300 p-2 space-y-2" data-testid={`override-form-${s.id}`}>
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                          <input
                            type="datetime-local"
                            aria-label={t("schedule.overrideStart")}
                            className="rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
                            value={f.start_at}
                            onChange={(e) => setOverrideForm(s.id, { start_at: e.target.value })}
                          />
                          <input
                            type="datetime-local"
                            aria-label={t("schedule.overrideEnd")}
                            className="rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
                            value={f.end_at}
                            onChange={(e) => setOverrideForm(s.id, { end_at: e.target.value })}
                          />
                          <select
                            aria-label={t("schedule.overrideType")}
                            className="rounded-md border-gray-300 bg-transparent text-tremor-default"
                            value={f.override_type}
                            onChange={(e) => setOverrideForm(s.id, { override_type: e.target.value })}
                          >
                            <option value="swap">{t("schedule.overrideTypeSwap")}</option>
                            <option value="holiday">{t("schedule.overrideTypeHoliday")}</option>
                          </select>
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                          <TextInput
                            placeholder={t("schedule.overrideSubstituteName")}
                            value={f.substitute_name}
                            onChange={(e) => setOverrideForm(s.id, { substitute_name: e.target.value })}
                          />
                          <TextInput
                            placeholder={t("schedule.overrideSubstitutePhone")}
                            value={f.substitute_phone}
                            onChange={(e) => setOverrideForm(s.id, { substitute_phone: e.target.value })}
                          />
                          <TextInput
                            placeholder={t("schedule.overrideSubstituteEmail")}
                            value={f.substitute_email}
                            onChange={(e) => setOverrideForm(s.id, { substitute_email: e.target.value })}
                          />
                        </div>
                        <div className="flex gap-2 items-center">
                          <TextInput
                            className="flex-1"
                            placeholder={t("schedule.overrideReason")}
                            value={f.reason}
                            onChange={(e) => setOverrideForm(s.id, { reason: e.target.value })}
                          />
                          <Button
                            size="xs"
                            color="orange"
                            loading={savingOverride === s.id}
                            onClick={() => saveOverride(s)}
                          >
                            {t("schedule.overrideAdd")}
                          </Button>
                        </div>
                      </div>
                    );
                  })()}
                </div>
              )}

              {openPanels[`${s.id}:policy`] && (
                <div className="border-t pt-2 space-y-2" data-testid={`policy-panel-${s.id}`}>
                  <p className="text-xs font-medium text-gray-600">{t("schedule.escalationPanelSubtitle")}</p>
                  {(() => {
                    const p = policyOf(s);
                    return (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-4 text-xs">
                          <label className="flex items-center gap-2">
                            <Switch
                              checked={p.enabled}
                              onChange={(v) => setPolicy(s.id, { enabled: v })}
                            />
                            <span className="text-gray-700">{t("schedule.escalationEnabled")}</span>
                          </label>
                          <label className="flex items-center gap-2">
                            <span className="text-gray-700">{t("schedule.escalationRepeatLimit")}</span>
                            <input
                              type="number"
                              min={1}
                              className="w-16 rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
                              value={p.repeat_limit}
                              onChange={(e) =>
                                setPolicy(s.id, { repeat_limit: Math.max(1, Number(e.target.value) || 1) })
                              }
                            />
                          </label>
                        </div>
                        <div className="space-y-2" data-testid={`escalation-levels-${s.id}`}>
                          {p.levels.length === 0 && (
                            <p className="text-xs text-gray-500">{t("schedule.escalationEmpty")}</p>
                          )}
                          {p.levels.map((l, idx) => (
                            <div
                              key={idx}
                              data-testid={`escalation-level-${s.id}-${idx}`}
                              className="grid grid-cols-1 md:grid-cols-5 gap-2 items-center rounded border border-gray-200 p-2"
                            >
                              <span className="text-xs font-medium text-gray-700">
                                {t("schedule.escalationLevel", { level: idx + 1 })}
                              </span>
                              <label className="flex items-center gap-1 text-xs">
                                <span className="text-gray-500">{t("schedule.escalationDelay")}</span>
                                <input
                                  type="number"
                                  min={0}
                                  aria-label={t("schedule.escalationDelay")}
                                  className="w-16 rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
                                  value={l.delay_minutes}
                                  onChange={(e) =>
                                    setPolicyLevel(s.id, idx, {
                                      delay_minutes: Math.max(0, Number(e.target.value) || 0),
                                    })
                                  }
                                />
                              </label>
                              <select
                                aria-label={t("schedule.escalationTargetType")}
                                className="rounded-md border-gray-300 bg-transparent text-tremor-default"
                                value={l.target_type}
                                onChange={(e) => setPolicyLevel(s.id, idx, { target_type: e.target.value })}
                              >
                                <option value="rotation_next">{t("schedule.escalationTargetRotationNext")}</option>
                                <option value="member">{t("schedule.escalationTargetMember")}</option>
                                <option value="all">{t("schedule.escalationTargetAll")}</option>
                              </select>
                              {l.target_type === "member" ? (
                                <div className="grid grid-cols-1 md:grid-cols-3 gap-2 md:col-span-2">
                                  <TextInput
                                    placeholder={t("schedule.memberName")}
                                    value={l.target_name}
                                    onChange={(e) => setPolicyLevel(s.id, idx, { target_name: e.target.value })}
                                  />
                                  <TextInput
                                    placeholder={t("schedule.memberPhone")}
                                    value={l.target_phone}
                                    onChange={(e) => setPolicyLevel(s.id, idx, { target_phone: e.target.value })}
                                  />
                                  <TextInput
                                    placeholder={t("schedule.memberEmail")}
                                    value={l.target_email}
                                    onChange={(e) => setPolicyLevel(s.id, idx, { target_email: e.target.value })}
                                  />
                                </div>
                              ) : (
                                <span className="hidden md:block md:col-span-2 text-xs text-gray-400">
                                  {l.target_type === "all"
                                    ? t("schedule.escalationTargetAllHint")
                                    : t("schedule.escalationTargetRotationNextHint")}
                                </span>
                              )}
                              <Button
                                size="xs"
                                variant="secondary"
                                color="red"
                                onClick={() =>
                                  setPolicy(s.id, {
                                    levels: p.levels.filter((_, i) => i !== idx),
                                  })
                                }
                              >
                                {t("common.delete")}
                              </Button>
                            </div>
                          ))}
                        </div>
                        <div className="flex gap-2">
                          <Button
                            size="xs"
                            variant="light"
                            onClick={() =>
                              setPolicy(s.id, {
                                levels: [
                                  ...p.levels,
                                  {
                                    level: p.levels.length + 1,
                                    delay_minutes: 10,
                                    target_type: "rotation_next",
                                    target_name: "",
                                    target_phone: "",
                                    target_email: "",
                                  },
                                ],
                              })
                            }
                          >
                            {t("schedule.escalationAddLevel")}
                          </Button>
                          <Button
                            size="xs"
                            color="orange"
                            loading={savingPolicy === s.id}
                            onClick={() => savePolicy(s)}
                          >
                            {t("schedule.escalationSave")}
                          </Button>
                        </div>
                      </div>
                    );
                  })()}
                </div>
              )}
            </div>
          ))}
        </div>
      </Card>
    </div>
  );
}


function MonthGrid({
  preview,
  monthOffset,
  onPrev,
  onNext,
}: {
  preview: PreviewRotationItem[];
  monthOffset: number;
  onPrev: () => void;
  onNext: () => void;
}) {
  const byDate: Record<string, PreviewRotationItem> = {};
  for (const p of preview) byDate[p.date] = p;

  const base = new Date();
  base.setDate(1);
  base.setMonth(base.getMonth() + monthOffset);
  const year = base.getFullYear();
  const month = base.getMonth();
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const firstDow = new Date(year, month, 1).getDay(); // 0=周日
  const todayStr = new Date().toISOString().slice(0, 10);

  const cells: ({ date: string; item: PreviewRotationItem | undefined; inMonth: boolean } | null)[] = [];
  for (let i = 0; i < firstDow; i++) cells.push(null);
  for (let d = 1; d <= daysInMonth; d++) {
    const date = `${year}-${String(month + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    cells.push({ date, item: byDate[date], inMonth: true });
  }

  const monthLabel = `${year}-${String(month + 1).padStart(2, "0")}`;
  const dows = ["日", "一", "二", "三", "四", "五", "六"];

  return (
    <div>
      <div className="flex items-center justify-between mb-1">
        <Button size="xs" variant="secondary" onClick={onPrev}>‹</Button>
        <p className="text-xs font-medium text-gray-700">{monthLabel}</p>
        <Button size="xs" variant="secondary" onClick={onNext}>›</Button>
      </div>
      <div className="grid grid-cols-7 gap-1">
        {dows.map((d) => (
          <p key={d} className="text-xs text-gray-400 text-center">{d}</p>
        ))}
        {cells.map((c, i) =>
          c === null ? (
            <div key={`e${i}`} />
          ) : (
            <div
              key={c.date}
              title={
                c.item?.is_override
                  ? (c.item.override_reason ?? "*")
                  : undefined
              }
              className={`rounded border px-1 py-1 text-center ${
                c.item?.is_override || c.date === todayStr
                  ? "border-orange-400 bg-orange-50"
                  : "border-gray-200"
              }`}
            >
              <p className="text-xs text-gray-500">{c.date.slice(8)}</p>
              <p
                className={`text-xs truncate ${c.item?.is_override ? "text-orange-600 font-medium" : ""}`}
                title={c.item?.member}
              >
                {(c.item?.member || "-") + (c.item?.is_override ? " *" : "")}
              </p>
            </div>
          )
        )}
      </div>
    </div>
  );
}
