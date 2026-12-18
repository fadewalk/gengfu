import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { GlobalGengfuAssistant } from "../GlobalGengfuAssistant";
import { useAIEnabled } from "@/utils/hooks/useAIEnabled";
import { useApi } from "@/shared/lib/hooks/useApi";

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

const mockCopilotKit = jest.fn(({ children }: any) => (
  <div data-testid="copilotkit-provider-mock">{children}</div>
));

jest.mock("@copilotkit/react-core", () => ({
  CopilotKit: (props: any) => mockCopilotKit(props),
  useCopilotAction: jest.fn(),
  useCopilotReadable: jest.fn(),
  useCopilotMessagesContext: jest.fn(() => ({ setMessages: jest.fn() })),
}));

jest.mock("@copilotkit/react-ui", () => ({
  CopilotChat: () => <div data-testid="copilot-chat-mock" />,
  useCopilotChatSuggestions: jest.fn(),
}));

jest.mock("@/utils/hooks/useAIEnabled", () => ({
  useAIEnabled: jest.fn(),
}));

jest.mock("@/shared/lib/hooks/useApi", () => ({
  useApi: jest.fn().mockReturnValue({
    get: jest.fn(),
    post: jest.fn(),
    isReady: () => true,
  }),
}));

// Imported after jest.mock declarations so the mocked modules are used
import {
  useCopilotAction,
  useCopilotReadable,
} from "@copilotkit/react-core";
import { useCopilotChatSuggestions } from "@copilotkit/react-ui";

const EXPECTED_ACTION_NAMES = [
  "queryAlerts",
  "listIncidents",
  "listProviders",
  "listWorkflows",
  "getOncallStatus",
  "createNotificationWorkflow",
  "runWorkflow",
  "triggerAICorrelation",
];

type RegisteredAction = {
  name: string;
  handler?: (args: any) => Promise<any>;
  parameters?: { name: string; type?: string; required?: boolean }[];
  render?: (props: any) => any;
  renderAndWaitForResponse?: (props: any) => any;
};

// Renders the assistant with AI enabled and returns the registered copilot
// actions plus the mocked api getters, so handlers can be invoked directly
// against backend-shaped payloads.
async function renderAssistantAndGetActions() {
  (useAIEnabled as jest.Mock).mockReturnValue({
    enabled: true,
    isLoading: false,
  });
  const getMock = jest.fn();
  const postMock = jest.fn();
  (useApi as jest.Mock).mockReturnValue({
    get: getMock,
    post: postMock,
    isReady: () => true,
  });

  render(<GlobalGengfuAssistant />);
  fireEvent.click(screen.getByTestId("gengfu-assistant-fab"));
  await screen.findByTestId("gengfu-assistant-panel");

  const actions = new Map<string, RegisteredAction>();
  for (const call of (useCopilotAction as jest.Mock).mock.calls) {
    if (call[0]?.name) {
      actions.set(call[0].name, call[0]);
    }
  }
  return { getMock, postMock, actions };
}

let scheduleIdSeq = 0;
const SCHEDULE_FACTORY = (name: string, currentOncall: string) => ({
  id: ++scheduleIdSeq,
  name,
  timezone: "Asia/Shanghai",
  rotation_type: "daily",
  rotation_starts_at: "2026-12-01T00:00:00",
  current_oncall: currentOncall,
  members: [],
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("GlobalGengfuAssistant", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    window.localStorage.setItem("keep-current-group-id", "group-123");
  });

  it("shows a guide to AI settings instead of the chat when AI is disabled", () => {
    (useAIEnabled as jest.Mock).mockReturnValue({
      enabled: false,
      isLoading: false,
    });

    render(<GlobalGengfuAssistant />);

    // Floating entry is always visible
    expect(screen.getByTestId("gengfu-assistant-fab")).toBeInTheDocument();
    expect(
      screen.getByText("aiAssistant.fabLabel")
    ).toBeInTheDocument();

    // Guide card is hidden until the button is clicked
    expect(
      screen.queryByTestId("gengfu-assistant-guide")
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("gengfu-assistant-fab"));

    expect(screen.getByTestId("gengfu-assistant-guide")).toBeInTheDocument();
    expect(
      screen.getByText("aiAssistant.disabledTitle")
    ).toBeInTheDocument();
    expect(screen.getByText("aiAssistant.goToSettings")).toBeInTheDocument();

    // No CopilotKit / CopilotChat and no tool registration without an AI key
    expect(screen.queryByTestId("copilot-chat-mock")).not.toBeInTheDocument();
    expect(mockCopilotKit).not.toHaveBeenCalled();
    expect(useCopilotAction).not.toHaveBeenCalled();
  });

  it("renders neither the guide nor the panel while AI status is loading", () => {
    (useAIEnabled as jest.Mock).mockReturnValue({
      enabled: false,
      isLoading: true,
    });

    render(<GlobalGengfuAssistant />);

    fireEvent.click(screen.getByTestId("gengfu-assistant-fab"));

    expect(
      screen.queryByTestId("gengfu-assistant-guide")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("gengfu-assistant-panel")
    ).not.toBeInTheDocument();
    expect(useCopilotAction).not.toHaveBeenCalled();
  });

  it("opens the drawer with CopilotChat and registers global tools when AI is enabled", async () => {
    (useAIEnabled as jest.Mock).mockReturnValue({
      enabled: true,
      isLoading: false,
    });

    render(<GlobalGengfuAssistant />);

    fireEvent.click(screen.getByTestId("gengfu-assistant-fab"));

    expect(
      await screen.findByTestId("gengfu-assistant-panel")
    ).toBeInTheDocument();
    expect(screen.getByTestId("copilotkit-provider-mock")).toBeInTheDocument();
    expect(screen.getByTestId("copilot-chat-mock")).toBeInTheDocument();
    expect(screen.getByTestId("gengfu-assistant-clear")).toBeInTheDocument();

    // CopilotKit is configured for the copilotkit runtime without dev console
    expect(mockCopilotKit).toHaveBeenCalledWith(
      expect.objectContaining({
        runtimeUrl: "/api/copilotkit",
        showDevConsole: false,
      })
    );

    // All global actions (read-only + write-with-confirmation) are registered
    const registeredNames = (useCopilotAction as jest.Mock).mock.calls.map(
      (call) => call[0]?.name
    );
    for (const actionName of EXPECTED_ACTION_NAMES) {
      expect(registeredNames).toContain(actionName);
    }

    // Write tools must render structured confirmation cards
    for (const writeAction of [
      "createNotificationWorkflow",
      "runWorkflow",
      "triggerAICorrelation",
    ]) {
      const call = (useCopilotAction as jest.Mock).mock.calls.find(
        (c) => c[0]?.name === writeAction
      );
      expect(call?.[0]?.renderAndWaitForResponse).toBeInstanceOf(Function);
      expect(call?.[0]?.render).toBeUndefined();
    }

    // Global context: current pathname + selected group id
    const readableValues = (useCopilotReadable as jest.Mock).mock.calls.map(
      (call) => call[0]
    );
    expect(
      readableValues.some(
        (value: any) => value.value === "/alerts/feed"
      )
    ).toBe(true);
    expect(
      readableValues.some((value: any) => value.value === "group-123")
    ).toBe(true);

    // Chat suggestions are registered
    expect(useCopilotChatSuggestions).toHaveBeenCalled();

    // Collapsing closes the drawer
    fireEvent.click(screen.getByTestId("gengfu-assistant-collapse"));
    await waitFor(() =>
      expect(
        screen.queryByTestId("gengfu-assistant-panel")
      ).not.toBeInTheDocument()
    );
  });

  it("listIncidents parses the {limit, offset, count, items} backend response", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockImplementation((url: string) => {
      if (url.startsWith("/incidents")) {
        // Exact shape of PaginatedResultsDto from keep/api/utils/pagination.py
        return Promise.resolve({
          limit: 25,
          offset: 0,
          count: 2,
          items: [
            {
              id: "incident-1",
              name: "数据库连接数过高",
              severity: "critical",
              status: "firing",
            },
            {
              id: "incident-2",
              name: "API 5XX 激增",
              severity: "warning",
              status: "resolved",
            },
          ],
        });
      }
      return Promise.resolve({});
    });

    const result = await actions.get("listIncidents")!.handler!({});

    expect(getMock).toHaveBeenCalledWith(
      expect.stringMatching(/^\/incidents\?/)
    );
    expect(result.summary).toContain("count: 2");
    expect(result.summary).toContain("数据库连接数过高");
    expect(result.summary).toContain("API 5XX 激增");
  });

  it("listProviders lists installed_providers with their total count", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockResolvedValue({
      // Exact shape of GET /providers from keep/api/routes/providers.py
      providers: {
        prometheus: { id: "prometheus", type: "prometheus" },
        dingtalk: { id: "dingtalk", type: "dingtalk" },
      },
      installed_providers: [
        {
          id: "prometheus",
          type: "prometheus",
          name: "Prometheus",
          installed: true,
        },
        { id: "dingtalk", type: "dingtalk", installed: true },
      ],
      linked_providers: [],
      is_localhost: false,
    });

    const result = await actions.get("listProviders")!.handler!({});

    expect(getMock).toHaveBeenCalledWith("/providers");
    // Total comes from installed_providers.length (no count key in response)
    expect(result.summary).toContain("count: 2");
    // Both installed providers are listed (name falls back to id/type)
    expect(result.summary).toContain("Prometheus");
    expect(result.summary).toContain("dingtalk");
  });

  it("getOncallStatus reads the wrapped schedules object and queries ack status per schedule", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockImplementation((url: string) => {
      if (url === "/schedules") {
        // Exact shape of GET /schedules: {"schedules": [...]}
        return Promise.resolve({
          schedules: [
            SCHEDULE_FACTORY("primary-oncall", "张三"),
            SCHEDULE_FACTORY("夜班值班组", "李四"),
          ],
        });
      }
      if (url.startsWith("/ack/status")) {
        if (url.includes("schedule=primary-oncall")) {
          return Promise.resolve({
            claimed: true,
            total: 2,
            claimed_count: 1,
            first_created_at: "2026-12-17T02:00:00",
            first_acked_at: "2026-12-17T02:05:00",
          });
        }
        if (url.includes(encodeURIComponent("夜班值班组"))) {
          return Promise.resolve({
            claimed: false,
            total: 0,
            claimed_count: 0,
            first_created_at: null,
            first_acked_at: null,
          });
        }
      }
      return Promise.resolve({});
    });

    const result = await actions.get("getOncallStatus")!.handler!({});

    expect(getMock).toHaveBeenCalledWith("/schedules");
    // Both schedules are queried for ack status with an encoded schedule param
    expect(getMock).toHaveBeenCalledWith("/ack/status?schedule=primary-oncall");
    expect(getMock).toHaveBeenCalledWith(
      `/ack/status?schedule=${encodeURIComponent("夜班值班组")}`
    );
    // Schedule summaries are parsed from the wrapped response (not count: 0)
    expect(result.summary).toContain("count: 2");
    expect(result.summary).toContain("primary-oncall");
    expect(result.summary).toContain("夜班值班组");
    expect(result.summary).toContain("oncall=张三");
    // Ack results are aggregated per schedule
    expect(result.summary).toContain('"claimed":true');
    expect(result.summary).toContain('"claimed":false');
  });

  it("getOncallStatus queries at most 5 schedules when none is specified", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockImplementation((url: string) => {
      if (url === "/schedules") {
        return Promise.resolve({
          schedules: Array.from({ length: 7 }, (_, i) =>
            SCHEDULE_FACTORY(`schedule-${i + 1}`, `user-${i + 1}`)
          ),
        });
      }
      if (url.startsWith("/ack/status")) {
        return Promise.resolve({
          claimed: false,
          total: 0,
          claimed_count: 0,
          first_created_at: null,
          first_acked_at: null,
        });
      }
      return Promise.resolve({});
    });

    await actions.get("getOncallStatus")!.handler!({});

    const ackCalls = getMock.mock.calls.filter(([url]: [string]) =>
      url.startsWith("/ack/status")
    );
    expect(ackCalls).toHaveLength(5);
    for (const [url] of ackCalls) {
      expect(url).toMatch(/^\/ack\/status\?schedule=.+$/);
    }
  });

  it("getOncallStatus queries only the requested schedule and declares the parameter", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockImplementation((url: string) => {
      if (url === "/schedules") {
        return Promise.resolve({
          schedules: [
            SCHEDULE_FACTORY("primary-oncall", "张三"),
            SCHEDULE_FACTORY("backup-oncall", "王五"),
          ],
        });
      }
      if (url.startsWith("/ack/status")) {
        return Promise.resolve({
          claimed: true,
          total: 1,
          claimed_count: 1,
          first_created_at: "2026-12-17T03:00:00",
          first_acked_at: "2026-12-17T03:02:00",
        });
      }
      return Promise.resolve({});
    });

    const action = actions.get("getOncallStatus")!;
    expect(
      action.parameters?.map((parameter) => parameter.name)
    ).toContain("schedule");

    const result = await action.handler!({ schedule: "primary-oncall" });

    const ackCalls = getMock.mock.calls.filter(([url]: [string]) =>
      url.startsWith("/ack/status")
    );
    expect(ackCalls).toHaveLength(1);
    expect(ackCalls[0][0]).toBe("/ack/status?schedule=primary-oncall");
    expect(result.summary).toContain('"claimed":true');
  });

  it("getOncallStatus marks ack failures as ack_error instead of swallowing them", async () => {
    const { getMock, actions } = await renderAssistantAndGetActions();
    getMock.mockImplementation((url: string) => {
      if (url === "/schedules") {
        return Promise.resolve({
          schedules: [SCHEDULE_FACTORY("primary-oncall", "张三")],
        });
      }
      if (url.startsWith("/ack/status")) {
        return Promise.reject(new Error("Request failed with status code 422"));
      }
      return Promise.resolve({});
    });

    const result = await actions.get("getOncallStatus")!.handler!({});

    expect(result.summary).toContain("ack_error");
    expect(result.summary).toContain("422");
  });
});
