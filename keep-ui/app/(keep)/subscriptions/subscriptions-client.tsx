"use client";

import { useApi } from "@/shared/lib/hooks/useApi";
import { Badge, Button, Card, Subtitle, Switch, TextInput, Title } from "@tremor/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useI18n } from "@/i18n/hooks/useI18n";
import { showErrorToast, showSuccessToast } from "@/shared/ui";

/**
 * 个人告警订阅（对标 Flashcat/FlashDuty 的「个人订阅通知」）。
 *
 * 与后端 keep/api/routes/subscriptions.py 的 REST 契约：
 * - GET    /subscriptions[?all_users=true]  -> 裸数组（容错兼容 {"subscriptions": [...]} 旧形状）
 * - POST   /subscriptions                   -> 创建（provider_name/at_mobiles/at_emails 均为字符串）
 * - PUT    /subscriptions/{id}             -> 更新
 * - POST   /subscriptions/{id}/toggle      -> 启停切换
 * - DELETE /subscriptions/{id}             -> 删除
 * - POST   /subscriptions/validate-cel     -> {"valid": bool, "error"?: string}
 * - GET    /providers                      -> {"providers": [...], "installed_providers": [...], ...}
 *   （实例下拉取 installed_providers；details.name 为实例名，对应后端 Provider.name）
 */

type Subscription = {
  id: number;
  tenant_id: string;
  user_email: string;
  name: string;
  cel: string;
  channel: string; // dingtalk | wecom | feishu | webhook
  provider_name: string | null;
  at_mobiles: string[] | string | null;
  at_emails: string[] | string | null;
  quiet_hours_start: string | null;
  quiet_hours_end: string | null;
  enabled: boolean;
};

type ProviderInstance = {
  id: string;
  type: string;
  installed?: boolean;
  display_name?: string;
  // installed_providers 的 details 含实例名（对应后端 Provider.name），匹配键即 provider_name
  details?: { name?: string } | null;
};

type SubscriptionForm = {
  id: number | null;
  name: string;
  cel: string;
  channel: string;
  provider_name: string;
  at_mobiles: string;
  at_emails: string;
  quiet_hours_start: string;
  quiet_hours_end: string;
  enabled: boolean;
};

const NOTIFY_PROVIDER_TYPES = ["dingtalk", "wecom", "feishu", "webhook"];

const PRESETS: { key: string; cel: string }[] = [
  { key: "subscriptions.presetCritical", cel: "severity >= 'critical'" },
  { key: "subscriptions.presetFiring", cel: "status == 'firing'" },
  { key: "subscriptions.presetLast24h", cel: "event.lastReceived >= now() - duration('24h')" },
];

const EMPTY_FORM: SubscriptionForm = {
  id: null,
  name: "",
  cel: "",
  channel: "dingtalk",
  provider_name: "",
  at_mobiles: "",
  at_emails: "",
  quiet_hours_start: "",
  quiet_hours_end: "",
  enabled: true,
};

function normalizeAtList(value: string[] | string | null | undefined): string {
  if (value == null) return "";
  return Array.isArray(value) ? value.join(",") : String(value);
}

/** 实例名：对应后端 Provider.name（details.name），兜底 display_name / id。 */
function getInstanceName(p: ProviderInstance): string {
  return p.details?.name ?? p.display_name ?? p.id;
}

/** 后端契约：at_mobiles / at_emails 是逗号分隔字符串（空输入发 "" 而非数组）。 */
function splitToCsv(value: string, separators: RegExp = /[,，\s]+/): string {
  return value
    .split(separators)
    .map((item) => item.trim())
    .filter(Boolean)
    .join(",");
}

export default function SubscriptionsClient() {
  const api = useApi();
  const { t } = useI18n();
  const [subscriptions, setSubscriptions] = useState<Subscription[]>([]);
  const [providers, setProviders] = useState<ProviderInstance[]>([]);
  const [loading, setLoading] = useState(true);
  const [viewAll, setViewAll] = useState(false);
  const [form, setForm] = useState<SubscriptionForm>({ ...EMPTY_FORM });
  const [showForm, setShowForm] = useState(false);
  const [saving, setSaving] = useState(false);
  const [celChecking, setCelChecking] = useState(false);
  const [celResult, setCelResult] = useState<{ valid: boolean; error?: string } | null>(null);

  const notifyProviders = useMemo(
    () =>
      (providers ?? []).filter(
        (p) => NOTIFY_PROVIDER_TYPES.includes(p.type) && p.installed !== false
      ),
    [providers]
  );

  // 当前渠道（channel = provider type）的实例下拉：value 为实例名（details.name），
  // 与后端 _find_provider_row 的 Provider.name 匹配键对齐。
  const providerSelectOptions = useMemo(() => {
    const options = notifyProviders
      .filter((p) => p.type === form.channel)
      .map((p) => {
        const instanceName = getInstanceName(p);
        return { value: instanceName, label: `${instanceName} (${p.type})` };
      });
    // 编辑回填的实例名若已不在当前渠道已安装列表（如被卸载），保留原值避免静默丢失
    if (
      form.id != null &&
      form.provider_name &&
      !options.some((o) => o.value === form.provider_name)
    ) {
      options.push({ value: form.provider_name, label: form.provider_name });
    }
    return options;
  }, [notifyProviders, form.channel, form.id, form.provider_name]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      // 管理员可切换查看全部/仅自己（后端参数名为 all_users）
      const res = await api.get(
        viewAll ? "/subscriptions?all_users=true" : "/subscriptions"
      );
      // 容错兼容 {"subscriptions": [...], "total": N} 与裸数组两种返回
      setSubscriptions(Array.isArray(res) ? res : res?.subscriptions ?? []);
    } catch (e) {
      showErrorToast(e);
    } finally {
      setLoading(false);
    }
  }, [api, viewAll]);

  const loadProviders = useCallback(async () => {
    try {
      // GET /providers 返回 {providers, installed_providers, linked_providers, ...}；
      // 实例下拉只关心已安装实例（installed_providers）
      const res = await api.get("/providers");
      const list = Array.isArray(res) ? res : res?.installed_providers ?? [];
      setProviders(list as ProviderInstance[]);
    } catch {
      // provider 列表失败不阻断订阅页
    }
  }, [api]);

  useEffect(() => {
    if (api.isReady()) {
      load();
      loadProviders();
    }
  }, [api, load, loadProviders]);

  const validateCel = async () => {
    if (!form.cel.trim()) return;
    setCelChecking(true);
    setCelResult(null);
    try {
      const res = await api.post("/subscriptions/validate-cel", { cel: form.cel.trim() });
      setCelResult({
        valid: Boolean(res?.valid),
        error: res?.error,
      });
    } catch (e: any) {
      setCelResult({ valid: false, error: e?.response?.data?.detail || e?.message });
    } finally {
      setCelChecking(false);
    }
  };

  const save = async () => {
    if (!form.name.trim() || !form.cel.trim()) return;
    setSaving(true);
    const payload = {
      name: form.name.trim(),
      cel: form.cel.trim(),
      channel: form.channel,
      // 后端契约：provider_name 为字符串实例名；"" 表示自动匹配该渠道首个已安装实例
      provider_name: form.provider_name,
      // 后端契约：at_mobiles / at_emails 为逗号分隔字符串，留空发 "" 而非 []
      at_mobiles: splitToCsv(form.at_mobiles),
      at_emails: splitToCsv(form.at_emails, /[,，;；\s]+/),
      quiet_hours_start: form.quiet_hours_start || null,
      quiet_hours_end: form.quiet_hours_end || null,
      enabled: form.enabled,
    };
    try {
      if (form.id != null) {
        await api.put(`/subscriptions/${form.id}`, payload);
      } else {
        await api.post("/subscriptions", payload);
      }
      showSuccessToast(t("subscriptions.saved"));
      setForm({ ...EMPTY_FORM });
      setShowForm(false);
      await load();
    } catch (e) {
      showErrorToast(e);
    } finally {
      setSaving(false);
    }
  };

  const toggle = async (sub: Subscription) => {
    try {
      await api.post(`/subscriptions/${sub.id}/toggle`);
      await load();
    } catch (e) {
      showErrorToast(e);
    }
  };

  const remove = async (sub: Subscription) => {
    try {
      await api.delete(`/subscriptions/${sub.id}`);
      await load();
    } catch (e) {
      showErrorToast(e);
    }
  };

  const edit = (sub: Subscription) => {
    setForm({
      id: sub.id,
      name: sub.name,
      cel: sub.cel,
      channel: sub.channel,
      provider_name: sub.provider_name ?? "",
      at_mobiles: normalizeAtList(sub.at_mobiles),
      at_emails: normalizeAtList(sub.at_emails),
      quiet_hours_start: sub.quiet_hours_start ?? "",
      quiet_hours_end: sub.quiet_hours_end ?? "",
      enabled: sub.enabled,
    });
    setCelResult(null);
    setShowForm(true);
  };

  const channelOptions = NOTIFY_PROVIDER_TYPES.map((c) => ({
    value: c,
    label: t(`subscriptions.channel.${c}`),
  }));

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-2 flex-wrap">
        <div>
          <Title>{t("subscriptions.title")}</Title>
          <Subtitle>{t("subscriptions.subtitle")}</Subtitle>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-gray-600" data-testid="view-all-toggle">
            <Switch checked={viewAll} onChange={setViewAll} />
            {t("subscriptions.viewAll")}
          </label>
          <Button
            color="orange"
            size="xs"
            onClick={() => {
              setForm({ ...EMPTY_FORM });
              setCelResult(null);
              setShowForm((v) => !v);
            }}
            data-testid="create-subscription-btn"
          >
            {t("subscriptions.create")}
          </Button>
        </div>
      </div>

      {showForm && (
        <Card data-testid="subscription-form" className="space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <TextInput
              placeholder={t("subscriptions.namePlaceholder")}
              value={form.name}
              onChange={(e) => setForm((p) => ({ ...p, name: e.target.value }))}
              data-testid="subscription-name-input"
            />
            <select
              aria-label={t("subscriptions.channelLabel")}
              className="rounded-md border-gray-300 bg-transparent text-tremor-default"
              value={form.channel}
              onChange={(e) =>
                // 渠道切换后原实例名不再适用（provider_name 按 type 匹配），重置为自动匹配
                setForm((p) => ({ ...p, channel: e.target.value, provider_name: "" }))
              }
            >
              {channelOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <TextInput
                className="flex-1"
                placeholder={t("subscriptions.celPlaceholder")}
                value={form.cel}
                onChange={(e) => {
                  setForm((p) => ({ ...p, cel: e.target.value }));
                  setCelResult(null);
                }}
                data-testid="subscription-cel-input"
              />
              <Button
                size="xs"
                variant="secondary"
                loading={celChecking}
                onClick={validateCel}
                data-testid="validate-cel-btn"
              >
                {t("subscriptions.validateCel")}
              </Button>
            </div>
            <div className="flex flex-wrap gap-1">
              {PRESETS.map((p) => (
                <button
                  key={p.key}
                  type="button"
                  className="rounded-full border border-gray-300 px-2 py-0.5 text-xs text-gray-600 hover:border-orange-300 hover:text-orange-500"
                  onClick={() => setForm((prev) => ({ ...prev, cel: p.cel }))}
                >
                  {t(p.key)}
                </button>
              ))}
            </div>
            {celResult && (
              <p
                data-testid="cel-validation-result"
                className={`text-xs ${celResult.valid ? "text-green-600" : "text-red-500"}`}
              >
                {celResult.valid
                  ? t("subscriptions.celValid")
                  : `${t("subscriptions.celInvalid")}${celResult.error ? `: ${celResult.error}` : ""}`}
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <select
              aria-label={t("subscriptions.providerLabel")}
              className="rounded-md border-gray-300 bg-transparent text-tremor-default"
              value={form.provider_name}
              onChange={(e) => setForm((p) => ({ ...p, provider_name: e.target.value }))}
            >
              <option value="">{t("subscriptions.providerAuto")}</option>
              {providerSelectOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
            <TextInput
              placeholder={t("subscriptions.atMobilesPlaceholder")}
              value={form.at_mobiles}
              onChange={(e) => setForm((p) => ({ ...p, at_mobiles: e.target.value }))}
            />
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <TextInput
              placeholder={t("subscriptions.atEmailsPlaceholder")}
              value={form.at_emails}
              onChange={(e) => setForm((p) => ({ ...p, at_emails: e.target.value }))}
            />
            <input
              type="time"
              aria-label={t("subscriptions.quietHoursStart")}
              className="rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
              value={form.quiet_hours_start}
              onChange={(e) => setForm((p) => ({ ...p, quiet_hours_start: e.target.value }))}
            />
            <input
              type="time"
              aria-label={t("subscriptions.quietHoursEnd")}
              className="rounded-md border-gray-300 bg-transparent text-tremor-default shadow-tremor-input"
              value={form.quiet_hours_end}
              onChange={(e) => setForm((p) => ({ ...p, quiet_hours_end: e.target.value }))}
            />
          </div>

          <div className="flex items-center gap-4">
            <label className="flex items-center gap-2 text-xs text-gray-600">
              <Switch checked={form.enabled} onChange={(v) => setForm((p) => ({ ...p, enabled: v }))} />
              {t("subscriptions.enabled")}
            </label>
            <div className="flex-1" />
            <Button variant="secondary" size="xs" onClick={() => setShowForm(false)}>
              {t("common.actions.cancel")}
            </Button>
            <Button color="orange" size="xs" loading={saving} onClick={save} data-testid="save-subscription-btn">
              {form.id != null ? t("common.actions.update") : t("common.actions.create")}
            </Button>
          </div>
        </Card>
      )}

      <Card>
        {loading ? (
          <p className="text-sm text-gray-500">{t("subscriptions.loading")}</p>
        ) : subscriptions.length === 0 ? (
          <p className="text-sm text-gray-500">{t("subscriptions.empty")}</p>
        ) : (
          <div className="space-y-2" data-testid="subscriptions-list">
            {subscriptions.map((sub) => (
              <div
                key={sub.id}
                data-testid={`subscription-card-${sub.id}`}
                className="flex items-center justify-between gap-3 rounded-lg border border-gray-200 p-3"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-medium text-gray-900">{sub.name}</span>
                    <Badge size="xs" color="orange">
                      {t(`subscriptions.channel.${sub.channel}`)}
                    </Badge>
                    {sub.provider_name && (
                      <Badge size="xs" color="gray">
                        {sub.provider_name}
                      </Badge>
                    )}
                    {viewAll && sub.user_email && (
                      <Badge size="xs" color="indigo">
                        {sub.user_email}
                      </Badge>
                    )}
                    {sub.quiet_hours_start && sub.quiet_hours_end && (
                      <Badge size="xs" color="slate">
                        {t("subscriptions.quietHours", {
                          start: sub.quiet_hours_start,
                          end: sub.quiet_hours_end,
                        })}
                      </Badge>
                    )}
                    {!sub.enabled && (
                      <Badge size="xs" color="red">
                        {t("subscriptions.disabled")}
                      </Badge>
                    )}
                  </div>
                  <p className="mt-1 truncate text-xs text-gray-500 font-mono" title={sub.cel}>
                    {sub.cel || "-"}
                  </p>
                  {(normalizeAtList(sub.at_mobiles) || normalizeAtList(sub.at_emails)) && (
                    <p className="mt-1 text-xs text-gray-500">
                      @ {normalizeAtList(sub.at_mobiles) || "-"} / {normalizeAtList(sub.at_emails) || "-"}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <label className="flex items-center gap-1 text-xs text-gray-600">
                    <Switch checked={sub.enabled} onChange={() => toggle(sub)} data-testid={`toggle-subscription-${sub.id}`} />
                  </label>
                  <Button size="xs" variant="secondary" onClick={() => edit(sub)}>
                    {t("common.actions.edit")}
                  </Button>
                  <Button size="xs" variant="secondary" color="red" onClick={() => remove(sub)}>
                    {t("common.delete")}
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
