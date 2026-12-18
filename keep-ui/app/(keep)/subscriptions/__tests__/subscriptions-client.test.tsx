import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import SubscriptionsClient from "../subscriptions-client";
import { useApi } from "@/shared/lib/hooks/useApi";

jest.mock("@/shared/ui", () => ({
  showErrorToast: jest.fn(),
  showSuccessToast: jest.fn(),
}));

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();

/**
 * 与 keep/api/routes/subscriptions.py _subscription_to_dict 100% 一致的形状：
 * - 字符串型 at_mobiles / at_emails / provider_name
 * - user_email（后端不返回 created_by）
 * - GET /subscriptions 返回裸数组
 */
const subscriptionFixture = {
  id: 1,
  tenant_id: "keep",
  user_email: "user@keep.dev",
  name: "生产严重告警",
  cel: "severity >= 'critical'",
  channel: "dingtalk",
  provider_name: "钉钉生产实例",
  at_mobiles: "13800000000,13900000001",
  at_emails: "user@keep.dev,ops@keep.dev",
  quiet_hours_start: "23:00",
  quiet_hours_end: "08:00",
  enabled: true,
  created_at: "2026-01-01T00:00:00",
  updated_at: "2026-01-01T00:00:00",
};

/**
 * 与 keep/api/routes/providers.py GET /providers 一致的形状：
 * installed_providers 每项含 id / type / details / display_name，
 * details.name 为实例名（对应后端 Provider.name，即 provider_name 的匹配键）。
 */
const providersResponseFixture = {
  providers: [],
  installed_providers: [
    {
      id: "prov-dingtalk-1",
      type: "dingtalk",
      installed: true,
      display_name: "Dingtalk",
      details: { name: "钉钉生产实例" },
    },
    {
      id: "prov-wecom-1",
      type: "wecom",
      installed: true,
      display_name: "WeCom",
      details: { name: "企微运营实例" },
    },
    {
      id: "prov-grafana-1",
      type: "grafana",
      installed: true,
      display_name: "Grafana",
      details: { name: "Grafana 观测实例" },
    },
  ],
  linked_providers: [],
  is_localhost: false,
};

function clickSwitch(wrapper: HTMLElement) {
  const switchButton = wrapper.querySelector('button[role="switch"]');
  expect(switchButton).not.toBeNull();
  fireEvent.click(switchButton!);
}

describe("SubscriptionsClient", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (useApi as unknown as jest.Mock).mockReturnValue({
      get: mockGet,
      post: mockPost,
      put: mockPut,
      delete: mockDelete,
      isReady: () => true,
    });
    mockGet.mockImplementation((url: string) => {
      // GET /subscriptions 真实形状为裸数组（admin 可加 ?all_users=true）
      if (url.startsWith("/subscriptions")) {
        return Promise.resolve([subscriptionFixture]);
      }
      if (url === "/providers") return Promise.resolve(providersResponseFixture);
      return Promise.resolve({});
    });
    mockPost.mockResolvedValue({ id: 2 });
    mockPut.mockResolvedValue({ id: 1 });
    mockDelete.mockResolvedValue({ deleted: 1 });
  });

  it("loads subscriptions and providers on mount and renders the list", async () => {
    render(<SubscriptionsClient />);

    const card = await screen.findByTestId("subscription-card-1");
    expect(mockGet).toHaveBeenCalledWith("/subscriptions");
    expect(mockGet).toHaveBeenCalledWith("/providers");
    expect(card).toHaveTextContent("生产严重告警");
    expect(card).toHaveTextContent("severity >= 'critical'");
  });

  it("tolerates a legacy {\"subscriptions\": [...]} envelope (real backend returns a bare array)", async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith("/subscriptions")) {
        return Promise.resolve({ subscriptions: [subscriptionFixture], total: 1 });
      }
      if (url === "/providers") return Promise.resolve(providersResponseFixture);
      return Promise.resolve({});
    });

    render(<SubscriptionsClient />);
    const card = await screen.findByTestId("subscription-card-1");
    expect(card).toHaveTextContent("生产严重告警");
  });

  it("validates CEL syntax via POST /subscriptions/validate-cel and shows the result", async () => {
    render(<SubscriptionsClient />);
    await screen.findByTestId("subscription-card-1");

    fireEvent.click(screen.getByTestId("create-subscription-btn"));
    await screen.findByTestId("subscription-form");

    fireEvent.change(screen.getByTestId("subscription-cel-input"), {
      target: { value: "severity >= 'critical'" },
    });

    mockPost.mockResolvedValueOnce({ valid: true });
    fireEvent.click(screen.getByTestId("validate-cel-btn"));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith("/subscriptions/validate-cel", {
        cel: "severity >= 'critical'",
      })
    );
    expect(await screen.findByTestId("cel-validation-result")).toHaveTextContent(
      "subscriptions.celValid"
    );

    mockPost.mockResolvedValueOnce({ valid: false, error: "unexpected token" });
    fireEvent.click(screen.getByTestId("validate-cel-btn"));
    await waitFor(() =>
      expect(screen.getByTestId("cel-validation-result")).toHaveTextContent(
        "subscriptions.celInvalid"
      )
    );
  });

  it("creates a subscription via POST /subscriptions with string at_mobiles/at_emails and provider_name \"\"", async () => {
    render(<SubscriptionsClient />);
    await screen.findByTestId("subscription-card-1");

    fireEvent.click(screen.getByTestId("create-subscription-btn"));
    await screen.findByTestId("subscription-form");

    fireEvent.change(screen.getByTestId("subscription-name-input"), {
      target: { value: "夜间告警" },
    });
    fireEvent.change(screen.getByTestId("subscription-cel-input"), {
      target: { value: "severity == 'critical'" },
    });
    fireEvent.change(screen.getByPlaceholderText("subscriptions.atMobilesPlaceholder"), {
      target: { value: "13800000000, 13900000000" },
    });
    fireEvent.change(screen.getByPlaceholderText("subscriptions.atEmailsPlaceholder"), {
      target: { value: "a@keep.dev；b@keep.dev; c@keep.dev" },
    });
    fireEvent.click(screen.getByTestId("save-subscription-btn"));

    // 后端契约（SubscriptionIn）：at_mobiles/at_emails 为逗号分隔字符串，
    // provider_name 为字符串实例名（"" = 自动匹配首个已安装实例）
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        "/subscriptions",
        expect.objectContaining({
          name: "夜间告警",
          cel: "severity == 'critical'",
          channel: "dingtalk",
          provider_name: "",
          at_mobiles: "13800000000,13900000000",
          at_emails: "a@keep.dev,b@keep.dev,c@keep.dev",
          quiet_hours_start: null,
          quiet_hours_end: null,
          enabled: true,
        })
      )
    );
  });

  it("lists current-channel provider instances from installed_providers and sends the chosen instance name", async () => {
    render(<SubscriptionsClient />);
    await screen.findByTestId("subscription-card-1");

    fireEvent.click(screen.getByTestId("create-subscription-btn"));
    const form = await screen.findByTestId("subscription-form");

    const providerSelect = within(form).getByLabelText(
      "subscriptions.providerLabel"
    );
    // 默认渠道 dingtalk：value 为实例名（details.name）而非 provider id
    const dingtalkOption = within(providerSelect).getByRole("option", {
      name: "钉钉生产实例 (dingtalk)",
    }) as HTMLOptionElement;
    expect(dingtalkOption.value).toBe("钉钉生产实例");
    // 非 notify 渠道（grafana）与其他渠道实例不应出现在 dingtalk 渠道下
    expect(
      within(providerSelect).queryByRole("option", { name: /Grafana/ })
    ).toBeNull();
    expect(
      within(providerSelect).queryByRole("option", { name: /企微运营实例/ })
    ).toBeNull();

    // 切换渠道后实例列表跟随渠道，且 provider_name 重置为 ""（自动匹配）
    const channelSelect = within(form).getByLabelText("subscriptions.channelLabel");
    fireEvent.change(channelSelect, { target: { value: "wecom" } });
    expect(
      within(form).getByLabelText("subscriptions.providerLabel")
    ).toHaveValue("");
    expect(
      within(providerSelect).getByRole("option", { name: "企微运营实例 (wecom)" })
    ).toBeTruthy();

    // 切回 dingtalk 并选择具体实例后提交
    fireEvent.change(channelSelect, { target: { value: "dingtalk" } });
    fireEvent.change(providerSelect, { target: { value: "钉钉生产实例" } });
    fireEvent.change(screen.getByTestId("subscription-name-input"), {
      target: { value: "实例订阅" },
    });
    fireEvent.change(screen.getByTestId("subscription-cel-input"), {
      target: { value: "severity == 'critical'" },
    });
    fireEvent.click(screen.getByTestId("save-subscription-btn"));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        "/subscriptions",
        expect.objectContaining({
          name: "实例订阅",
          channel: "dingtalk",
          provider_name: "钉钉生产实例",
          at_mobiles: "",
          at_emails: "",
        })
      )
    );
  });

  it("edits an existing subscription via PUT /subscriptions/{id} and refills string at-lists", async () => {
    render(<SubscriptionsClient />);
    const card = await screen.findByTestId("subscription-card-1");

    fireEvent.click(within(card).getByRole("button", { name: "common.actions.edit" }));
    const form = await screen.findByTestId("subscription-form");
    expect(screen.getByTestId("subscription-name-input")).toHaveValue("生产严重告警");
    // 回填兼容字符串型 at_mobiles / at_emails
    expect(
      screen.getByPlaceholderText("subscriptions.atMobilesPlaceholder")
    ).toHaveValue("13800000000,13900000001");
    expect(
      screen.getByPlaceholderText("subscriptions.atEmailsPlaceholder")
    ).toHaveValue("user@keep.dev,ops@keep.dev");
    // 回填的 provider_name（实例名）保持选中
    expect(
      within(form).getByLabelText("subscriptions.providerLabel")
    ).toHaveValue("钉钉生产实例");

    fireEvent.change(screen.getByTestId("subscription-name-input"), {
      target: { value: "生产严重告警-改" },
    });
    fireEvent.click(within(form).getByTestId("save-subscription-btn"));

    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith(
        "/subscriptions/1",
        expect.objectContaining({
          name: "生产严重告警-改",
          provider_name: "钉钉生产实例",
          at_mobiles: "13800000000,13900000001",
          at_emails: "user@keep.dev,ops@keep.dev",
          quiet_hours_start: "23:00",
          quiet_hours_end: "08:00",
          enabled: true,
        })
      )
    );
  });

  it("toggles a subscription via POST /subscriptions/{id}/toggle", async () => {
    render(<SubscriptionsClient />);
    await screen.findByTestId("subscription-card-1");

    clickSwitch(screen.getByTestId("toggle-subscription-1"));

    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/subscriptions/1/toggle"));
  });

  it("deletes a subscription via DELETE /subscriptions/{id}", async () => {
    render(<SubscriptionsClient />);
    const card = await screen.findByTestId("subscription-card-1");

    fireEvent.click(within(card).getByRole("button", { name: "common.delete" }));

    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/subscriptions/1"));
  });

  it("requests /subscriptions?all_users=true for admins when the view-all switch is on", async () => {
    render(<SubscriptionsClient />);
    await screen.findByTestId("subscription-card-1");

    clickSwitch(screen.getByTestId("view-all-toggle"));

    // 后端参数名为 all_users（admin 查全租户订阅）
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/subscriptions?all_users=true")
    );
    // 管理员查看全部时展示订阅所有者（user_email）
    expect(await screen.findByText("user@keep.dev")).toBeTruthy();
  });
});