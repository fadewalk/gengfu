"use client";

import { useCallback, useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { toast } from "react-toastify";
import { Button } from "@tremor/react";
import {
  ArrowDownTrayIcon,
  SparklesIcon,
  TrashIcon,
  XMarkIcon,
} from "@heroicons/react/24/outline";
import { CopilotKit } from "@copilotkit/react-core";
import {
  useCopilotAction,
  useCopilotMessagesContext,
  useCopilotReadable,
} from "@copilotkit/react-core";
import {
  CopilotChat,
  CopilotKitCSSProperties,
  useCopilotChatSuggestions,
} from "@copilotkit/react-ui";
import { useAIEnabled } from "@/utils/hooks/useAIEnabled";
import { useApi } from "@/shared/lib/hooks/useApi";
import { useI18n } from "@/i18n/hooks/useI18n";
import "@copilotkit/react-ui/styles.css";

// ---------------------------------------------------------------------------
// Small presentational helpers
// ---------------------------------------------------------------------------

function ToolResultCard({
  title,
  content,
}: {
  title: string;
  content: string;
}) {
  return (
    <div className="my-1 w-full rounded-md border border-orange-200 bg-orange-50/60 p-2 text-xs text-gray-700">
      <p className="mb-1 font-semibold text-orange-700">{title}</p>
      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all">
        {content}
      </pre>
    </div>
  );
}

function ConfirmCard({
  title,
  rows,
  confirmLabel,
  cancelLabel,
  busy,
  onConfirm,
  onCancel,
}: {
  title: string;
  rows: { label: string; value: string }[];
  confirmLabel: string;
  cancelLabel: string;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="my-1 w-full rounded-md border-2 border-orange-300 bg-white p-3 text-xs">
      <p className="mb-2 font-semibold text-orange-700">{title}</p>
      <dl className="mb-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        {rows.map((row) => (
          <div key={row.label} className="contents">
            <dt className="font-medium text-gray-500">{row.label}</dt>
            <dd className="break-all text-gray-800">{row.value}</dd>
          </div>
        ))}
      </dl>
      <div className="flex gap-2">
        <Button
          size="xs"
          color="orange"
          variant="primary"
          loading={busy}
          onClick={onConfirm}
        >
          {confirmLabel}
        </Button>
        <Button
          size="xs"
          color="orange"
          variant="secondary"
          disabled={busy}
          onClick={onCancel}
        >
          {cancelLabel}
        </Button>
      </div>
    </div>
  );
}

function summarizeListResult(result: any): string {
  // Backend list endpoints return different wrappers:
  // - /alerts/query & /workflows/query: {limit, offset, count, results}
  // - /incidents: {limit, offset, count, items}
  // - /providers: {providers, installed_providers, linked_providers, is_localhost}
  // - /schedules: {schedules: [...]}
  const items = Array.isArray(result)
    ? result
    : Array.isArray(result?.results)
      ? result.results
      : Array.isArray(result?.items)
        ? result.items
        : Array.isArray(result?.installed_providers)
          ? result.installed_providers
          : Array.isArray(result?.schedules)
            ? result.schedules
            : [];
  const count =
    typeof result?.count === "number"
      ? result.count
      : Array.isArray(items)
        ? items.length
        : (result?.total ?? 0);
  const header = `count: ${count}`;
  const preview = items
    .slice(0, 10)
    .map((item: any) => {
      const name = item?.name || item?.id || item?.type || item?.alert_name;
      const extra = item?.severity
        ? ` [${item.severity}]`
        : item?.status
          ? ` [${item.status}]`
          : item?.current_oncall
            ? ` [oncall=${item.current_oncall}]`
            : item?.installed !== undefined
              ? ` [installed=${item.installed}]`
              : "";
      return `- ${name ?? JSON.stringify(item).slice(0, 80)}${extra}`;
    })
    .join("\n");
  return preview ? `${header}\n${preview}` : header;
}

// ---------------------------------------------------------------------------
// Chat content (must be rendered inside <CopilotKit>)
// ---------------------------------------------------------------------------

function GengfuAssistantChat({ onClose }: { onClose: () => void }) {
  const api = useApi();
  const { t } = useI18n();
  const pathname = usePathname();
  const [groupId, setGroupId] = useState<string | null>(null);
  const [createBusy, setCreateBusy] = useState(false);
  const [runBusy, setRunBusy] = useState(false);
  const [correlateBusy, setCorrelateBusy] = useState(false);

  useEffect(() => {
    if (typeof window !== "undefined") {
      try {
        setGroupId(window.localStorage.getItem("keep-current-group-id"));
      } catch {
        setGroupId(null);
      }
    }
  }, []);

  useCopilotReadable(
    {
      description: "当前页面路径（用户正在浏览的页面）",
      value: pathname ?? "/",
    },
    [pathname]
  );

  useCopilotReadable(
    {
      description: "当前选中的组 ID（keep-current-group-id）",
      value: groupId ?? "",
    },
    [groupId]
  );

  useCopilotChatSuggestions(
    {
      instructions:
        "根据当前页面上下文，建议 3 个用户最可能想问的实用问题，例如查询当前告警、梳理值班状态、创建通知工作流等。",
      minSuggestions: 1,
      maxSuggestions: 3,
    },
    [pathname, groupId]
  );

  const loadingCard = (label: string) => (
    <div className="my-1 rounded-md border border-orange-200 bg-orange-50/60 p-2 text-xs text-orange-700">
      {label}
    </div>
  );

  // -- read-only tools ------------------------------------------------------

  useCopilotAction({
    name: "queryAlerts",
    description: "查询当前告警列表，支持 CEL 过滤和返回条数限制",
    parameters: [
      {
        name: "cel",
        description: "可选的 CEL 过滤表达式，例如 severity == \"critical\"",
        type: "string",
        required: false,
      },
      {
        name: "limit",
        description: "返回条数，默认 25",
        type: "number",
        required: false,
      },
    ],
    handler: async ({ cel, limit }: { cel?: string; limit?: number }) => {
      const result = await api.post("/alerts/query", {
        cel: cel || "",
        limit: limit ?? 25,
        offset: 0,
      });
      return { summary: summarizeListResult(result) };
    },
    render: ({ status, result }: { status: string; result?: any }) =>
      status === "inProgress"
        ? loadingCard(t("aiAssistant.tools.queryingAlerts"))
        : (
          <ToolResultCard
            title={t("aiAssistant.tools.alertsResult")}
            content={result?.summary ?? ""}
          />
        ),
  });

  useCopilotAction({
    name: "listIncidents",
    description: "查询事件（incident）列表，可按状态过滤",
    parameters: [
      {
        name: "status",
        description: "可选的状态过滤，例如 active / resolved / acknowledged / muted",
        type: "string",
        required: false,
      },
      {
        name: "limit",
        description: "返回条数，默认 25",
        type: "number",
        required: false,
      },
    ],
    handler: async ({ status, limit }: { status?: string; limit?: number }) => {
      const params = new URLSearchParams();
      if (status) {
        params.set("status", status);
      }
      params.set("limit", String(limit ?? 25));
      const result = await api.get(`/incidents?${params.toString()}`);
      return { summary: summarizeListResult(result) };
    },
    render: ({ status, result }: { status: string; result?: any }) =>
      status === "inProgress"
        ? loadingCard(t("aiAssistant.tools.queryingIncidents"))
        : (
          <ToolResultCard
            title={t("aiAssistant.tools.incidentsResult")}
            content={result?.summary ?? ""}
          />
        ),
  });

  useCopilotAction({
    name: "listProviders",
    description: "列出已安装的集成（providers）",
    parameters: [],
    handler: async () => {
      const result = await api.get("/providers");
      return { summary: summarizeListResult(result) };
    },
    render: ({ status, result }: { status: string; result?: any }) =>
      status === "inProgress"
        ? loadingCard(t("aiAssistant.tools.queryingProviders"))
        : (
          <ToolResultCard
            title={t("aiAssistant.tools.providersResult")}
            content={result?.summary ?? ""}
          />
        ),
  });

  useCopilotAction({
    name: "listWorkflows",
    description: "查询工作流列表，支持 CEL 过滤和返回条数限制",
    parameters: [
      {
        name: "cel",
        description: "可选的 CEL 过滤表达式，例如 name.contains(\"notify\")",
        type: "string",
        required: false,
      },
      {
        name: "limit",
        description: "返回条数，默认 25",
        type: "number",
        required: false,
      },
    ],
    handler: async ({ cel, limit }: { cel?: string; limit?: number }) => {
      const result = await api.post("/workflows/query?is_v2=true", {
        cel: cel || undefined,
        limit: limit ?? 25,
        offset: 0,
      });
      return { summary: summarizeListResult(result) };
    },
    render: ({ status, result }: { status: string; result?: any }) =>
      status === "inProgress"
        ? loadingCard(t("aiAssistant.tools.queryingWorkflows"))
        : (
          <ToolResultCard
            title={t("aiAssistant.tools.workflowsResult")}
            content={result?.summary ?? ""}
          />
        ),
  });

  useCopilotAction({
    name: "getOncallStatus",
    description: "获取值班表与当前认领（ack）状态，可指定值班组名称",
    parameters: [
      {
        name: "schedule",
        description: "可选的值班组名称；不传时汇总前 5 个值班组的认领状态",
        type: "string",
        required: false,
      },
    ],
    handler: async ({ schedule }: { schedule?: string }) => {
      // GET /schedules returns {"schedules": [...]} (wrapped object)
      const schedulesResponse = await api.get("/schedules");
      const schedules: any[] = Array.isArray(schedulesResponse?.schedules)
        ? schedulesResponse.schedules
        : Array.isArray(schedulesResponse)
          ? schedulesResponse
          : [];
      const lines = [summarizeListResult(schedulesResponse)];

      // GET /ack/status requires a "schedule" query param. When a specific
      // schedule is requested query it directly; otherwise aggregate the ack
      // status of at most 5 schedules to avoid a request storm.
      const targets: string[] = schedule
        ? [schedule]
        : schedules
            .map((s: any) => s?.name)
            .filter((name: any): name is string => typeof name === "string")
            .slice(0, 5);

      if (targets.length === 0) {
        lines.push(
          schedule
            ? `ack[${schedule}]: ack_error (no schedules found)`
            : "ack: no schedules found"
        );
      } else {
        const ackLines = await Promise.all(
          targets.map(async (name) => {
            try {
              const status = await api.get(
                `/ack/status?schedule=${encodeURIComponent(name)}`
              );
              return `ack[${name}]: ${JSON.stringify(status)}`;
            } catch (error: any) {
              // Do not swallow failures (e.g. 422 from a missing schedule
              // param) as an empty result - surface them as ack_error.
              return `ack[${name}]: ack_error (${error?.message ?? String(error)})`;
            }
          })
        );
        lines.push(...ackLines);
      }

      return { summary: lines.join("\n").slice(0, 4000) };
    },
    render: ({ status, result }: { status: string; result?: any }) =>
      status === "inProgress"
        ? loadingCard(t("aiAssistant.tools.queryingOncall"))
        : (
          <ToolResultCard
            title={t("aiAssistant.tools.oncallResult")}
            content={result?.summary ?? ""}
          />
        ),
  });

  // -- write tools (require explicit user confirmation) ----------------------

  useCopilotAction({
    name: "createNotificationWorkflow",
    description:
      "通过通知模板向导创建告警通知工作流（钉钉/企业微信/飞书，可绑定值班组与升级策略）。创建前必须向用户展示预览并获得确认。",
    parameters: [
      {
        name: "name",
        description: "工作流名称，必填",
        type: "string",
        required: true,
      },
      {
        name: "source",
        description:
          "监控源：prometheus / zabbix / nightingale / webhook / all",
        type: "string",
        required: false,
      },
      {
        name: "channel",
        description: "通知渠道：dingtalk / wecom / feishu",
        type: "string",
        required: false,
      },
      {
        name: "severities",
        description: "严重度数组，例如 [\"critical\", \"warning\"]",
        type: "string[]",
        required: false,
      },
      {
        name: "scheduleName",
        description: "可选的值班组名称",
        type: "string",
        required: false,
      },
      {
        name: "busigroup",
        description: "夜莺业务组（仅 source=nightingale 时使用）",
        type: "string",
        required: false,
      },
      {
        name: "enableEscalation",
        description: "是否启用超时未认领自动升级",
        type: "boolean",
        required: false,
      },
    ],
    renderAndWaitForResponse: ({
      status,
      args,
      respond,
      result,
    }: {
      status: string;
      args: any;
      respond?: (response: any) => void;
      result?: any;
    }) => {
      if (status === "inProgress") {
        return loadingCard(t("aiAssistant.tools.loading"));
      }
      if (status === "complete") {
        return (
          <ToolResultCard
            title={t("aiAssistant.tools.createResult")}
            content={
              result?.summary ??
              (typeof result === "string" ? result : JSON.stringify(result ?? ""))
            }
          />
        );
      }

      const handleConfirm = async () => {
        setCreateBusy(true);
        try {
          const payload: Record<string, any> = {
            name: args.name,
            source: args.source || "prometheus",
            severities: args.severities?.length
              ? args.severities
              : ["critical"],
            channel: args.channel || "dingtalk",
            enable_ack_link: true,
            at_all: false,
            at_mobiles: [],
            at_emails: [],
            enable_escalation: !!args.enableEscalation,
          };
          if (args.scheduleName) {
            payload.schedule_name = args.scheduleName;
          }
          if (args.source === "nightingale" && args.busigroup) {
            payload.busigroup = args.busigroup;
          }
          if (args.enableEscalation) {
            payload.escalation_interval_minutes = 10;
            payload.escalation_timeout_minutes = 30;
          }
          const created = await api.post("/notification-wizard/create", payload);
          toast.success(t("aiAssistant.tools.createSuccess"));
          respond?.({
            created: true,
            workflow_id: created?.workflow_id,
            summary: `${t("aiAssistant.tools.createSuccess")}: ${created?.workflow_id ?? ""}`,
          });
        } catch (error: any) {
          toast.error(t("aiAssistant.tools.createFailed"));
          respond?.({
            created: false,
            error: error?.message ?? String(error),
          });
        } finally {
          setCreateBusy(false);
        }
      };

      return (
        <ConfirmCard
          title={t("aiAssistant.tools.createConfirmTitle")}
          rows={[
            { label: t("aiAssistant.tools.workflowName"), value: args.name ?? "-" },
            { label: t("aiAssistant.tools.source"), value: args.source ?? "prometheus" },
            { label: t("aiAssistant.tools.channel"), value: args.channel ?? "dingtalk" },
            {
              label: t("aiAssistant.tools.severities"),
              value: (args.severities ?? ["critical"]).join(", "),
            },
            {
              label: t("aiAssistant.tools.schedule"),
              value: args.scheduleName ?? "-",
            },
            {
              label: t("aiAssistant.tools.escalation"),
              value: args.enableEscalation
                ? t("common.labels.enabled")
                : t("common.labels.disabled"),
            },
          ]}
          confirmLabel={t("aiAssistant.tools.confirmCreate")}
          cancelLabel={t("common.actions.cancel")}
          busy={createBusy}
          onConfirm={handleConfirm}
          onCancel={() => respond?.(t("aiAssistant.tools.userCancelledCreate"))}
        />
      );
    },
  });

  useCopilotAction({
    name: "runWorkflow",
    description:
      "使用模拟事件参数运行指定工作流。执行前必须向用户展示目标工作流与事件参数并获得确认。",
    parameters: [
      {
        name: "workflowId",
        description: "要运行的工作流 ID",
        type: "string",
        required: true,
      },
      {
        name: "alertName",
        description: "模拟告警名称",
        type: "string",
        required: false,
      },
      {
        name: "severity",
        description: "模拟告警严重度，例如 critical / warning",
        type: "string",
        required: false,
      },
    ],
    renderAndWaitForResponse: ({
      status,
      args,
      respond,
      result,
    }: {
      status: string;
      args: any;
      respond?: (response: any) => void;
      result?: any;
    }) => {
      if (status === "inProgress") {
        return loadingCard(t("aiAssistant.tools.loading"));
      }
      if (status === "complete") {
        return (
          <ToolResultCard
            title={t("aiAssistant.tools.runResult")}
            content={
              typeof result === "string"
                ? result
                : JSON.stringify(result ?? {})
            }
          />
        );
      }

      const handleConfirm = async () => {
        setRunBusy(true);
        try {
          const alert = {
            name: args.alertName || "gengfu-assistant-test-alert",
            severity: args.severity || "critical",
            source: ["gengfu", "assistant"],
            lastReceived: new Date().toISOString(),
          };
          const runResult = await api.post(
            `/workflows/${args.workflowId}/run`,
            {
              type: "alert",
              body: alert,
            }
          );
          toast.success(t("aiAssistant.tools.runSuccess"));
          respond?.({
            started: true,
            workflow_execution_id: runResult?.workflow_execution_id,
            summary: `${t("aiAssistant.tools.runSuccess")}: ${runResult?.workflow_execution_id ?? args.workflowId}`,
          });
        } catch (error: any) {
          toast.error(t("aiAssistant.tools.runFailed"));
          respond?.({
            started: false,
            error: error?.message ?? String(error),
          });
        } finally {
          setRunBusy(false);
        }
      };

      return (
        <ConfirmCard
          title={t("aiAssistant.tools.runConfirmTitle")}
          rows={[
            {
              label: t("aiAssistant.tools.workflowId"),
              value: args.workflowId ?? "-",
            },
            {
              label: t("aiAssistant.tools.alertName"),
              value: args.alertName ?? "-",
            },
            {
              label: t("aiAssistant.tools.severity"),
              value: args.severity ?? "-",
            },
          ]}
          confirmLabel={t("aiAssistant.tools.confirmRun")}
          cancelLabel={t("common.actions.cancel")}
          busy={runBusy}
          onConfirm={handleConfirm}
          onCancel={() => respond?.(t("aiAssistant.tools.userCancelledRun"))}
        />
      );
    },
  });

  useCopilotAction({
    name: "triggerAICorrelation",
    description:
      "对未分配的告警执行 AI 关联聚合（可能生成或更新事件）。执行前必须获得用户确认。",
    parameters: [],
    renderAndWaitForResponse: ({
      status,
      respond,
      result,
    }: {
      status: string;
      respond?: (response: any) => void;
      result?: any;
    }) => {
      if (status === "inProgress") {
        return loadingCard(t("aiAssistant.tools.loading"));
      }
      if (status === "complete") {
        return (
          <ToolResultCard
            title={t("aiAssistant.tools.correlateResult")}
            content={
              typeof result === "string"
                ? result
                : JSON.stringify(result ?? {})
            }
          />
        );
      }

      const handleConfirm = async () => {
        setCorrelateBusy(true);
        try {
          const correlationResult = await api.post(
            "/ai/correlate?locale=zh-CN"
          );
          toast.success(t("aiAssistant.tools.correlateSuccess"));
          respond?.({
            triggered: true,
            summary: JSON.stringify(correlationResult).slice(0, 2000),
          });
        } catch (error: any) {
          toast.error(t("aiAssistant.tools.correlateFailed"));
          respond?.({
            triggered: false,
            error: error?.message ?? String(error),
          });
        } finally {
          setCorrelateBusy(false);
        }
      };

      return (
        <ConfirmCard
          title={t("aiAssistant.tools.correlateConfirmTitle")}
          rows={[
            {
              label: t("aiAssistant.tools.correlateScope"),
              value: t("aiAssistant.tools.correlateScopeValue"),
            },
          ]}
          confirmLabel={t("aiAssistant.tools.confirmRun")}
          cancelLabel={t("common.actions.cancel")}
          busy={correlateBusy}
          onConfirm={handleConfirm}
          onCancel={() =>
            respond?.(t("aiAssistant.tools.userCancelledCorrelate"))
          }
        />
      );
    },
  });

  const { setMessages } = useCopilotMessagesContext();

  const handleClearChat = useCallback(() => {
    setMessages([]);
  }, [setMessages]);

  return (
    <div
      className="flex h-full flex-col gengfu-assistant-chat"
      style={
        {
          "--copilot-kit-primary-color": "rgb(249 115 22)",
        } as CopilotKitCSSProperties
      }
    >
      <div className="flex items-center justify-between border-b border-orange-100 px-3 py-2">
        <div className="flex items-center gap-2">
          <SparklesIcon className="size-4 text-orange-500" />
          <span className="text-sm font-semibold">
            {t("aiAssistant.chatTitle")}
          </span>
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="light"
            color="orange"
            size="xs"
            icon={TrashIcon}
            onClick={handleClearChat}
            title={t("aiAssistant.clearConversation")}
            data-testid="gengfu-assistant-clear"
          >
            {t("aiAssistant.clearConversation")}
          </Button>
          <Button
            variant="light"
            color="orange"
            size="xs"
            icon={ArrowDownTrayIcon}
            onClick={onClose}
            title={t("aiAssistant.collapse")}
            data-testid="gengfu-assistant-collapse"
          />
        </div>
      </div>
      <CopilotChat
        instructions={t("aiAssistant.instructions")}
        labels={{
          title: t("aiAssistant.chatTitle"),
          initial: t("aiAssistant.initialGreeting"),
          placeholder: t("aiAssistant.placeholder"),
        }}
        className="h-full flex-1"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Floating entry + drawer, gated by AI availability
// ---------------------------------------------------------------------------

export function GlobalGengfuAssistant() {
  const { t } = useI18n();
  const { enabled, isLoading } = useAIEnabled();
  const [open, setOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);

  const isAIEnabled = !!enabled;

  const handleButtonClick = () => {
    if (isLoading) {
      return;
    }
    if (isAIEnabled) {
      setGuideOpen(false);
      setOpen((prev) => !prev);
    } else {
      setOpen(false);
      setGuideOpen((prev) => !prev);
    }
  };

  return (
    <div
      className="pointer-events-none fixed bottom-6 right-6 z-[9999] flex flex-col items-end gap-3"
      data-testid="gengfu-assistant-root"
    >
      {/* Guide card shown when AI is not configured */}
      {!isAIEnabled && !isLoading && guideOpen && (
        <div
          data-testid="gengfu-assistant-guide"
          className="pointer-events-auto w-[320px] max-w-[92vw] rounded-lg border-2 border-orange-300 bg-white p-4 shadow-lg"
        >
          <div className="mb-2 flex items-center justify-between">
            <p className="text-sm font-semibold text-orange-700">
              {t("aiAssistant.disabledTitle")}
            </p>
            <Button
              variant="light"
              color="gray"
              size="xs"
              icon={XMarkIcon}
              onClick={() => setGuideOpen(false)}
            />
          </div>
          <p className="mb-3 text-xs text-gray-600">
            {t("aiAssistant.disabledDescription")}
          </p>
          <a
            href="/settings?tab=ai"
            className="inline-flex items-center gap-1 rounded-md bg-orange-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-orange-600"
          >
            {t("aiAssistant.goToSettings")}
          </a>
        </div>
      )}

      {/* Assistant drawer, only mounted when AI is enabled to avoid errors without an AI key */}
      {isAIEnabled && open && (
        <div
          data-testid="gengfu-assistant-panel"
          className="pointer-events-auto fixed bottom-24 right-6 flex w-[420px] max-w-[92vw] flex-col overflow-hidden rounded-xl border-2 border-orange-200 bg-white shadow-2xl"
          style={{ height: 640, maxHeight: "82vh" }}
        >
          <CopilotKit runtimeUrl="/api/copilotkit" showDevConsole={false}>
            <GengfuAssistantChat onClose={() => setOpen(false)} />
          </CopilotKit>
        </div>
      )}

      {/* Floating button */}
      <button
        type="button"
        onClick={handleButtonClick}
        data-testid="gengfu-assistant-fab"
        aria-label={t("aiAssistant.fabLabel")}
        className="pointer-events-auto flex items-center gap-2 rounded-full bg-gradient-to-r from-orange-500 to-orange-600 px-4 py-2.5 text-sm font-semibold text-white shadow-lg transition hover:from-orange-600 hover:to-orange-700"
      >
        <SparklesIcon className="size-4" />
        {t("aiAssistant.fabLabel")}
      </button>
    </div>
  );
}
