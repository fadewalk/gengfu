"use client";

import { useEffect, useMemo, useState } from "react";
import { toast } from "react-toastify";
import {
  Badge,
  Button,
  Card,
  Select,
  SelectItem,
  Switch,
  TextInput,
} from "@tremor/react";
import Modal from "@/components/ui/Modal";
import { useApi } from "@/shared/lib/hooks/useApi";
import { useI18n } from "@/i18n/hooks/useI18n";

// ---------------------------------------------------------------------------
// Types matching GET /notification-wizard/meta
// ---------------------------------------------------------------------------

type WizardSource = {
  value: string;
  label: string;
  cel_hint?: string;
};

type WizardChannel = {
  value: string;
  label: string;
  capabilities?: {
    message_type?: string;
    at?: string;
    note?: string;
  };
};

type WizardProviderInstance = {
  id: string;
  name: string;
  type: string;
};

type WizardSchedule = {
  id: string;
  name: string;
  current_oncall?: string;
};

type WizardMeta = {
  sources?: WizardSource[];
  channels?: WizardChannel[];
  severities?: string[];
  providers?: WizardProviderInstance[];
  installed_providers?: WizardProviderInstance[];
  schedules?: WizardSchedule[];
  notes?: string[];
};

type WizardPreviewResult = {
  workflow_id: string;
  workflow_yaml: string;
  trigger_cel: string;
  warnings: string[];
  escalation_workflow_id?: string | null;
  escalation_workflow_yaml?: string | null;
};

type WizardCreateResult = WizardPreviewResult & {
  created: boolean;
  workflow_status?: string;
  revision?: number;
  escalation_created?: boolean;
};

type NotificationWizardPayload = {
  name: string;
  source: string;
  severities: string[];
  channel: string;
  enable_ack_link: boolean;
  at_all: boolean;
  at_mobiles: string[];
  at_emails: string[];
  enable_escalation: boolean;
  environment?: string;
  busigroup?: string;
  extra_cel?: string;
  provider_name?: string;
  schedule_name?: string;
  escalation_interval_minutes?: number;
  escalation_timeout_minutes?: number;
};

// ---------------------------------------------------------------------------
// Static fallbacks (used when the meta endpoint fails so the wizard stays usable)
// ---------------------------------------------------------------------------

const FALLBACK_SOURCES = [
  "prometheus",
  "zabbix",
  "nightingale",
  "webhook",
  "all",
] as const;

const FALLBACK_SEVERITIES = ["critical", "warning", "high", "info"] as const;
const CHANNELS = ["dingtalk", "wecom", "feishu"] as const;
type WizardChannelValue = (typeof CHANNELS)[number];

export interface NotificationWizardModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** Called after a workflow was successfully created. */
  onCreated?: (result: WizardCreateResult) => void;
}

function parseList(value: string): string[] {
  return value
    .split(/[,，;\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function NotificationWizardModal({
  isOpen,
  onClose,
  onCreated,
}: NotificationWizardModalProps) {
  const api = useApi();
  const { t } = useI18n();

  // -- meta ---------------------------------------------------------------
  const [meta, setMeta] = useState<WizardMeta | null>(null);
  const [metaLoaded, setMetaLoaded] = useState(false);

  useEffect(() => {
    if (!isOpen || metaLoaded) {
      return;
    }
    let cancelled = false;
    api
      .get<WizardMeta>("/notification-wizard/meta")
      .then((data) => {
        if (!cancelled && data) {
          setMeta(data);
        }
      })
      .catch(() => {
        if (!cancelled) {
          toast.warning(t("workflows.notificationWizard.metaLoadFailed"));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setMetaLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, metaLoaded]);

  // -- form state ---------------------------------------------------------
  const [name, setName] = useState("");
  const [source, setSource] = useState<string>("prometheus");
  const [severities, setSeverities] = useState<string[]>(["critical"]);
  const [environment, setEnvironment] = useState("");
  const [busigroup, setBusigroup] = useState("");
  const [extraCel, setExtraCel] = useState("");
  const [channel, setChannel] = useState<WizardChannelValue>("dingtalk");
  const [providerName, setProviderName] = useState("");
  const [scheduleName, setScheduleName] = useState("");
  const [enableAckLink, setEnableAckLink] = useState(true);
  const [enableEscalation, setEnableEscalation] = useState(false);
  const [escalationInterval, setEscalationInterval] = useState(10);
  const [escalationTimeout, setEscalationTimeout] = useState(30);
  const [atAll, setAtAll] = useState(false);
  const [atMobiles, setAtMobiles] = useState("");
  const [atEmails, setAtEmails] = useState("");

  // -- preview / create state ----------------------------------------------
  const [preview, setPreview] = useState<WizardPreviewResult | null>(null);
  const [isPreviewLoading, setIsPreviewLoading] = useState(false);
  const [isCreating, setIsCreating] = useState(false);

  // Reset the form whenever the modal is (re)opened.
  useEffect(() => {
    if (isOpen) {
      setPreview(null);
    }
  }, [isOpen]);

  const sources = useMemo(() => {
    if (meta?.sources?.length) {
      return meta.sources;
    }
    return FALLBACK_SOURCES.map((value) => ({
      value,
      label: t(`workflows.notificationWizard.sources.${value}`),
    }));
  }, [meta, t]);

  const severityOptions = useMemo(() => {
    if (meta?.severities?.length) {
      return meta.severities;
    }
    return [...FALLBACK_SEVERITIES];
  }, [meta]);

  const schedules = useMemo(() => meta?.schedules ?? [], [meta]);

  const installedProviders = useMemo(
    () => meta?.providers ?? meta?.installed_providers ?? [],
    [meta]
  );

  const channelProviders = useMemo(
    () => installedProviders.filter((p) => p.type === channel),
    [installedProviders, channel]
  );

  const effectiveProviderName = providerName.trim() || channel;

  const buildPayload = (): NotificationWizardPayload => {
    const payload: NotificationWizardPayload = {
      name: name.trim(),
      source,
      severities,
      channel,
      enable_ack_link: enableAckLink,
      at_all: atAll,
      at_mobiles: channel === "feishu" ? [] : parseList(atMobiles),
      at_emails: channel === "feishu" ? parseList(atEmails) : [],
      enable_escalation: enableEscalation,
    };
    if (environment.trim()) {
      payload.environment = environment.trim();
    }
    if (source === "nightingale" && busigroup.trim()) {
      payload.busigroup = busigroup.trim();
    }
    if (extraCel.trim()) {
      payload.extra_cel = extraCel.trim();
    }
    if (providerName.trim()) {
      payload.provider_name = providerName.trim();
    }
    if (scheduleName) {
      payload.schedule_name = scheduleName;
    }
    if (enableEscalation) {
      payload.escalation_interval_minutes = escalationInterval;
      payload.escalation_timeout_minutes = escalationTimeout;
    }
    return payload;
  };

  const validate = (): boolean => {
    if (!name.trim()) {
      toast.error(t("workflows.notificationWizard.nameRequired"));
      return false;
    }
    if (severities.length === 0) {
      toast.error(t("workflows.notificationWizard.severityRequired"));
      return false;
    }
    return true;
  };

  const handleGeneratePreview = async () => {
    if (!validate()) {
      return;
    }
    setIsPreviewLoading(true);
    try {
      const result = await api.post<WizardPreviewResult>(
        "/notification-wizard/preview",
        buildPayload()
      );
      setPreview(result);
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? `${t("workflows.notificationWizard.previewFailed")}: ${error.message}`
          : t("workflows.notificationWizard.previewFailed")
      );
    } finally {
      setIsPreviewLoading(false);
    }
  };

  const handleCreate = async () => {
    if (!validate()) {
      return;
    }
    setIsCreating(true);
    try {
      const result = await api.post<WizardCreateResult>(
        "/notification-wizard/create",
        buildPayload()
      );
      toast.success(
        `${t("workflows.notificationWizard.createSuccess")} (${t(
          "workflows.notificationWizard.createdWorkflowId",
          { workflowId: result.workflow_id }
        )})`
      );
      onCreated?.(result);
      onClose();
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? `${t("workflows.notificationWizard.createFailed")}: ${error.message}`
          : t("workflows.notificationWizard.createFailed")
      );
    } finally {
      setIsCreating(false);
    }
  };

  const handleCopyYaml = async () => {
    if (!preview?.workflow_yaml) {
      return;
    }
    try {
      await navigator.clipboard.writeText(preview.workflow_yaml);
      toast.success(t("workflows.notificationWizard.copied"));
    } catch {
      toast.error(t("workflows.notificationWizard.copyFailed"));
    }
  };

  const toggleSeverity = (severity: string) => {
    setSeverities((current) =>
      current.includes(severity)
        ? current.filter((s) => s !== severity)
        : [...current, severity]
    );
  };

  const buttonGroupClasses = (active: boolean) =>
    `rounded-tremor-default border px-3 py-1.5 text-sm transition ${
      active
        ? "border-orange-400 bg-orange-50 text-orange-700 font-medium"
        : "border-gray-200 bg-white text-gray-600 hover:border-orange-300"
    }`;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={t("workflows.notificationWizard.title")}
      data-testid="notification-wizard-modal"
      className="max-w-3xl max-h-[85vh] overflow-y-auto"
    >
      <div className="flex flex-col gap-4 pb-2">
        {/* Section 1: alert source & conditions */}
        <Card className="p-4">
          <h3 className="mb-3 text-base font-semibold">
            {t("workflows.notificationWizard.sectionSource")}
          </h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.workflowName")} *
              </label>
              <TextInput
                data-testid="notification-wizard-name"
                placeholder={t(
                  "workflows.notificationWizard.workflowNamePlaceholder"
                )}
                value={name}
                onValueChange={setName}
              />
            </div>
            <div>
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.source")}
              </label>
              <Select
                data-testid="notification-wizard-source"
                value={source}
                onValueChange={setSource}
              >
                {sources.map((s) => (
                  <SelectItem key={s.value} value={s.value}>
                    {s.label}
                  </SelectItem>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.environment")}
              </label>
              <TextInput
                placeholder={t(
                  "workflows.notificationWizard.environmentPlaceholder"
                )}
                value={environment}
                onValueChange={setEnvironment}
              />
            </div>
            {source === "nightingale" && (
              <div className="sm:col-span-2">
                <label className="mb-1 block text-sm font-medium">
                  {t("workflows.notificationWizard.busigroup")}
                </label>
                <TextInput
                  data-testid="notification-wizard-busigroup"
                  placeholder={t(
                    "workflows.notificationWizard.busigroupPlaceholder"
                  )}
                  value={busigroup}
                  onValueChange={setBusigroup}
                />
              </div>
            )}
            <div className="sm:col-span-2">
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.severitiesLabel")} *
              </label>
              <div
                className="flex flex-wrap gap-2"
                data-testid="notification-wizard-severities"
                role="group"
              >
                {severityOptions.map((severity) => (
                  <button
                    key={severity}
                    type="button"
                    aria-pressed={severities.includes(severity)}
                    className={buttonGroupClasses(severities.includes(severity))}
                    onClick={() => toggleSeverity(severity)}
                  >
                    {t(`workflows.notificationWizard.severities.${severity}`)}
                  </button>
                ))}
              </div>
            </div>
            <div className="sm:col-span-2">
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.extraCel")}
              </label>
              <TextInput
                placeholder={t(
                  "workflows.notificationWizard.extraCelPlaceholder"
                )}
                value={extraCel}
                onValueChange={setExtraCel}
              />
            </div>
          </div>
        </Card>

        {/* Section 2: channels & on-call */}
        <Card className="p-4">
          <h3 className="mb-3 text-base font-semibold">
            {t("workflows.notificationWizard.sectionChannel")}
          </h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.channel")}
              </label>
              <div
                className="flex flex-wrap gap-2"
                data-testid="notification-wizard-channels"
                role="group"
              >
                {CHANNELS.map((c) => (
                  <button
                    key={c}
                    type="button"
                    aria-pressed={channel === c}
                    className={buttonGroupClasses(channel === c)}
                    onClick={() => setChannel(c)}
                    data-testid={`notification-wizard-channel-${c}`}
                  >
                    {t(`workflows.notificationWizard.channels.${c}`)}
                  </button>
                ))}
              </div>
            </div>
            <div className="sm:col-span-2">
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.providerName")}
              </label>
              {channelProviders.length > 0 ? (
                <Select
                  data-testid="notification-wizard-provider-select"
                  value={providerName || channelProviders[0].id}
                  onValueChange={setProviderName}
                  placeholder={t(
                    "workflows.notificationWizard.providerNamePlaceholder"
                  )}
                >
                  {channelProviders.map((p) => (
                    <SelectItem key={p.id} value={p.id}>
                      {p.name}
                    </SelectItem>
                  ))}
                </Select>
              ) : (
                <TextInput
                  data-testid="notification-wizard-provider-input"
                  placeholder={t(
                    "workflows.notificationWizard.providerNamePlaceholder"
                  )}
                  value={providerName}
                  onValueChange={setProviderName}
                />
              )}
              {channelProviders.length === 0 && (
                <p className="mt-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
                  {t("workflows.notificationWizard.providerNotInstalled")}
                </p>
              )}
            </div>
            <div>
              <label className="mb-1 block text-sm font-medium">
                {t("workflows.notificationWizard.schedule")}
              </label>
              <Select
                data-testid="notification-wizard-schedule"
                value={scheduleName}
                onValueChange={setScheduleName}
                placeholder={t("workflows.notificationWizard.scheduleNone")}
              >
                <SelectItem value="">
                  {t("workflows.notificationWizard.scheduleNone")}
                </SelectItem>
                {schedules.map((s) => (
                  <SelectItem key={s.id} value={s.name}>
                    {s.current_oncall
                      ? `${s.name}（${s.current_oncall}）`
                      : s.name}
                  </SelectItem>
                ))}
              </Select>
            </div>
            <div className="flex flex-col justify-center gap-3">
              <label className="flex items-center justify-between gap-2 text-sm">
                <span>{t("workflows.notificationWizard.enableAckLink")}</span>
                <Switch
                  checked={enableAckLink}
                  onChange={setEnableAckLink}
                  data-testid="notification-wizard-ack-link"
                />
              </label>
              <label className="flex items-center justify-between gap-2 text-sm">
                <span>
                  {t("workflows.notificationWizard.enableEscalation")}
                </span>
                <Switch
                  checked={enableEscalation}
                  onChange={setEnableEscalation}
                  data-testid="notification-wizard-escalation"
                />
              </label>
            </div>
            {enableEscalation && (
              <div className="grid grid-cols-2 gap-3 sm:col-span-2">
                <div>
                  <label className="mb-1 block text-sm font-medium">
                    {t("workflows.notificationWizard.escalationInterval")}
                  </label>
                  <TextInput
                    type="number"
                    min={1}
                    max={1440}
                    value={String(escalationInterval)}
                    onChange={(e) =>
                      setEscalationInterval(Number(e.target.value) || 1)
                    }
                  />
                </div>
                <div>
                  <label className="mb-1 block text-sm font-medium">
                    {t("workflows.notificationWizard.escalationTimeout")}
                  </label>
                  <TextInput
                    type="number"
                    min={5}
                    max={1440}
                    value={String(escalationTimeout)}
                    onChange={(e) =>
                      setEscalationTimeout(Number(e.target.value) || 5)
                    }
                  />
                </div>
              </div>
            )}
            <div className="sm:col-span-2 rounded-md border border-gray-200 p-3">
              <div className="mb-2 flex items-center gap-2">
                <Badge color="orange">
                  {t("workflows.notificationWizard.atConfig")}
                </Badge>
                <label className="flex items-center gap-2 text-sm">
                  <span>{t("workflows.notificationWizard.atAll")}</span>
                  <Switch checked={atAll} onChange={setAtAll} />
                </label>
              </div>
              {channel === "feishu" ? (
                <TextInput
                  data-testid="notification-wizard-at-emails"
                  placeholder={t(
                    "workflows.notificationWizard.atEmailsPlaceholder"
                  )}
                  value={atEmails}
                  onValueChange={setAtEmails}
                />
              ) : (
                <TextInput
                  data-testid="notification-wizard-at-mobiles"
                  placeholder={t(
                    "workflows.notificationWizard.atMobilesPlaceholder"
                  )}
                  value={atMobiles}
                  onValueChange={setAtMobiles}
                />
              )}
              {channel === "wecom" && (
                <p className="mt-2 text-xs text-amber-600">
                  {t("workflows.notificationWizard.wecomAtDegrade")}
                </p>
              )}
            </div>
          </div>
        </Card>

        {/* Section 3: preview & create */}
        <Card className="p-4">
          <h3 className="mb-3 text-base font-semibold">
            {t("workflows.notificationWizard.sectionPreview")}
          </h3>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              color="orange"
              loading={isPreviewLoading}
              onClick={handleGeneratePreview}
              data-testid="notification-wizard-preview-button"
            >
              {t("workflows.notificationWizard.generatePreview")}
            </Button>
            <Button
              variant="primary"
              color="orange"
              loading={isCreating}
              onClick={handleCreate}
              data-testid="notification-wizard-create-button"
            >
              {t("workflows.notificationWizard.createAndEnable")}
            </Button>
          </div>
          {preview && (
            <div
              className="mt-4 flex flex-col gap-3"
              data-testid="notification-wizard-preview-result"
            >
              {preview.warnings?.length > 0 && (
                <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
                  <p className="mb-1 font-semibold">
                    {t("workflows.notificationWizard.warnings")}
                  </p>
                  <ul className="list-disc pl-4">
                    {preview.warnings.map((warning, index) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                </div>
              )}
              <div>
                <p className="mb-1 text-sm font-medium">
                  {t("workflows.notificationWizard.triggerCel")}
                </p>
                <code
                  className="block rounded-md bg-gray-100 px-3 py-2 text-xs"
                  data-testid="notification-wizard-trigger-cel"
                >
                  {preview.trigger_cel}
                </code>
              </div>
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <p className="text-sm font-medium">
                    {t("workflows.notificationWizard.yamlPreview")}
                  </p>
                  <Button
                    size="xs"
                    variant="secondary"
                    onClick={handleCopyYaml}
                    data-testid="notification-wizard-copy-yaml"
                  >
                    {t("workflows.notificationWizard.copyYaml")}
                  </Button>
                </div>
                <pre
                  className="max-h-72 overflow-auto rounded-md bg-gray-900 p-3 text-xs leading-relaxed text-gray-100"
                  data-testid="notification-wizard-yaml"
                >
                  {preview.workflow_yaml}
                </pre>
              </div>
            </div>
          )}
        </Card>
      </div>
    </Modal>
  );
}
