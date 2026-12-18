import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NotificationWizardModal } from "../NotificationWizardModal";
import { useApi } from "@/shared/lib/hooks/useApi";
import { toast } from "react-toastify";

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

jest.mock("@/shared/lib/hooks/useApi", () => ({
  useApi: jest.fn(),
}));

jest.mock("react-toastify", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
    warning: jest.fn(),
  },
}));

jest.mock("@/components/ui/Modal", () => ({
  __esModule: true,
  default: ({
    children,
    isOpen,
  }: {
    children: React.ReactNode;
    isOpen: boolean;
  }) =>
    isOpen ? (
      <div data-testid="notification-wizard-modal">{children}</div>
    ) : null,
}));

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const metaFixture = {
  sources: [
    { value: "prometheus", label: "Prometheus", cel_hint: "" },
    { value: "zabbix", label: "Zabbix", cel_hint: "" },
    { value: "nightingale", label: "Nightingale", cel_hint: "" },
    { value: "webhook", label: "Webhook", cel_hint: "" },
    { value: "all", label: "All", cel_hint: "" },
  ],
  channels: [
    { value: "dingtalk", label: "DingTalk" },
    { value: "wecom", label: "WeCom" },
    { value: "feishu", label: "Feishu" },
  ],
  severities: ["critical", "warning", "high", "info"],
  providers: [
    { id: "dingtalk-prod", name: "dingtalk-prod", type: "dingtalk" },
  ],
  schedules: [
    { id: "sched-1", name: "Primary", current_oncall: "alice" },
  ],
  notes: [],
};

const previewFixture = {
  workflow_id: "gengfu-wizard-test-workflow",
  workflow_yaml:
    "workflow:\n  id: gengfu-wizard-test-workflow\n  name: wizard-test\n",
  workflow_dict: {},
  trigger_cel: 'severity == "critical"',
  warnings: ["provider not installed"],
  escalation_workflow_id: null,
  escalation_workflow_yaml: null,
};

const createFixture = {
  ...previewFixture,
  created: true,
  workflow_status: "active",
  revision: 1,
};

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("NotificationWizardModal", () => {
  const apiMock = {
    get: jest.fn(),
    post: jest.fn(),
  };

  beforeEach(() => {
    jest.clearAllMocks();
    (useApi as jest.Mock).mockReturnValue(apiMock);
    apiMock.get.mockResolvedValue(metaFixture);
  });

  it("loads wizard metadata from /notification-wizard/meta when opened", async () => {
    render(
      <NotificationWizardModal isOpen onClose={jest.fn()} />
    );

    await waitFor(() =>
      expect(apiMock.get).toHaveBeenCalledWith("/notification-wizard/meta")
    );

    // The wizard body renders once open
    expect(
      screen.getByTestId("notification-wizard-modal")
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("notification-wizard-source")
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("notification-wizard-name")
    ).toBeInTheDocument();
  });

  it("continues with fallbacks and warns when metadata loading fails", async () => {
    apiMock.get.mockRejectedValue(new Error("boom"));

    render(
      <NotificationWizardModal isOpen onClose={jest.fn()} />
    );

    await waitFor(() =>
      expect(apiMock.get).toHaveBeenCalledWith("/notification-wizard/meta")
    );
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        "workflows.notificationWizard.metaLoadFailed"
      )
    );
    // The wizard is still usable (channel buttons render from static fallback)
    expect(
      screen.getByTestId("notification-wizard-channel-wecom")
    ).toBeInTheDocument();
  });

  it("shows the WeCom @-degrade warning when switching the channel to wecom", async () => {
    render(
      <NotificationWizardModal isOpen onClose={jest.fn()} />
    );

    // Wait for metadata to load
    await waitFor(() =>
      expect(apiMock.get).toHaveBeenCalledWith("/notification-wizard/meta")
    );

    expect(
      screen.queryByText("workflows.notificationWizard.wecomAtDegrade")
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("notification-wizard-channel-wecom"));

    expect(
      screen.getByText("workflows.notificationWizard.wecomAtDegrade")
    ).toBeInTheDocument();
    // Provider instance selection falls back to manual input for wecom
    expect(
      screen.getByTestId("notification-wizard-provider-input")
    ).toBeInTheDocument();
    expect(
      screen.getByText("workflows.notificationWizard.providerNotInstalled")
    ).toBeInTheDocument();
  });

  it("calls /notification-wizard/preview and renders the generated YAML", async () => {
    apiMock.post.mockResolvedValueOnce(previewFixture);

    render(
      <NotificationWizardModal isOpen onClose={jest.fn()} />
    );

    const nameInput = await screen.findByTestId("notification-wizard-name");
    fireEvent.change(nameInput, { target: { value: "wizard-test-workflow" } });

    fireEvent.click(screen.getByTestId("notification-wizard-preview-button"));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith(
        "/notification-wizard/preview",
        expect.objectContaining({
          name: "wizard-test-workflow",
          source: "prometheus",
          severities: ["critical"],
          channel: "dingtalk",
        })
      )
    );

    const yaml = await screen.findByTestId("notification-wizard-yaml");
    expect(yaml).toHaveTextContent("id: gengfu-wizard-test-workflow");
    expect(
      await screen.findByTestId("notification-wizard-trigger-cel")
    ).toHaveTextContent('severity == "critical"');
    // Warnings from the preview payload are displayed
    expect(await screen.findByText("provider not installed")).toBeInTheDocument();
  });

  it("calls /notification-wizard/create, notifies and invokes onCreated", async () => {
    const onCreated = jest.fn();
    const onClose = jest.fn();
    apiMock.post.mockResolvedValueOnce(createFixture);

    render(
      <NotificationWizardModal isOpen onClose={onClose} onCreated={onCreated} />
    );

    const nameInput = await screen.findByTestId("notification-wizard-name");
    fireEvent.change(nameInput, { target: { value: "wizard-test-workflow" } });

    fireEvent.click(screen.getByTestId("notification-wizard-create-button"));

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith(
        "/notification-wizard/create",
        expect.objectContaining({
          name: "wizard-test-workflow",
          channel: "dingtalk",
          severities: ["critical"],
          enable_ack_link: true,
        })
      )
    );

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(createFixture));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalled();
  });

  it("blocks preview/create when the workflow name is missing", async () => {
    render(
      <NotificationWizardModal isOpen onClose={jest.fn()} />
    );

    await screen.findByTestId("notification-wizard-name");

    fireEvent.click(screen.getByTestId("notification-wizard-preview-button"));

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "workflows.notificationWizard.nameRequired"
      )
    );
    expect(apiMock.post).not.toHaveBeenCalled();
  });
});
